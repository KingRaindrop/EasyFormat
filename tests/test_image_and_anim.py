"""P1 static image conversion and video-to-GIF/APNG tests."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from format_core import Capabilities, CoreError, MediaInfo, Request, capabilities, discover_tools, make_plan, probe, run_plan
from format_core import image_core, workbench
from format_core.image_core import ImageOptions, convert_image, plan_image, probe_image
from format_core.model import Stream


class ImageCoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="format-img-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_probe_and_convert_transparent_png_to_jpg_webp_bmp(self):
        src = self.root / "透明 徽标.png"
        img = Image.new("RGBA", (64, 48), (0, 0, 0, 0))
        img.putpixel((10, 10), (200, 30, 40, 255))
        img.save(src, format="PNG")
        original = src.read_bytes()

        info = probe_image(src)
        self.assertEqual(info.streams[0].kind, "image")
        self.assertEqual(info.streams[0].codec, "png")
        self.assertEqual((info.streams[0].width, info.streams[0].height), (64, 48))
        self.assertIn("alpha", info.streams[0].dispositions)

        out_dir = self.root / "输出"
        for target, expected_fmt in (("jpg", "JPEG"), ("webp", "WEBP"), ("bmp", "BMP")):
            with self.subTest(target=target):
                plan = plan_image(info, Request("transcode", target))
                self.assertTrue(plan.ready, plan.issues)
                out, = convert_image(plan, out_dir=out_dir, options=ImageOptions(background="#ffffff"))
                self.assertTrue(out.is_file())
                with Image.open(out) as check:
                    self.assertEqual(check.format, expected_fmt)
                    self.assertEqual(check.size, (64, 48))
                    if target == "jpg":
                        # Transparent corner flattened onto white background.
                        r, g, b = check.getpixel((0, 0))
                        self.assertGreater(r, 240)
                        self.assertGreater(g, 240)
                        self.assertGreater(b, 240)

        self.assertEqual(src.read_bytes(), original)

    def test_unsupported_image_target_is_blocked(self):
        src = self.root / "sample.png"
        Image.new("RGB", (16, 16), (10, 20, 30)).save(src, format="PNG")
        info = probe_image(src)
        plan = plan_image(info, Request("transcode", "heic"))
        self.assertFalse(plan.ready)
        self.assertEqual(plan.issues[0].code, "INVALID_TARGET")

    def test_workbench_reuses_only_current_job_decode_and_releases_it(self):
        src = self.root / "动画.gif"
        with Image.new("RGB", (25, 20), "red") as first, Image.new("RGB", (25, 20), "blue") as other:
            first.save(src, save_all=True, append_images=[other], duration=100)
        service = workbench.create_workbench()
        preview = workbench.PlanPayload(path=str(src), request={"mode": "transcode", "target": "png"})
        live = []
        original = image_core._open_pillow

        def opened(*args):
            result = original(*args)
            live.append(result[0])
            return result

        def run():
            payload = workbench.StartJobPayload(items=[dict(item_id="test", **preview.model_dump(), expect_plan=token)])
            job_id = service.start_job(payload)["job_id"]
            self.assertTrue(service.find_job(job_id).finished.wait(5))
            events, _ = service.snapshot_job(job_id)
            result, = [e for _, e in events if e["type"] == "result"]
            return result

        with (patch.object(service, "_resolve_tools", return_value=(unittest.mock.Mock(), None, None)),
              patch.object(image_core, "_open_pillow", side_effect=opened)):
            token = service.build_plan(preview)["plan"]["plan_id"]
            self.assertEqual(len(live), 1)
            result = run()
            self.assertTrue(result["ok"], result)
            self.assertEqual(len(live), 2)  # One preview, one new execution decode.
            self.assertIsNot(live[0], live[1])
            with Image.open(result["published"][0]) as converted:
                self.assertEqual(converted.convert("RGB").getpixel((1, 1)), (255, 0, 0))
            with Image.new("RGB", (10, 8), "green") as changed:
                changed.save(src)
            rejected = run()
            self.assertEqual(rejected["error"]["code"], "PLAN_CHANGED")
            self.assertFalse(rejected["published"])
            self.assertEqual(len(live), 3)
            for img in live:
                with self.assertRaises(ValueError):
                    img.getpixel((0, 0))

    def test_changed_image_is_not_published_after_encoding(self):
        src = self.root / "input.png"
        with Image.new("RGB", (12, 18), "green") as image:
            image.save(src)
        plan = plan_image(probe_image(src), Request("transcode", "bmp"))
        save = Image.Image.save

        def change_after_write(*args, **kwargs):
            save(*args, **kwargs)
            src.write_bytes(b"changed during conversion")

        with patch.object(Image.Image, "save", change_after_write), self.assertRaises(CoreError) as error:
            convert_image(plan)
        self.assertEqual(error.exception.code, "SOURCE_CHANGED")
        self.assertFalse(list((self.root / "已转换").iterdir()))

    def test_rgb_orientation_and_icc_survive_conversion_without_modifying_source(self):
        src = self.root / "rotated.png"
        exif = Image.Exif()
        exif[274] = 6  # 90 degrees clockwise
        with Image.new("RGB", (3, 2)) as image:
            image.putpixel((0, 0), (100, 200, 0))
            image.save(src, exif=exif, icc_profile=b"test profile")
        original = src.read_bytes()
        plan = plan_image(probe_image(src), Request("transcode", "png"))
        out, = convert_image(plan)
        with Image.open(out) as result:
            self.assertEqual(result.size, (2, 3))
            self.assertEqual(result.getpixel((1, 0)), (100, 200, 0))
            self.assertNotIn(274, result.getexif())
            self.assertEqual(result.info["icc_profile"], b"test profile")
        self.assertEqual(src.read_bytes(), original)

    def test_alpha_blending_and_passthrough_match_for_rgba_and_palette(self):
        for mode in ("RGBA", "P"):
            with self.subTest(mode=mode):
                src = self.root / f"{mode}.png"
                with Image.new(mode, (3, 1)) as image:
                    if mode == "P":
                        image.putpalette([255, 0, 0] * 3)
                        image.putdata([0, 1, 2])
                        image.info["transparency"] = bytes([0, 128, 255])
                    else:
                        image.putdata([(255, 0, 0, a) for a in (0, 128, 255)])
                    image.save(src)
                info = probe_image(src)
                bmp, = convert_image(plan_image(info, Request("transcode", "bmp")),
                                     options=ImageOptions(background="#0000ff"))
                with Image.open(bmp) as result:
                    self.assertEqual([result.getpixel((x, 0)) for x in range(3)],
                                     [(0, 0, 255), (128, 0, 127), (255, 0, 0)])
                png, = convert_image(plan_image(info, Request("transcode", "png")))
                with Image.open(png) as result:
                    self.assertEqual([result.getpixel((x, 0)) for x in range(3)],
                                     [(255, 0, 0, a) for a in (0, 128, 255)])


class AnimPlanAndRealTests(unittest.TestCase):
    def test_gif_and_apng_plan_excludes_audio_and_subtitles(self):
        media = MediaInfo(
            Path("clip.mkv"),
            ("matroska",),
            (Stream(0, "video", "h264"), Stream(1, "audio", "aac"), Stream(2, "subtitle", "ass")),
            duration=2.0,
        )
        caps = Capabilities(frozenset({"gif", "apng"}), frozenset({"gif", "apng"}))
        for target in ("gif", "apng"):
            plan = make_plan(media, Request("transcode", target), caps)
            self.assertTrue(plan.ready, plan.issues)
            self.assertEqual(plan.excluded, (1, 2))
            self.assertEqual(plan.outputs[0].tracks[0].encoder, target)
            self.assertFalse(plan.outputs[0].keep_chapters)

        blocked = make_plan(media, Request("transcode", "gif", indices=(1,)), caps)
        self.assertFalse(blocked.ready)
        self.assertEqual(blocked.issues[0].code, "NOT_VIDEO")

    def test_real_video_to_gif_and_apng(self):
        folder = os.environ.get("FORMAT_FACTORY_FFMPEG_DIR")
        try:
            tools = discover_tools(folder)
        except CoreError as exc:
            if folder is None and exc.code == "TOOLS_MISSING":
                self.skipTest("需要真实的 ffmpeg + ffprobe；可设置 FORMAT_FACTORY_FFMPEG_DIR")
            raise
        caps = capabilities(tools)
        if not {"libx264", "gif", "apng"} <= caps.encoders:
            self.skipTest("当前 FFmpeg 缺少测试所需编码器")

        with tempfile.TemporaryDirectory(prefix="format-anim-test-") as tmp:
            root = Path(tmp)
            src = root / "短片.mp4"
            p = subprocess.run(
                [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
                 "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.5",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=30, shell=False,
            )
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            media = probe(src, tools)
            for target in ("gif", "apng"):
                with self.subTest(target=target):
                    plan = make_plan(media, Request("transcode", target), caps)
                    self.assertTrue(plan.ready, plan.issues)
                    out, = run_plan(plan, tools, root / "out")
                    self.assertTrue(out.is_file())
                    self.assertEqual(out.suffix, f".{target}")
                    actual = probe(out, tools)
                    self.assertEqual(actual.streams[0].codec, target)
