# EasyFormat

## 未发布 / Unreleased

### 简体中文

- 移除每日自动检查更新及其开关。即使旧版已开启该选项，现在也只会在点击「设置 → 关于 → 检查更新」时查询新版本。

### English

- Removed daily update checks and their setting. Even if you previously enabled them, EasyFormat now checks only when you select Settings → About → Check for updates.

## 1.0.0

### 简体中文

- 首次公开发布 Windows x64 安装版。支持在本机批量转换视频、音频、图片和文档，可切换简体中文或英文界面。
- 音视频转换需单独配置 FFmpeg 和 ffprobe。可预览逐轨处理方式，符合条件的本地 MP4 任务支持断点续转。
- 根据实际编码速度调整 CPU 线程和并行段数。长视频持续编码时不会触发两小时停滞保护。
- 转换后核对音视频时长。覆盖原件前抽查音视频首尾，无法确认时另存成品并保留原件。
- 在「设置 → 关于」查看版本、更新日志、开源许可和问题反馈入口。支持自动检查 GitHub 稳定版。检查只读取版本信息，安装由用户决定。
- EasyFormat 自有代码采用 GNU AGPL-3.0-only。第三方依赖遵循各自许可。

### English

- First public release for Windows x64. Batch convert video, audio, images and documents locally in English or Simplified Chinese.
- Install FFmpeg and ffprobe separately for video and audio. Preview each track before conversion and resume eligible local MP4 jobs.
- CPU concurrency adapts to measured encoding speed. Long encodes stay active as long as progress continues.
- Check media duration and sample the beginning and end before replacing an original. Uncertain results are saved separately.
- Open Settings → About for release notes, licensing, issue reporting and optional automatic checks for stable GitHub releases. You choose when to install.
- EasyFormat code is licensed under GNU AGPL-3.0-only. Dependencies keep their respective licenses.
