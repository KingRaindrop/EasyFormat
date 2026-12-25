"""Explicit video codec selection must not silently substitute codecs or change audio."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from format_core import cli, workbench
from format_core.execute import build_argv
from format_core.model import Capabilities, CoreError, MediaInfo, Request, SourceStamp, Stream, Tools
from format_core.planner import VIDEO_CODEC_OPTIONS, VIDEO_DEFAULT_CODEC, VIDEO_ENCODERS, make_plan


CAPS = Capabilities(frozenset({'mp4', 'matroska', 'mov', 'webm', 'gif', 'apng', 'mp3', 'flac', 'ipod'}),
                    frozenset(VIDEO_ENCODERS.values()) | {'aac', 'libopus', 'libmp3lame', 'gif', 'apng'})
VIDEO = Stream(14, 'video', 'h264')
AUDIO = Stream(5, 'audio', 'aac')
WEBM_AUDIO = replace(AUDIO, codec='opus')
COVER = Stream(22, 'video', 'mjpeg', dispositions=('attached_pic',))
MEDIA = MediaInfo(Path('source.mkv'), ('matroska', 'webm'), (AUDIO, VIDEO), stamp=SourceStamp(19, 27))


class VideoCodecPlannerTests(unittest.TestCase):
    def test_allowed_combinations_use_only_exact_encoder_and_copy_audio(self):
        self.assertEqual(VIDEO_CODEC_OPTIONS, {
            'mp4': ('h264', 'hevc', 'av1', 'vp9'), 'mkv': ('h264', 'hevc', 'av1', 'vp9'),
            'mov': ('h264', 'hevc'), 'webm': ('vp9', 'av1'),
        })
        self.assertEqual(VIDEO_DEFAULT_CODEC, {'mp4': 'h264', 'mkv': 'h264', 'mov': 'h264', 'webm': 'vp9'})
        for target, selections in VIDEO_CODEC_OPTIONS.items():
            source_audio = WEBM_AUDIO if target == 'webm' else AUDIO
            source = replace(MEDIA, streams=(source_audio, VIDEO))
            for codec in (*selections, None):
                with self.subTest(target=target, codec=codec):
                    plan = make_plan(source, Request('transcode', target, video_codec=codec), CAPS)
                    self.assertTrue(plan.ready, plan.issues)
                    expected = codec or VIDEO_DEFAULT_CODEC[target]
                    spec, = plan.outputs
                    audio, video = spec.tracks
                    self.assertEqual((audio.index, audio.encoder, audio.output_codec), (5, None, source_audio.codec))
                    self.assertEqual((video.index, video.encoder, video.output_codec), (14, VIDEO_ENCODERS[expected], expected))

    def check_blocked(self, plan, code, index=None):
        self.assertFalse(plan.ready)
        self.assertFalse(plan.outputs)
        self.assertIn((code, index), [(issue.code, issue.index) for issue in plan.issues])

    def test_incompatible_invalid_and_missing_codec_never_substitute(self):
        for target, codecs in VIDEO_CODEC_OPTIONS.items():
            for unsupported in set(VIDEO_ENCODERS) - set(codecs):
                with self.subTest(target=target, codec=unsupported):
                    self.check_blocked(make_plan(MEDIA, Request('transcode', target, video_codec=unsupported), CAPS),
                                       'VIDEO_CODEC_INCOMPATIBLE')
        for unknown in ('', 'libx265', ['hevc']):
            self.check_blocked(make_plan(MEDIA, Request('transcode', 'mp4', video_codec=unknown), CAPS),
                               'INVALID_VIDEO_CODEC')
        caps = replace(CAPS, encoders=CAPS.encoders - {'libx265'})
        self.check_blocked(make_plan(MEDIA, Request('transcode', 'mp4', video_codec='hevc'), caps), 'MISSING_ENCODER', 14)
        conservative = replace(MEDIA, streams=(AUDIO, replace(VIDEO, codec='vp9')))
        self.check_blocked(make_plan(conservative, Request('remux', 'mp4'), CAPS), 'COPY_UNVERIFIED', 14)

    def test_non_video_modes_and_missing_main_track_are_blocked(self):
        for mode, target in [('remux', 'mkv'), ('extract', 'auto'), ('transcode', 'mp3'),
                             ('transcode', 'gif'), ('transcode', 'apng'), ('transcode', 'avi')]:
            with self.subTest(mode=mode, target=target):
                self.check_blocked(make_plan(MEDIA, Request(mode, target, video_codec='h264'), CAPS), 'INVALID_OPTION')
        source = replace(MEDIA, streams=(AUDIO, COVER))
        self.check_blocked(make_plan(source, Request('transcode', 'mp4', video_codec='hevc'), CAPS), 'NO_VIDEO')
        for kind, target in [('image', 'jpg'), ('document', 'docx')]:
            source = replace(MEDIA, streams=(Stream(0, kind, 'dummy'),))
            plan = workbench.WorkbenchService._plan_for(source, Request('transcode', target, video_codec='hevc'), CAPS)
            self.check_blocked(plan, 'INVALID_OPTION')

    def test_webm_requires_explicit_audio_encoding_if_original_will_not_fit(self):
        request = Request('transcode', 'webm', video_codec='av1')
        self.check_blocked(make_plan(MEDIA, request, CAPS), 'COPY_UNVERIFIED', 5)
        audio, video = make_plan(MEDIA, replace(request, encode_audio=True), CAPS).outputs[0].tracks
        self.assertEqual((audio.encoder, video.encoder), ('libopus', 'libaom-av1'))

    def test_new_ffmpeg_flags_are_scoped_to_the_mapped_output_stream(self):
        for target in ('mp4', 'mov', 'mkv'):
            with self.subTest(target=target):
                spec, = make_plan(MEDIA, Request('transcode', target, video_codec='hevc'), CAPS).outputs
                args = build_argv(Tools(), MEDIA, spec, Path('destination'))
                def value(key):
                    return args[args.index(key) + 1]
                self.assertEqual((value('-c:0'), value('-c:1'), value('-crf:1')), ('copy', 'libx265', '28'))
                self.assertNotIn('-tag:0', args)
                if target == 'mkv':
                    self.assertNotIn('-tag:1', args)
                else:
                    self.assertEqual(value('-tag:1'), 'hvc1')
        spec, = make_plan(MEDIA, Request('transcode', 'mp4', video_codec='av1'), CAPS).outputs
        args = build_argv(Tools(), MEDIA, spec, Path('destination'))
        self.assertEqual(args[args.index('-c:1') + 1], 'libaom-av1')
        self.assertEqual(args[args.index('-cpu-used:1') + 1], '6')
        self.assertEqual(args[args.index('-b:1') + 1], '0')


class VideoCodecTransportTests(unittest.TestCase):
    def test_legacy_output_schema_and_fingerprint_stay_byte_compatible(self):
        request = Request('transcode', 'mp4')
        plan = make_plan(MEDIA, request, CAPS)
        old_fields = {'source': str(MEDIA.source), 'stamp': {'size': 19, 'mtime_ns': '27'},
                      'request': {'mode': 'transcode', 'target': 'mp4', 'indices': None, 'encode_audio': False},
                      'ready': True, 'excluded': [], 'issues': [], 'outputs': [
                          {'format': 'mp4', 'muxer': 'mp4', 'keep_chapters': True, 'name_suffix': '', 'tracks': [
                              {'index': 5, 'kind': 'audio', 'input_codec': 'aac', 'codec': 'aac',
                               'action': 'copy', 'encoder': None},
                              {'index': 14, 'kind': 'video', 'input_codec': 'h264', 'codec': 'h264',
                               'action': 'encode', 'encoder': 'libx264'},
                          ]},
                      ]}
        encoded = json.dumps({'v': 1, **old_fields}, ensure_ascii=True, allow_nan=False,
                             sort_keys=True, separators=(',', ':')).encode('ascii')
        expected = hashlib.sha256(encoded).hexdigest()
        for serializer in (cli._plan, workbench.serialize_plan):
            wire = serializer(plan)
            self.assertEqual(wire['request'], old_fields['request'])
            self.assertEqual(wire['plan_id'], expected)
            explicit = serializer(make_plan(MEDIA, replace(request, video_codec='h264'), CAPS))
            self.assertEqual(explicit['request']['video_codec'], 'h264')
            self.assertNotEqual(explicit['plan_id'], expected)
        args = cli._parser().parse_args(['run', '--mode', 'transcode', '--target', 'mp4', '--video-codec', 'HEVC', 'movie.mkv'])
        self.assertEqual(args.video_codec, 'hevc')
        self.assertFalse(args.encode_audio)
        legacy = cli._parser().parse_args(['plan', '--mode', 'transcode', '--target', 'mp4', 'movie.mkv'])
        self.assertIsNone(legacy.video_codec)

    def test_workbench_rechecks_the_previewed_codec_before_execution(self):
        service = workbench.create_workbench()
        payload = workbench.PlanPayload(path=str(MEDIA.source),
                                        request={'mode': 'transcode', 'target': 'mp4', 'video_codec': 'hevc'})
        with (patch.object(service, '_resolve_tools', return_value=(Mock(), Tools(), CAPS)),
              patch.object(service, '_preview_media', return_value=MEDIA),
              patch.object(workbench, '_probe_media', return_value=MEDIA),
              patch.object(workbench, 'run_plan') as run):
            preview = service.build_plan(payload)['plan']
            self.assertEqual(preview['outputs'][0]['tracks'][1]['codec'], 'hevc')
            self.assertEqual(preview['request']['video_codec'], 'hevc')
            payload.request.video_codec = 'av1'
            job = workbench.StartJobPayload(items=[dict(item_id='x', **payload.model_dump(),
                                                        expect_plan=preview['plan_id'])])
            job_id = service.start_job(job)['job_id']
            self.assertTrue(service.find_job(job_id).finished.wait(4))
            events, _ = service.snapshot_job(job_id)
            result, = [event for _, event in events if event['type'] == 'result']
            self.assertEqual(result['error']['code'], 'PLAN_CHANGED')
            run.assert_not_called()

    def test_demo_fallback_can_preview_new_codecs(self):
        service = workbench.create_workbench()
        with patch.object(service, '_resolve_tools', side_effect=CoreError('TOOLS_MISSING', 'missing')):
            payload = workbench.DemoPlanPayload(request={'mode': 'transcode', 'target': 'mkv', 'video_codec': 'av1',
                                                      'indices': [0, 2]})
            result = service.demo_plan(payload)
        self.assertTrue(result['demo'])
        self.assertTrue(result['plan']['ready'], result['plan']['issues'])
        video, audio = result['plan']['outputs'][0]['tracks']
        self.assertEqual((video['codec'], audio['action']), ('av1', 'copy'))


if __name__ == '__main__':
    unittest.main()
