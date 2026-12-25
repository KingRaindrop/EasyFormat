# EasyFormat

## 1.7.1

### 简体中文

- 修正长视频仍在编码时被错误取消的问题。进度持续推进就不会触发两小时停滞保护。
- 转换后核对音视频时长。覆盖原件前抽查音视频首尾，无法确认时另存成品并保留原件。
- 在「设置 → 关于」查看版本、更新日志、开源许可和问题反馈入口。支持自动检查 GitHub 稳定版。检查只读取版本信息，安装由用户决定。
- Windows 主程序和安装器使用同一版本号。升级时尽量保留相同版本引擎的文件身份，方便续转。
- EasyFormat 自有代码采用 GNU AGPL-3.0-only。第三方依赖遵循各自许可。

### English

- Long encodes stay active as long as progress continues. A stalled job times out after two hours.
- Check media duration and sample the beginning and end before replacing an original. Uncertain results are saved separately.
- Open Settings → About for release notes, licensing, issue reporting and optional automatic checks for stable GitHub releases. You choose when to install.
- The Windows executable and installer share a version. Upgrades preserve unchanged tools where possible to keep checkpoints usable.
- EasyFormat code is licensed under GNU AGPL-3.0-only. Dependencies keep their respective licenses.

## 1.7.0

### 简体中文

- 根据实际编码速度调整 CPU 线程及并行段数，支持本地 MP4 断点原位续转。
- 共享 NVENC 检测设备，合并分段文件写入，并在确认体积超限后提前重试。

### English

- Tune CPU concurrency using observed frame rates and resume eligible local MP4 jobs in place.
- Share a CUDA device during NVENC detection, combine fragment writes and retry confirmed oversize conversions earlier.

## 1.6.0

### 简体中文

- 为符合条件的 H.264 与 AAC 串行任务共用断点和成品数据，降低额外读写。

### English

- Reuse checkpoint data in the final file for eligible sequential H.264 and AAC conversions.
