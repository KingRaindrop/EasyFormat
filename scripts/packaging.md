# Windows 原生桌面发行包

首发 v1.0.0 使用[外部工具版](../docs/windows-release-171.md)，在同一版本页提供[许可清单](../THIRD_PARTY.md)与对应源码。以下示范含工具的内部测试版。请使用独立构建目录。确切版本见 requirements-release.txt。

## 便携版

在项目根目录用 PowerShell 7 构建。实测环境为 Windows x64、Python 3.13.11、PyInstaller 6.20.0、PySide6 6.11.1、py7zr 1.1.0，独立解压校验使用系统的 `tar.exe`（bsdtar 3.8.1，支持 7z 和 LZMA2）。py7zr 仅用于构建和校验。

```powershell
python -m pip install -r requirements-desktop.txt
python -m pip install PyInstaller==6.20.0 py7zr==1.1.0
$build = 'releases/native-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
./scripts/build-native.ps1 -BuildDirectory $build -FfmpegDirectory '.\tools\ffmpeg'
python -B scripts/test-native-formats.py "$build/EasyFormat/EasyFormat.exe"
python -B scripts/pack-native.py "$build/EasyFormat" "$build/EasyFormat-Windows-x64-Native.7z"
```

将示例中的 FFmpeg 路径替换为实际发布目录，保留其中的 `bin/ffmpeg.exe`、`bin/ffprobe.exe`、`LICENSE` 与 `README.txt`。省略 `-FfmpegDirectory` 可构建无内置引擎的版本。使用新的构建目录和文件名，以免混入旧文件或覆盖既有版本。

请仅对自己构建的可信程序运行 `test-native-formats.py`，使用与构建相同的 Python。它在隔离进程中执行 EXE 内嵌的引导代码，限制模块搜索路径到便携包，加载中英文界面文案、Qt 中文翻译、ICO 和 SVG，再在临时目录内转换图片、PDF、DOCX 及 XLSX 并检查结果。真实视频转换中切换语言可执行 `python -B -m tests.ui_language_smoke`。主题色、界面异常和引擎错误可用 `python -B -m tests.ui_accents_smoke` 和 `python -B -m unittest tests.test_accents tests.test_diagnostics tests.test_failure_hints` 验证。中文版桌面交互和音视频转换另用 `test-native-package.ps1` 验证。

便携版和安装版均检查英文队列恢复文案 `desktop_ui/locales/en/session.json`，构建后由隔离测试校验其译文。异常退出后，若本机留有有效记录，重新打开会自动恢复队列、参数、文件优先级和输出位置。确认后仅继续上次已提交且尚未完成的任务，符合条件的视频可复用已校验的分段。覆盖原文件需要重新授权。正常退出会清除本次队列记录，原有未完成视频续转方式不变。

桌面验收建议使用独立的 Windows 测试账户。[状态检查脚本](check-native-state.ps1)在每次启动 EXE 前检查 Local 和 LocalLow 下的 EasyFormat 数据目录。发现现有的队列恢复文件、视频恢复记录、锁文件或诊断日志时会停止验收，避免消费用户的崩溃记录。`-Resume` 测试第二次启动仅允许恢复本轮生成的样片。验收脚本不会移动、清空或覆盖已有记录。

脚本将两个静态链接的引擎相邻放置，使用 128 MiB 字典进行 LZMA2 固实压缩。请在输出盘预留压缩包和一份完整解压目录所需的空间。生成时会检查必要组件，使用系统 `tar.exe` 解压到临时目录，逐一核对文件名、大小和 SHA-256，全部通过后才发布成品并打印整包 SHA-256。保留原构建目录即可单独复验。

```powershell
python -B scripts/pack-native.py "$build/EasyFormat" "$build/EasyFormat-Windows-x64-Native.7z" --verify-only
```

用户用支持 7z 的资源管理器或 7-Zip 完整解压，再打开 `EasyFormat/EasyFormat.exe`。FFmpeg 和 ffprobe 在解压后即可直接执行，启动时无需重复解包。

## 安装版

