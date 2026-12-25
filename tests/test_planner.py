"""Standalone planner contract tests. All stream indices here are source-global."""
import unittest
from pathlib import Path

from format_core.model import Capabilities, Chapter, MediaInfo, Request, Stream
from format_core.planner import FORMAT_ALIASES, make_plan


MUXERS = frozenset('mp4 mov matroska webm ipod mp3 flac wav opus ogg ac3 eac3 dts'.split())
ENCODERS = frozenset('libx264 libvpx-vp9 libopus aac libmp3lame flac pcm_s16le'.split())
CAPS = Capabilities(MUXERS, ENCODERS)
COPY_ONLY = Capabilities(MUXERS, frozenset())
V = Stream(4, 'video', 'h264')
A = Stream(7, 'audio', 'aac', language='eng', channels=6, sample_rate=48000)
SUB = Stream(12, 'subtitle', 'ass')
PIC = Stream(2, 'video', 'mjpeg', dispositions=('attached_pic',))
FONT = Stream(23, 'attachment', 'ttf')


def media(*streams):
    return MediaInfo(Path('电影 01.mkv'), ('matroska', 'webm'), streams, 9.5, (Chapter(0, 9.5, '开场'),))


class PlannerTest(unittest.TestCase):
    def assertBlocked(self, plan, *reasons):
        self.assertFalse(plan.ready)
        self.assertEqual(plan.outputs, (), 'An invalid request must never run a valid subset')
        self.assertTrue(plan.issues)
        actual = {(i.code, i.index) for i in plan.issues}
        self.assertTrue(set(reasons) <= actual, (reasons, actual))
        for issue in plan.issues:
            self.assertEqual(issue.code, issue.code.upper())
            self.assertTrue(issue.message)

    def test_remux_mp4_mkv_mov_copies_and_keeps_chapters_without_encoders(self):
        info = media(V, A)
        for target, muxer in [('mp4', 'mp4'), ('mkv', 'matroska'), ('mov', 'mov')]:
            with self.subTest(target=target):
                plan = make_plan(info, Request('remux', target), COPY_ONLY)
                self.assertTrue(plan.ready, plan.issues)
                out, = plan.outputs
                self.assertEqual((out.format, out.muxer, out.keep_chapters), (target, muxer, True))
                self.assertEqual([(t.index, t.input_codec, t.output_codec, t.encoder) for t in out.tracks],
                                 [(4, 'h264', 'h264', None), (7, 'aac', 'aac', None)])
                self.assertEqual(plan.excluded, ())
                self.assertEqual(make_plan(info, plan.request, COPY_ONLY), plan)

    def test_copy_records_all_bad_tracks_and_never_drops_ass_or_data(self):
        data = Stream(33, 'data', 'bin_data', codec_tag='gpmd')
        info = media(V, A, SUB, FONT, data)
        self.assertBlocked(make_plan(info, Request('remux', 'mp4'), COPY_ONLY),
                           ('COPY_UNVERIFIED', 12), ('COPY_UNVERIFIED', 23), ('COPY_UNVERIFIED', 33))
        self.assertBlocked(make_plan(info, Request('remux', 'webm'), COPY_ONLY),
                           *[('COPY_UNVERIFIED', s.index) for s in info.streams])
        mkv = make_plan(info, Request('remux', 'mkv', (23, 12, 4, 7)), COPY_ONLY)
        self.assertEqual(mkv.excluded, (33,))
        self.assertEqual([(s.index, s.kind) for s in mkv.outputs[0].tracks],
                         [(4, 'video'), (7, 'audio'), (12, 'subtitle'), (23, 'attachment')])

    def test_explicit_exclusion_is_previewed_in_source_order(self):
        # Nonconsecutive, non-monotonic absolute indices; never use tuple positions or caller order.
        info = media(A, SUB, V)
        plan = make_plan(info, Request('remux', 'mp4', (4, 7)), COPY_ONLY)
        self.assertEqual(plan.excluded, (12,))
        self.assertEqual([s.index for s in plan.outputs[0].tracks], [7, 4])

    def test_explicit_indices_are_strict(self):
        info = media(V, A)
        self.assertBlocked(make_plan(info, Request('extract', indices=(4, 7, 7, 0, -2, True)), CAPS),
                           ('NOT_AUDIO', 4), ('DUPLICATE_INDEX', 7), ('UNKNOWN_INDEX', 0),
                           ('INVALID_INDEX', -2), ('INVALID_INDEX', None))
        for mode, target in [('extract', 'auto'), ('remux', 'mkv'), ('transcode', 'mp3')]:
            with self.subTest(mode=mode):
                self.assertBlocked(make_plan(info, Request(mode, target, ()), CAPS), ('EMPTY_SELECTION', None))
        self.assertBlocked(make_plan(info, Request('extract', indices=7), CAPS), ('INVALID_SELECTION', None))
        self.assertBlocked(make_plan(media(V, Stream(4, 'audio', 'aac')), Request('remux', 'mkv'), CAPS),
                           ('DUPLICATE_SOURCE_INDEX', 4))

    def test_many_sparse_audio_indices_stay_distinct_even_when_request_order_is_reversed(self):
        # Large synthetic payload: O(n) membership and no stream-ordinal aliasing.
        streams = tuple(Stream(10_000 + i * 7, 'audio', 'flac') for i in range(2048))
        selected = tuple(s.index for s in reversed(streams[1::2]))
        plan = make_plan(media(*streams), Request('extract', indices=selected), COPY_ONLY)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual(tuple(o.tracks[0].index for o in plan.outputs), tuple(reversed(selected)))
        self.assertEqual(len(set(o.name_suffix for o in plan.outputs)), 1024)
        self.assertEqual(plan.excluded, tuple(s.index for s in streams[::2]))

    def test_webm_native_streams_copy_without_encoders(self):
        info = media(Stream(3, 'audio', 'opus'), Stream(11, 'video', 'vp9'), Stream(19, 'subtitle', 'webvtt'))
        plan = make_plan(info, Request('remux', 'webm'), COPY_ONLY)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual([(t.index, t.action) for t in plan.outputs[0].tracks], [(3, 'copy'), (11, 'copy'), (19, 'copy')])

    def test_no_audio_is_not_a_successful_empty_job(self):
        self.assertBlocked(make_plan(media(V, PIC), Request('extract'), CAPS), ('NO_AUDIO', None))
        self.assertBlocked(make_plan(media(V), Request('transcode', 'mp3'), CAPS), ('NO_AUDIO', None))
        self.assertBlocked(make_plan(media(), Request('extract'), CAPS), ('NO_STREAMS', None), ('NO_AUDIO', None))

    def test_auto_extraction_is_one_named_file_per_track_without_encoders(self):
        audio = ('aac', 'alac', 'mp3', 'flac', 'opus', 'vorbis', 'ac3', 'eac3', 'dts', 'pcm_s24le')
        exts = ('m4a', 'm4a', 'mp3', 'flac', 'opus', 'ogg', 'ac3', 'eac3', 'dts', 'wav')
        muxers = ('ipod', 'ipod', 'mp3', 'flac', 'opus', 'ogg', 'ac3', 'eac3', 'dts', 'wav')
        tracks = tuple(Stream(15 + i * 2, 'audio', codec) for i, codec in enumerate(audio))
        plan = make_plan(media(V, *tracks, PIC, SUB), Request('extract'), COPY_ONLY)
        self.assertTrue(plan.ready, plan.issues)
        self.assertEqual(plan.excluded, (4, 2, 12))
        self.assertEqual(len(plan.outputs), len(audio))
        for i, out in enumerate(plan.outputs):
            s = tracks[i]
            self.assertEqual((out.name_suffix, out.format, out.muxer), (f'.a{s.index}', exts[i], muxers[i]))
            self.assertFalse(out.keep_chapters)
            action, = out.tracks
            self.assertEqual((action.index, action.action, action.output_codec), (s.index, 'copy', s.codec))

    def test_extraction_incompatible_or_unknown_blocks_entire_set(self):
        info = media(A, Stream(11, 'audio', 'mp3'))
        plan = make_plan(info, Request('extract', 'mp3'), CAPS)
        self.assertBlocked(plan, ('TRANSCODE_REQUIRED', 7))
        self.assertIn('M4A', plan.issues[0].message)
        self.assertEqual(plan.excluded, ())
        unsupported = Stream(5, 'audio', 'aac_latm')
        self.assertBlocked(make_plan(media(A, unsupported), Request('extract'), CAPS), ('NO_EXTRACTION_FORMAT', 5))
        self.assertBlocked(make_plan(media(unsupported), Request('extract', 'm4a'), CAPS), ('COPY_UNVERIFIED', 5))
        self.assertBlocked(make_plan(media(A), Request('extract', 'm4a', encode_audio=True), CAPS), ('INVALID_OPTION', None))

    def test_extraction_checks_actual_muxer_not_extension_and_never_falls_back(self):
        caps = Capabilities((MUXERS - {'ipod'}) | {'m4a'}, ENCODERS)
        info = media(A, Stream(8, 'audio', 'flac'))
        self.assertBlocked(make_plan(info, Request('extract'), caps), ('MISSING_MUXER', 7))
        explicit = make_plan(info, Request('extract', 'mka', (7,)), COPY_ONLY)
        self.assertEqual((explicit.outputs[0].muxer, explicit.outputs[0].tracks[0].action), ('matroska', 'copy'))

    def test_video_transcode_only_changes_audio_if_explicit(self):
        info = media(Stream(1, 'video', 'prores'), A, SUB)
        for target in ('mkv', 'mov', 'mp4', 'webm'):
            with self.subTest(target=target):
                plain = make_plan(info, Request('transcode', target, (1, 7)), CAPS)
                if target == 'webm':
                    self.assertBlocked(plain, ('COPY_UNVERIFIED', 7))
                else:
                    self.assertEqual([(t.encoder, t.output_codec) for t in plain.outputs[0].tracks], [('libx264', 'h264'), (None, 'aac')])
                converted = make_plan(info, Request('transcode', target, (1, 7), True), CAPS)
                self.assertTrue(converted.ready, converted.issues)
                self.assertEqual([(t.encoder, t.output_codec) for t in converted.outputs[0].tracks],
                                 [('libvpx-vp9', 'vp9'), ('libopus', 'opus')] if target == 'webm' else [('libx264', 'h264'), ('aac', 'aac')])
                self.assertEqual(converted.excluded, (12,))
        self.assertBlocked(make_plan(info, Request('transcode', 'mp4', encode_audio=True), CAPS), ('COPY_UNVERIFIED', 12))
        mkv = make_plan(info, Request('transcode', 'mkv'), CAPS)
        self.assertIsNone(mkv.outputs[0].tracks[2].encoder)

    def test_audio_transcode_files_have_explicit_expected_codec_and_encoder(self):
        info = media(Stream(1, 'audio', 'ac3'), V, A, SUB)
        for target, expected in [('mp3', ('mp3', 'libmp3lame')), ('m4a', ('aac', 'aac')),
                                 ('flac', ('flac', 'flac')), ('wav', ('pcm_s16le', 'pcm_s16le'))]:
            with self.subTest(target=target):
                plan = make_plan(info, Request('transcode', target), CAPS)
                self.assertEqual(len(plan.outputs), 2)
                self.assertEqual(plan.excluded, (4, 12))
                for idx, out in zip((1, 7), plan.outputs):
                    action, = out.tracks
                    self.assertEqual((out.name_suffix, action.index, action.action), (f'.a{idx}', idx, 'encode'))
                    self.assertEqual((action.output_codec, action.encoder), expected)
                self.assertBlocked(make_plan(info, Request('transcode', target, (4, 7)), CAPS), ('NOT_AUDIO', 4))

    def test_missing_all_capabilities_reports_all_affected_tracks(self):
        # ffprobe codec names are not valid substitutes for required encoder implementations.
        caps = Capabilities(frozenset(), frozenset({'h264', 'vp9', 'opus'}))
        info = media(V, A, SUB)
        self.assertBlocked(make_plan(info, Request('transcode', 'webm', encode_audio=True), caps),
                           ('MISSING_MUXER', None), ('MISSING_ENCODER', 4), ('MISSING_ENCODER', 7), ('COPY_UNVERIFIED', 12))
        ok = make_plan(media(V, A), Request('transcode', 'mp4'), Capabilities({'mp4'}, {'libx264'}))
        self.assertTrue(ok.ready, 'copied audio must not need an encoder')

    def test_cover_not_classified_as_transcodable_video_or_main_video(self):
        info = media(V, PIC, Stream(15, 'audio', 'opus'))
        mp4 = make_plan(info, Request('transcode', 'mp4', (2, 4)), CAPS)
        self.assertEqual([(t.index, t.encoder) for t in mp4.outputs[0].tracks], [(4, 'libx264'), (2, None)])
        self.assertBlocked(make_plan(info, Request('transcode', 'webm'), CAPS), ('COPY_UNVERIFIED', 2))
        self.assertBlocked(make_plan(media(PIC, A), Request('transcode', 'mp4'), CAPS), ('NO_VIDEO', None))
        self.assertBlocked(make_plan(media(FONT), Request('remux', 'mkv'), CAPS), ('NO_PAYLOAD', None))
        self.assertBlocked(make_plan(media(V, Stream(9, 'attachment', 'unknown')), Request('remux', 'mkv'), CAPS),
                           ('COPY_UNVERIFIED', 9))

    def test_bad_mode_target_or_ambiguous_truthy_encode_flag(self):
        for mode, fmt, reason in [('wrong', 'mp4', 'INVALID_MODE'), ('remux', 'auto', 'INVALID_TARGET'),
                                  ('transcode', '../mp4', 'INVALID_TARGET'), ('extract', 'webm', 'INVALID_TARGET')]:
            with self.subTest(mode=mode, fmt=fmt):
                self.assertBlocked(make_plan(media(A, V), Request(mode, fmt), CAPS), (reason, None))
        self.assertBlocked(make_plan(media(V, A), Request('transcode', 'mp4', encode_audio='false'), CAPS), ('INVALID_OPTION', None))
        self.assertBlocked(make_plan(media(Stream(3, 'video', 'unknown')), Request('transcode', 'mp4'), CAPS), ('UNKNOWN_CODEC', 3))

    def test_probe_format_aliases_match_muxed_families(self):
        for target, probe in {'mp4': 'mov', 'm4a': 'mov', 'mov': 'mov', 'mkv': 'matroska', 'webm': 'matroska',
                              'mka': 'matroska', 'opus': 'ogg', 'wav': 'wav', 'ogg': 'ogg'}.items():
            self.assertIn(probe, FORMAT_ALIASES[target])
            self.assertIsInstance(FORMAT_ALIASES[target], frozenset)


if __name__ == '__main__':
    unittest.main()
