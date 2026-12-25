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
  <a href="#quick-start">Quick start</a>　·
  <a href="CHANGELOG.md">Changelog</a>　·
  <a href="https://github.com/KingRaindrop/EasyFormat/issues">Report an issue</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/en-queue-night.png">
  <img src="docs/readme/en-queue.png" width="100%" alt="EasyFormat showing four files in the queue and two AAC tracks selected for extraction">
</picture>

**One bilingual video, two audio files.** Select **Extract audio** and check the Chinese and English tracks. Both AAC tracks show `Copy` in the preview, so EasyFormat saves each as a separate M4A file without re-encoding. To keep just one language, uncheck the other track.

## Quick start

1. **Install.** Follow the download link above and choose `EasyFormat-Setup-1.0.0.exe` under **Assets**. This release is for Windows x64. The app and installer are unsigned. Check your download against `SHA256SUMS.txt` on the release page.
2. **Set up the engines.** Install FFmpeg and ffprobe separately. In **Settings → General and engines**, select the folder containing both `ffmpeg.exe` and `ffprobe.exe`. If the folder is on your `PATH`, restart EasyFormat to detect it.
3. **Convert.** Once you see **Engine ready**, drag in your files, choose an output format and check the track preview. Click **Convert ready files**. By default, EasyFormat keeps your originals and saves results in an `已转换` subfolder beside each source file.

## What you can do

| Task | Example | How it works |
| --- | --- | --- |
| Change containers | MKV → MP4 | **Remux** copies compatible tracks. If a track is incompatible, EasyFormat stops and flags it for review. |
| Extract or convert audio | AAC → M4A · WAV → MP3 | **Extract audio** copies the selected tracks. **Transcode** lets you change the sample rate, bitrate and channels. |
| Compress video | H.264 → HEVC | Choose a codec, size and resolution. EasyFormat detects available hardware encoders and keeps compatible audio by default. |
| Batch process images | PNG → WebP · JPG → PDF | Configure one file, then choose **Apply to similar files** to preview the batch. |
| Convert documents | DOCX → Markdown · XLSX → CSV | Select a document to see available formats. Some Office conversions require LibreOffice. |

### Fit a video within 5 MB

Under **Transcode → Advanced video**, choose **Target size** and enter `5` MB. This example uses 720p at 24 fps. The size limit includes audio and container overhead. The time estimate is approximate. If the result still exceeds the limit after retries, EasyFormat leaves it out of the output folder.

![Advanced video settings with a 5 MB target, 720p resolution and 24 fps](docs/readme/en-budget.png)

### Keep working during a batch

Queue up to **1,000 local files** and right-click a file to prioritize it. If the app closes unexpectedly, restore the queue on the next launch. Eligible MP4 jobs can resume from a verified checkpoint.

| Conversion and resources | Appearance |
| :--- | :--- |
| ![CPU usage capped at 60 percent and GPU jobs set to run one at a time](docs/readme/en-limits.png) | ![Dark mode with Iris selected from 16 accent colors](docs/readme/en-palette.png) |
| Limit CPU usage for media jobs, adjust priority and choose how many GPU jobs run at once. | Choose light or dark mode and one of 16 accent colors. |

## Privacy and documentation

Conversions run locally. To check for updates manually, go to **Settings → About**. Update checks never send files, paths or diagnostic logs. Remove file paths, account details, credentials and private media before reporting an issue.

- **Using EasyFormat** · [Changelog](CHANGELOG.md) · [User guide in Chinese](docs/guide.md) · [Format guide in Chinese](docs/format-guide.md)
- **Development** · [Python examples](examples/preview.py) · [Command line](docs/guide.md#命令行) · [Windows builds](docs/windows-release-171.md) · [Test results](docs/release-171.md)
- **License** · [AGPL-3.0-only](LICENSE) · [Third-party notices](THIRD_PARTY.md) · [Dependency sources](docs/component-sources-171.md)
