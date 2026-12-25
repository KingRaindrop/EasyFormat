# EasyFormat 1.0.0 Windows 发布与升级验收

以下命令在仓库根目录使用 Windows x64 PowerShell 7。构建依赖见[打包说明](../scripts/packaging.md)。准备好 Python 3.13、PyInstaller、PySide6、py7zr、Inno Setup 7.1.1 x64 和带许可证及说明文件的 FFmpeg 发行目录。下方完整工具包流程用于内部回归。生成不带 FFmpeg 的公开安装包时，按“外部工具版”一节执行。下文 1.6.0 和 1.7.0 是内部测试版本号，仅用于复现开发期升级测试。首次公开发布使用 v1.0.0。复测迁移时请先保留可信的 1.7.0 便携包、1.6.0 和 1.7.0 正式安装包，以及对应的发布摘要。

## 版本与签名

[release.json](../desktop_ui/release.json) 的 `version` 是主程序和安装器的共同版本号。1.0.0 对应 Windows 文件版本和产品版本 `1.0.0.0`。正式安装器会核对主程序、内置版本文件、更新记录和许可材料，拒绝版本不一致的安装源。测试安装器可以用 `-Version` 指定旧版本号，版本号本身不能代替旧版本的实际文件。

[签名校验](../scripts/windows-release.ps1)默认关闭。先初始化本次构建参数。

```powershell
$ErrorActionPreference = 'Stop'
$version = (Get-Content desktop_ui/release.json -Raw | ConvertFrom-Json).version
$build = Join-Path $PWD ('releases/native-' + $version + '-' + [guid]::NewGuid().ToString('N'))
$signing = @{}
```

已具备受信代码签名证书及 Windows SDK 的发布者，可在构建前执行下一段。显式选择当前用户个人证书库 `Cert:\CurrentUser\My` 中的证书。需要私钥可用、证书有效且包含代码签名用途。时间戳服务使用发布者认可的 RFC 3161 地址。脚本接受简单的 HTTP 或 HTTPS 地址，不接受带凭据、查询串或命令行参数的地址。不要在仓库中保存证书私钥或口令。

```powershell
$signing = @{
    SignThumbprint = (Read-Host '代码签名证书的 40 位指纹').Replace(' ', '')
    TimestampUrl = Read-Host 'RFC 3161 时间戳服务 URL'
}
```

