"""python -B -m examples.preview — offline contract demo; no processes or media files are used."""
import json
from pathlib import Path

from format_core import Capabilities, Request, make_plan
from format_core.probe import parse_probe


def main():
    # This is a fixture, not a probed file or the capabilities of the current machine.
    media = parse_probe({'format': {'format_name': 'matroska,webm'}, 'streams': [
        {'index': 0, 'codec_type': 'video', 'codec_name': 'h264'},
        {'index': 2, 'codec_type': 'audio', 'codec_name': 'aac', 'tags': {'language': 'zho'}},
        {'index': 5, 'codec_type': 'audio', 'codec_name': 'aac', 'tags': {'language': 'eng'}},
        {'index': 7, 'codec_type': 'subtitle', 'codec_name': 'ass'},
    ]}, Path('样片.mkv'))
    caps = Capabilities(frozenset({'mp4', 'matroska', 'ipod', 'mp3'}), frozenset({'libmp3lame'}))
    cases = {
        '整片转 MP4': Request('remux', 'mp4'),
        '明确不要字幕后换封装': Request('remux', 'mp4', indices=(0, 2, 5)),
        '只提取英语音轨': Request('extract', indices=(5,)),
        '要求原样提取成 MP3': Request('extract', 'mp3', indices=(5,)),
        '明确要求转码成 MP3': Request('transcode', 'mp3', indices=(5,)),
    }
    for name, request in cases.items():
        p = make_plan(media, request, caps)
        print(json.dumps({'case': name, 'ready': p.ready, 'excluded': p.excluded,
                          'outputs': [{'format': o.format, 'tracks': [
                              {'index': t.index, 'action': t.action, 'codec': t.output_codec} for t in o.tracks
                          ]} for o in p.outputs],
                          'issues': [{'index': i.index, 'code': i.code, 'reason': i.message} for i in p.issues]},
                         ensure_ascii=False))


if __name__ == '__main__':
    main()