使用 [Inno Setup 7](https://jrsoftware.org/inno-setup/downloads)，本次使用 7.1.1 x64。保留 Default.isl 和 ChineseSimplified.isl，安装向导默认跟随 Windows 显示语言。需要 Windows 上的 PySide6、微软雅黑字体和已经构建好的完整原生版。编译脚本会用 Qt 从项目图标与矢量图形生成向导素材。

```powershell
./scripts/build-installer.ps1 -Payload "$build/EasyFormat" -Version 1.0.0 -Destination "$build/install"
```

脚本从 PATH 和常见安装目录查找 ISCC.exe，也可传入 `-Compiler`。输出文件为 `EasyFormat-Setup.exe`，不会覆盖已有成品。默认使用 `releases/native/EasyFormat` 下的程序、语言和引擎文件，跳过便携版使用说明，不修改 7z 包。发布版采用 LZMA2 固实压缩。可选签名参数、外部工具模式及两个独立版本应用间的实际升级测试见[发布验收](../docs/windows-release-171.md)。

### 升级和卸载

更新版本时传入三段数字版本号，保持 [EasyFormat.iss](installer/EasyFormat.iss) 的正式 AppId 不变。安装程序在当前用户的 Windows 卸载登记中查找安装路径和版本。首次安装只接受新目录或空目录，同版本修复、更新版本原位升级，旧安装程序不能覆盖更新的版本。

[安装向导](installer/wizard.iss)使用标准的「取消」和「立即安装／修复安装／覆盖升级」按钮。交互安装直接读取随附工具复选框，静默安装可用 `/MERGETASKS="ffmpeg"` 安装工具或 `/MERGETASKS="!ffmpeg"` 跳过。首次交互安装检查环境变量和 PATH，升级时沿用原先的工具选择。程序仅在成功升级后移除与发布包 SHA-256 一致的自带工具，保留外部工具。安装器始终包含完整的离线工具。

安装向导保留 Inno 原生进度控件。安装回调显示百分比和预计剩余秒数。复制小文件或磁盘繁忙时，百分比可能暂时停留。进度达到 100% 后，安装程序还需完成快捷方式等收尾操作。

[资源管理器菜单](installer/explorer.iss)沿用桌面应用的管理标记，只移除启动命令也指向本安装目录的项目。安装包不注册默认打开方式。卸载通过安装日志移除软件。[清理脚本](installer/cleanup.iss)自动清除应用偏好（含主题色）、恢复文件、进程锁及 Qt 缓存。卸载时从本机 Local 和 LocalLow 的 EasyFormat 数据目录按完整文件名移除 `queue-v1.json` 和 `queue-v1.results`，跳过目录及重解析点，保留相似文件名的用户文件。清理程序不会打开队列记录中列出的文件。[应用清理入口](../desktop_ui/maintenance.py) 还会检查诊断文件名、文件类型和专用头，只移除符合要求的记录。安装版和便携版共用当前账户下的这些数据。清理分段前会校验应用可执行文件。应用在卸载互斥量存在时按本地恢复记录与断点索引查找文件，校验专用目录、锁和归属。传统分段核对长度与 SHA-256，新版追加式暂存文件核对专用扩展名、任务标记和随机标识。1.7.0 的本地原位续转还会核对文件、任务锁和目录的身份，旧版断点继续支持校验后复制恢复。找不到记录的旧分段、未连接的外部磁盘、被占用或已改动的文件不会强制删除。保留用户源文件、成品和未识别文件。

### 独立验收

在普通用户可写的本地目录执行。测试包用独立 AppId 和注册表子项，快捷方式只在临时安装目录内生成。测试只操作独立测试目录、临时数据和专用测试注册项。下列命令使用相同应用内容生成两份无压缩测试包，仅验证安装器逻辑。跨版本验收请使用上方文档的不同版本目录和 -CheckMigration。

```powershell
$qa = Join-Path $env:TEMP ('EasyFormat-QA-' + [guid]::NewGuid().ToString('N'))
./scripts/build-installer.ps1 -TestBuild -Version 1.6.0 -Destination "$qa/a"
./scripts/build-installer.ps1 -TestBuild -Version 1.7.0 -Destination "$qa/b"
./scripts/test-installer.ps1 -TestRoot $qa -Setup "$qa/a/EasyFormat-Setup-Test.exe" -UpgradeSetup "$qa/b/EasyFormat-Setup-Test.exe" -CheckExplorerMenu
python -B -m unittest tests.test_installer_menu tests.test_explorer_menu
```

[验收脚本](test-installer.ps1)检查非空目录保护、中文含空格路径、同版本修复、升级时保留路径、逐文件 SHA-256、菜单、卸载登记、队列记录移除及用户文件保留。使用参数 `-Language en` 或 `-Language zhcn` 可分别验证两种向导及菜单语言。加 `-SkipBundledTools` 可测试跳过工具安装，加 `-SwitchToolsOnUpgrade` 可验证升级时改变选择。交互时另行检查工具复选框实装结果、工具未找到时的二次确认、清理时长路径和用户文件保护。仅验证文件流程时可在构建和验收两阶段同时指定 `-FileOnly` 并去掉 `-CheckExplorerMenu`，此时用临时 INI 模拟登记。完整验收需要正常的当前用户注册表权限。如果工作区继承了低完整性标签，请在普通用户目录生成并运行发行副本。