签名启用时，先签主程序并校验，再生成便携包和安装器。安装器从已签名的主程序计算卸载校验用摘要。Inno 编译时调用同一证书签署安装器及卸载器。指纹只用来选取证书，文件和时间戳摘要使用 SHA-256。脚本检查签名链、签名人和时间戳。参考 [Windows SDK SignTool](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool) 和 [Inno Setup SignTool](https://jrsoftware.org/inno-setup/documentation/topic_setup_signtool.htm)。未配置签名时请保留空的 `$signing`，并在发布说明中明确未签名。

### 含工具版的内部构建

```powershell
$ffmpeg = Read-Host 'FFmpeg 发行目录'
./scripts/build-native.ps1 -BuildDirectory $build -FfmpegDirectory $ffmpeg @signing
$current = Join-Path $build 'EasyFormat'
$program = Join-Path $current 'EasyFormat.exe'
$archive = Join-Path $build 'EasyFormat-Windows-x64-Native.7z'
$installer = Join-Path $build 'install/EasyFormat-Setup.exe'
python -B scripts/test-native-formats.py $program
if ($LASTEXITCODE) { throw '应用格式验收失败' }
python -B scripts/pack-native.py $current $archive
if ($LASTEXITCODE) { throw '便携包校验失败' }
./scripts/build-installer.ps1 -Payload $current -Destination "$build/install" @signing
Get-Item -LiteralPath $program,$installer | Select-Object Name,@{Name='Version'; Expression={$_.VersionInfo.ProductVersion}}
Get-FileHash -LiteralPath $program,$archive,$installer -Algorithm SHA256
if ($signing.Count) {
    Get-AuthenticodeSignature -LiteralPath $program,$installer | Select-Object Path,Status,SignerCertificate,TimeStamperCertificate
}
```

保存安装包摘要，供独立验收使用。不要在产生摘要后重新签名或替换程序。

## 外部工具版

此安装包只分发 EasyFormat 与应用依赖。首次安装后，若电脑尚未提供 FFmpeg 和 ffprobe，用户需自行准备两项工具，在设置中选定工具目录。安装向导以中英文说明此项要求。安装器不会下载工具，向导和静默安装都没有安装 FFmpeg 的任务。外部工具版和含工具版共用正式 AppId，升级时保留先前安装的引擎及其原有卸载归属。独立安装的外部工具始终留在原处。

先执行本文开头的初始化命令，再用一个新的目录构建。不传 `-FfmpegDirectory`。如果安装源中出现 `engines` 或藏在其他位置的 `ffmpeg.exe`、`ffprobe.exe`，外部工具版的安装器构建会停止。两个版本需使用各自独立的安装源、许可清单、归档和摘要。

```powershell
$publicBuild = Join-Path $PWD ('releases/external-' + $version + '-' + [guid]::NewGuid().ToString('N'))
./scripts/build-native.ps1 -BuildDirectory $publicBuild @signing
$external = Join-Path $publicBuild 'EasyFormat'
$publicArchive = Join-Path $publicBuild 'EasyFormat-Windows-x64-External.7z'
$publicSetup = Join-Path $publicBuild 'install/EasyFormat-Setup.exe'
python -B scripts/test-native-formats.py "$external/EasyFormat.exe"
if ($LASTEXITCODE) { throw '外部工具版格式验收失败' }
./scripts/build-installer.ps1 -ExternalToolsOnly -Payload $external -Destination "$publicBuild/install" @signing
python -B scripts/pack-native.py $external $publicArchive
if ($LASTEXITCODE) { throw '外部工具版归档验收失败' }
Get-FileHash -LiteralPath $publicArchive,$publicSetup -Algorithm SHA256
```

外部工具版也可以单独执行两组隔离验收。第一组检查空白配置的安装、修复与卸载，期间不应出现随附引擎。第二组用真实 1.7.0 文件升级。旧版已安装的四个引擎文件须保持原始摘要，还应能复用升级前的断点。第二组使用构建机上已经保存并核验的 1.7.0 文件，不把旧引擎复制到候选包。

```powershell
$previous = Read-Host '已核验的 1.7.0 便携版应用文件夹'
$qa = Join-Path $env:TEMP ('EasyFormat-QA-' + [guid]::NewGuid().ToString('N'))
./scripts/build-installer.ps1 -TestBuild -Version 1.7.0 -Payload $previous -Destination "$qa/old"
./scripts/build-installer.ps1 -TestBuild -ExternalToolsOnly -Payload $external -Destination "$qa/public"
$publicTest = "$qa/public/EasyFormat-Setup-Test.exe"
$publicOptions = @{
    ExternalToolsOnly = $true
    TestRoot = $qa
    Payload = $external
    CheckExplorerMenu = $true
}
./scripts/test-installer.ps1 @publicOptions -Setup $publicTest -Language en
$oldTest = "$qa/old/EasyFormat-Setup-Test.exe"
./scripts/test-installer.ps1 @publicOptions -Setup $oldTest -UpgradeSetup $publicTest -PreviousPayload $previous -CheckMigration -Language zhcn
```

### 同版重打包验收

使用原版和重打包版的两套外部工具版文件，分别构建独立 AppId 的测试安装器。以下命令复用上文的 `$publicTest` 和 `$publicOptions`。测试要求版本相同、主程序摘要不同，并在覆盖后按新文件清单验证每个文件。

```powershell
$original = Read-Host '原版外部工具版应用目录'
./scripts/build-installer.ps1 -TestBuild -ExternalToolsOnly -Payload $original -Destination "$qa/original"
./scripts/test-installer.ps1 @publicOptions -Setup "$qa/original/EasyFormat-Setup-Test.exe" -PreviousPayload $original -UpgradeSetup $publicTest -SameVersionUpgrade -Language zhcn
```

## 独立 AppId 的实际文件迁移测试

把核验过的 1.7.0 便携包解压到单独目录，选择其中包含 `EasyFormat.exe`、`_internal`、`engines` 的目录。以下命令沿用上面的 `$current` 和 `$version`，用两套真实文件编译独立测试安装器。测试使用专用注册表项和临时安装目录，不会运行正式安装器。测试包不进行发布签名。

```powershell
$previous = Read-Host '1.7.0 便携版应用文件夹'
$oldHash = (Get-FileHash -LiteralPath (Join-Path $previous 'EasyFormat.exe')).Hash
if ($oldHash -ne '52BFA753D7A623551FDB2BE7707748ED53D9CF41DF21CFB2B29F85988529B28B') {
    throw '1.7.0 主程序摘要不符'
}
$qa = Join-Path $env:TEMP ('EasyFormat-QA-' + [guid]::NewGuid().ToString('N'))
./scripts/build-installer.ps1 -TestBuild -Version 1.7.0 -Payload $previous -Destination "$qa/old"
./scripts/build-installer.ps1 -TestBuild -Version $version -Payload $current -Destination "$qa/new"
$test = @{
    TestRoot = $qa
    Setup = "$qa/old/EasyFormat-Setup-Test.exe"
    UpgradeSetup = "$qa/new/EasyFormat-Setup-Test.exe"
    PreviousPayload = $previous
    Payload = $current
    CheckExplorerMenu = $true
}
./scripts/test-installer.ps1 @test -Language zhcn -CheckMigration
./scripts/test-installer.ps1 @test -Language zhcn -SwitchToolsOnUpgrade
./scripts/test-installer.ps1 @test -Language en -SwitchToolsOnUpgrade -SkipBundledTools
```

[测试入口](../scripts/test-installer.ps1)按两个版本的文件清单分别核对 SHA-256。迁移测试要求新旧 EXE 的摘要不同，且两次都启用随附引擎。[迁移检查](../scripts/test-release-migration.py)使用构建环境的 Python 加载已核验 EXE 内嵌的转换内核，使用安装目录中的 FFmpeg 生成 63 秒的合成样片。请仅对可信的本机构建运行。旧内核分别在 H.264 和 HEVC 保存一段后取消。新版应各复用一段、解码得到 1,890 帧、保留 AAC 数据并清理缓存。卸载后再次核对样片和成品。

断点依赖引擎文件身份。升级时，安装器对本地非重解析路径中的 FFmpeg 与 ffprobe 逐文件校验，内容相同就保留原文件。引擎改变或用户切换工具来源后，可能需要重新转换。工具切换和断点迁移分开验收。

此流程使用当前安装脚本、测试 AppId 和静默向导，验证实际应用文件迁移。正式安装包的历史卸载日志、应用互斥锁、正式安装路径下的交互流程和卸载清理仍需下一项验收。

## 在一次性 Windows 虚拟机中验证正式包

在独立 Windows x64 客户机中准备干净的用户配置、可见桌面、PowerShell 7 和本项目 `scripts` 目录。把可信的旧版、新版正式安装包复制到客户机本地，创建干净快照。先测 1.6.0，再还原快照测 1.7.0。不要在日常使用的宿主机、共享用户配置或已有 EasyFormat 数据的客户机执行。

```powershell
$old = Read-Host '旧版正式安装包路径'
$new = Read-Host '新版正式安装包路径'
$sha = Read-Host '从可信发布记录取得的新版安装包 SHA-256'
./scripts/test-release-vm.ps1 -DisposableWindowsVm -PreviousSetup $old -Setup $new -SetupSha256 $sha -Interactive -ExternalToolsOnly
```

上述命令针对外部工具版，测试含工具版时去掉 `-ExternalToolsOnly`。使用[虚拟机脚本](../scripts/test-release-vm.ps1)核对虚拟机型号、账户状态、历史包固定摘要和新版摘要。`-Interactive` 会显示实际安装向导。保留脚本指定的安装路径，旧版选择随附 FFmpeg 组件。若新版为外部工具版，确认显示外部工具说明且没有 FFmpeg 复选框。安装完成时不要勾选启动应用。省略 `-Interactive` 则静默安装。两种方式都要求桌面可用，程序界面测试会用中文控件。

脚本在旧版转换中断后关闭程序，原路径升级再重启，验证设置、分段复用、1,800 个解码帧及 AAC 数据。随后创建另一条未完成任务并执行正式卸载，核对安装目录、应用数据、注册表、快捷方式和待恢复片段清理，以及源文件与已发布结果的摘要。脚本保留客户机内的日志和样片，便于排查。完成或失败后还原客户机快照。

发布记录应分别列明实际通过的测试、未运行的测试和是否签名。未配备合适的 Windows 虚拟机或受信证书时，相应验收仍然待做。
