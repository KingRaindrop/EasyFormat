"""Check messages at the boundary between the native UI and conversion core."""
import unittest
from importlib.util import find_spec

from format_core.checkpoints import Checkpoints
from format_core.gpu_pipeline import GpuPipeline
from format_core.model import Stream


@unittest.skipUnless(find_spec("PySide6"), "requires Qt desktop dependencies")
class CoreTranslationTests(unittest.TestCase):
    def setUp(self):
        from desktop_ui.i18n import language, message, set_language

        self.addCleanup(set_language, language())
        set_language("en")
        self.message = message

    def test_paths_and_metadata_are_not_translated(self):
        path = r"D:\原始素材\{name}\影片 · 1 帧.mkv"
        text = self.message(f"原路径不可用，已保留安全副本 {path}")
        self.assertTrue(text.endswith(path))
        self.assertIn("backup", text)
        sheet = self.message("2 个工作表（默认导出：任务已取消。）")
        self.assertIn("default export", sheet)
        self.assertIn("任务已取消。", sheet)
        self.assertEqual(self.message("外部错误 123"), "外部错误 123")

    def test_progress_and_validation_messages(self):
        from desktop_ui.i18n import set_language

        text = "分段编码 · 已完成 2/8 段"
        self.assertEqual(self.message(text), "Encoding segments · 2/8 complete")
        validation = self.message("成品校验未通过：音轨 #2 预期采样率为 44100 Hz，得到 48000。")
        self.assertIn("Audio track #2", validation)
        self.assertIn("44100 Hz", validation)
        self.assertIn("48000 Hz", validation)
        self.assertIn("Could not find ffprobe.exe", self.message(
            "在指定目录中找不到可执行的 ffprobe.exe。请指定包含两项工具的 FFmpeg 目录。"))
        set_language("zh_CN")
        self.assertEqual(self.message(text), text)

    def test_checkpoint_and_hardware_summaries(self):
        points = Checkpoints()
        points.reused, points.saved, points.total = 1, 3, 8
        points.disable("断点写入失败，后续分段不再保存。")
        status = self.message(points.snapshot()["summary"])
        self.assertIn("Reused 1 segment", status)
        self.assertIn("3/8", status)
        self.assertIn("Could not write", status)
        self.assertNotRegex(status, r"[\u3400-\u9fff]")
        source = Stream(0, "video", "h264")
        pipeline = GpuPipeline("nvenc", source, operations=("帧率调整", "CUDA 缩放", "补边"))
        for candidate in (pipeline, pipeline.hybrid("test")):
            summary = self.message(candidate.snapshot()["summary"])
            self.assertIn("NVENC", summary)
            self.assertNotRegex(summary, r"[\u3400-\u9fff]")
