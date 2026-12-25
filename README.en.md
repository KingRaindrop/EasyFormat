<p align="center">
  <img src="docs/readme/banner.svg" width="100%" alt="EasyFormat">
</p>

<p align="center">
  <strong>Batch convert video, audio, images and documents on Windows. Your files stay on your PC.</strong><br>
  在 Windows 上批量转换视频、音频、图片和文档。文件留在本机。
</p>

<p align="center">
  <a href="https://github.com/KingRaindrop/EasyFormat/releases/latest"><strong>↓ Download EasyFormat</strong></a>　·
  <a href="README.md">简体中文</a>　·
  <a href="#what-you-can-do">Features</a>　·
  <a href="#quick-start">Quick start</a>　·
  <a href="CHANGELOG.md">Changelog</a>　·
  <a href="https://github.com/KingRaindrop/EasyFormat/issues">Report an issue</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/en-queue-night.png">
  <img src="docs/readme/en-queue.png" width="100%" alt="EasyFormat showing four files in the queue and two AAC tracks selected for extraction">
</picture>

**Extract two audio tracks from one MKV.** The preview shows Chinese and English AAC tracks selected under **Extract audio**. Both are marked `Copy`, so EasyFormat saves each as a separate M4A file without re-encoding. For just one language, select only that track.

## What you can do

| Task | Example | How it works |
| --- | --- | --- |
| **Change containers** | MKV → MP4 | **Remux** copies compatible tracks without re-encoding. If a track such as a subtitle is incompatible, EasyFormat asks you to review it first. |
| **Compress video** | H.264 → HEVC | Set a target size, resolution and frame rate. Choose a detected hardware encoder or use software encoding on the CPU. |
| **Convert audio** | WAV → MP3 | Adjust the bitrate, sample rate and channels. To keep a video's original audio, use **Extract audio**. |
| **Batch convert images** | PNG → WebP | Configure one image, then choose **Apply to similar files** to preview the batch. |
| **Make animations** | MP4 → GIF / APNG | Turn a video into a silent animation. |
| **Export PDF pages** | PDF → PNG / JPG | Save each page as a separate image for a presentation or for sharing. |
| **Documents and sheets** | DOCX → Markdown · XLSX → CSV | Extract document content or export the active worksheet as CSV. DOCX to PDF requires LibreOffice. |

### Fit a video within 5 MB

Under **Transcode → Advanced video**, choose **Target size** and enter `5` MB. This example uses **720p** at **24 fps**. EasyFormat reserves space for audio and container overhead before calculating the video bitrate. If the result still exceeds the limit after retries, EasyFormat leaves it out of the output folder.

![Advanced video settings showing the resolution, frame rate and planned video bitrate for a 5 MB target](docs/readme/en-budget.png)

### Manage a batch and resume interrupted jobs

- **Prioritize files.** Queue up to **1,000 local files**. Right-click an urgent file and select **Convert first**.
- **Resume work.** After an unexpected exit, restore the queue and its settings. Eligible MP4 jobs reuse completed video segments and resume from the start of the interrupted segment.
- **Keep originals.** By default, results go into an `已转换` subfolder beside each source file. Before replacing a video, EasyFormat also checks the beginning and end. If verification is inconclusive, it saves the result separately.

Use **Settings → Conversion and resources** to set limits for the next batch. This example caps CPU usage for media conversion at **60%**, allows up to **four concurrent jobs** and runs GPU jobs one at a time.

<p align="center">
  <img src="docs/readme/en-limits.png" width="560" alt="Batch settings with a 60 percent CPU limit, up to four parallel jobs and one GPU job at a time">
</p>

## Quick start

1. **Install.** Follow the download link above and choose `EasyFormat-Setup-1.0.0.exe` under **Assets**. This release is for Windows x64. The app and installer are unsigned. Check your download against `SHA256SUMS.txt` on the release page.
2. **Set up the engines.** The desktop app checks for FFmpeg and ffprobe before starting a batch. Install them separately. In **Settings → General and engines**, select the folder containing both `ffmpeg.exe` and `ffprobe.exe`. If the folder is on your `PATH`, restart EasyFormat to detect it.
3. **Convert.** Once you see **Engine ready**, drag in your files, choose an output format, check the conversion plan and click **Convert ready files**.

## Privacy and documentation

Conversions run locally. To check for updates manually, go to **Settings → About**. Update checks never send files, paths or diagnostic logs. Remove file paths, account details, credentials and private media before reporting an issue.

- **Using EasyFormat** · [Changelog](CHANGELOG.md) · [User guide in Chinese](docs/guide.md) · [Format guide in Chinese](docs/format-guide.md)
- **Development** · [Python examples](examples/preview.py) · [Command line](docs/guide.md#命令行) · [Windows builds](docs/windows-release-171.md) · [Test results](docs/release-171.md)
- **License** · [AGPL-3.0-only](LICENSE) · [Third-party notices](THIRD_PARTY.md) · [Dependency sources](docs/component-sources-171.md)
