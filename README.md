<p align="center">
  <img src="docs/readme/banner.svg" width="100%" alt="EasyFormat">
</p>

<p align="center">
  <strong>在 Windows 上批量转换视频、音频、图片和文档。文件留在本机。</strong><br>
  Batch convert video, audio, images and documents on Windows. Your files stay on your PC.
</p>

<p align="center">
  <a href="https://github.com/KingRaindrop/EasyFormat/releases/latest"><strong>↓ 下载 EasyFormat</strong></a>　·
  <a href="README.en.md">English</a>　·
  <a href="#快速开始">快速开始</a>　·
  <a href="docs/guide.md">使用指南</a>　·
  <a href="https://github.com/KingRaindrop/EasyFormat/issues">反馈问题</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/zh-queue-night.png">
  <img src="docs/readme/zh-queue.png" width="100%" alt="EasyFormat 中文工作台，队列中有视频、音频、图片和文档，右侧预览两条 AAC 音轨的提取结果">
</picture>

**一部双语视频，两个音频文件。** 选择「原样提取」，勾选中文和英文音轨。上图中两条 AAC 音轨都标为 `COPY`，因此会分别保存为 M4A，保留原始音质。只想要其中一种语言，取消勾选另一条即可。

## 快速开始

1. **安装**　从页首的下载链接进入 GitHub Releases，在 **Assets** 中选择 `EasyFormat-Setup-1.0.0.exe`。当前版本支持 Windows x64，主程序和安装包均未签名，可用同页的 `SHA256SUMS.txt` 核对文件。
2. **配置引擎**　安装包不含 FFmpeg 和 ffprobe。将 `ffmpeg.exe` 和 `ffprobe.exe` 放在同一目录，在「设置 → 常规与引擎」中选择该目录。若已加入 `PATH`，重启软件即可自动检测。
3. **转换**　看到「引擎就绪」后，拖入文件，选择目标格式，核对预览并点击「转换就绪文件」。默认输出到原文件旁的 `已转换` 子目录，保留原件。

## 功能一览

| 想做什么 | 示例 | 怎么操作 |
| --- | --- | --- |
| 更换视频封装 | MKV → MP4 | 选择「换封装」。兼容的轨道直接复制，遇到不兼容的轨道会提示你处理。 |
| 提取或转换音频 | AAC → M4A · WAV → MP3 | 选「原样提取」直接复制音轨，或选「明确转码」调整采样率、码率和声道。 |
| 压缩视频 | H.264 → HEVC | 选择目标编码、大小和分辨率。兼容的音轨默认保留，支持的硬件编码器会自动检测。 |
| 批量处理图片 | PNG → WebP · JPG → PDF | 设置好一个文件，点击「应用到同类」，确认后统一更新并预览。 |
| 整理文档 | DOCX → Markdown · XLSX → CSV | 选中文档查看可用输出格式。部分 Office 转换另需 LibreOffice。 |

### 把视频控制在 5 MB 以内

在「明确转码 → 视频高级设置」中选择「目标文件大小」，填入 `5`，再选择 720p 和 24 fps。体积预算包含音轨和封装开销。预估用时仅供参考，重试后仍超限的文件不会写入输出目录。

![视频高级设置，目标大小为 5 MB，分辨率为 720p，帧率为 24 fps](docs/readme/zh-budget.png)

### 边转换，边做别的事

每批最多可加入 **1,000 个本地文件**。右键可让急用的文件优先转换。意外退出后可恢复队列，符合条件的 [MP4 任务可从断点继续](docs/guide.md#断点续转)。

| 转换与资源 | 外观 |
| :--- | :--- |
| ![资源设置，CPU 上限为 60%，GPU 任务逐个转换](docs/readme/zh-limits.png) | ![暗色模式下的 16 种主题色，选中鸢尾蓝](docs/readme/zh-palette.png) |
| 限制音视频转换的 CPU 占用，调整任务优先级和 GPU 并发数。 | 切换亮色或暗色模式，从 16 种主题色中选择喜欢的配色。 |

## 隐私与文档

转换在本机完成。你可以在「设置 → 关于」中手动检查更新。检查时不会上传文件、路径或诊断记录。提交问题前，请移除文件路径、账号、密钥和私人素材。

- **使用**　[完整指南](docs/guide.md) · [格式说明](docs/format-guide.md) · [更新日志](CHANGELOG.md)
- **开发**　[Python 接口](docs/guide.md#接入代码) · [命令行](docs/guide.md#命令行) · [构建安装包](docs/windows-release-171.md) · [测试记录](docs/release-171.md)
- **许可**　[AGPL-3.0-only](LICENSE) · [第三方声明](THIRD_PARTY.md) · [依赖源码](docs/component-sources-171.md)
