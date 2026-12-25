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
  <a href="#功能一览">功能一览</a>　·
  <a href="#快速开始">快速开始</a>　·
  <a href="docs/guide.md">使用指南</a>　·
  <a href="https://github.com/KingRaindrop/EasyFormat/issues">反馈问题</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/zh-queue-night.png">
  <img src="docs/readme/zh-queue.png" width="100%" alt="EasyFormat 中文工作台，队列中有视频、音频、图片和文档，右侧预览两条 AAC 音轨的提取结果">
</picture>

**从双语视频中分别导出中文和英文音轨。** 选择「原样提取」，勾选需要的音轨。图中的两条 AAC 音轨都标为 `COPY`，会分别保存为 M4A 文件，无需重新编码。

## 功能一览

| 任务 | 转换示例 | 处理方式 |
| --- | --- | --- |
| **视频换封装** | MKV → MP4 | 选择「换封装」直接复制兼容轨道。若字幕等轨道不兼容，程序会提示你调整选择。 |
| **视频压缩** | H.264 → HEVC | 设置目标大小、分辨率和帧率。自动检测可用的硬件编码器，也可选择 CPU 软件编码。 |
| **音频转码** | WAV → MP3 | 调整码率、采样率和声道。只想从视频中取出原音轨时，选择「原样提取」。 |
| **批量转换图片** | PNG → WebP | 为一张图片设置目标格式，再点「应用到同类」，统一更新并预览整批转换计划。 |
| **制作动图** | MP4 → GIF / APNG | 将视频画面导出为无声动图。 |
| **PDF 拆页** | PDF → PNG / JPG | 每页保存为一张独立图片，方便插入幻灯片或分享。 |
| **文档与表格** | DOCX → Markdown · XLSX → CSV | 提取文档内容，或将当前活动工作表导出为 CSV。DOCX 转 PDF 另需 LibreOffice。 |

### 把视频压到 5 MB 以内

在「明确转码 → 视频高级设置」中选择「目标文件大小」，输入 `5` MB。下图将分辨率设为 **720p**、帧率设为 **24 fps**。EasyFormat 会为音轨和封装预留空间，再计算视频码率。若重试后仍超限，程序会提示失败，保留原件。

![视频高级设置中预览 5 MB 目标下的分辨率、帧率和视频码率](docs/readme/zh-budget.png)

### 批量转换与断点续转

- **安排队列**　队列最多容纳 **1,000 个本地文件**。右键点击急用的文件，选择「优先转换」。
- **恢复进度**　意外退出后可恢复队列和转换设置。符合条件的 [MP4 任务可从断点继续](docs/guide.md#断点续转)，已完成的分段无需重算。
- **保留原件**　默认另存到源文件旁的 `已转换` 子目录。若选择覆盖视频，程序会先抽查首尾。验证存疑时，成品另存，原件保留。

在「设置 → 转换与资源」中，可以为下一批任务设置资源上限。下图将音视频转换的 CPU 占用限制为 **60%**，批次最多同时处理 **4 项**，GPU 任务逐个执行。

<p align="center">
  <img src="docs/readme/zh-limits.png" width="560" alt="批量转换设置，CPU 上限为 60%，批次最多并发 4 项，GPU 逐个转换">
</p>

## 快速开始

1. **安装**　点击页首「下载 EasyFormat」，在 GitHub Releases 的 **Assets** 中下载 `EasyFormat-Setup-1.0.0.exe`。当前版本支持 Windows x64，主程序和安装包均未签名，可用同页的 `SHA256SUMS.txt` 核对文件。
2. **配置引擎**　桌面版在开始转换前会检查 FFmpeg 和 ffprobe，安装包不含这两个工具。将 `ffmpeg.exe` 和 `ffprobe.exe` 放在同一目录，在「设置 → 常规与引擎」中选择该目录。若已加入 `PATH`，重启软件即可自动检测。
3. **转换**　看到「引擎就绪」后，拖入文件，选择目标格式，核对预览并点击「转换就绪文件」。

## 隐私与文档

转换在本机完成。你可以在「设置 → 关于」中手动检查更新。检查时不会上传文件、路径或诊断记录。提交问题前，请移除文件路径、账号、密钥和私人素材。

- **使用**　[完整指南](docs/guide.md) · [格式说明](docs/format-guide.md) · [更新日志](CHANGELOG.md)
- **开发**　[Python 接口](docs/guide.md#接入代码) · [命令行](docs/guide.md#命令行) · [构建安装包](docs/windows-release-171.md) · [测试记录](docs/release-171.md)
- **许可**　[AGPL-3.0-only](LICENSE) · [第三方声明](THIRD_PARTY.md) · [依赖源码](docs/component-sources-171.md)
