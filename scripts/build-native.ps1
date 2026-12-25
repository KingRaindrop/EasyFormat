param(
    [string]$Python = 'python',
    [string]$FfmpegDirectory,
    [string]$BuildDirectory,
    [string]$SignThumbprint,
    [string]$TimestampUrl
)
$ErrorActionPreference = 'Stop'
if (-not $IsWindows) { throw '请在 Windows PowerShell 7 上构建 Windows 便携包。' }
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'windows-release.ps1')
$version = Get-EasyFormatVersion $root
$signing = Get-EasyFormatSigner $SignThumbprint $TimestampUrl
if (-not $BuildDirectory) {
    $BuildDirectory = Join-Path $root ('releases/native-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
}
$BuildDirectory = [System.IO.Path]::GetFullPath($BuildDirectory)
if (Test-Path -LiteralPath $BuildDirectory) { throw '构建目录已存在，请使用一个新的空路径。' }
$ff = $null
if ($FfmpegDirectory) {
    $ff = (Resolve-Path -LiteralPath $FfmpegDirectory).Path
    if (Test-Path -LiteralPath (Join-Path $ff 'bin/ffmpeg.exe')) { $ff = Join-Path $ff 'bin' }
    foreach ($name in 'ffmpeg.exe','ffprobe.exe') {
        if (-not (Test-Path -LiteralPath (Join-Path $ff $name) -PathType Leaf)) { throw "缺少 $name" }
    }
    $ffRoot = Split-Path -Parent $ff
    if (-not (Test-Path -LiteralPath (Join-Path $ffRoot 'LICENSE') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $ffRoot 'README.txt') -PathType Leaf)) {
        throw '随附引擎时请保留原 FFmpeg 发布包中的 LICENSE 与 README.txt。'
    }
}
[void](New-Item -ItemType Directory -Path $BuildDirectory)
Push-Location -LiteralPath $root
try {
    $args_ = @(
        '-B','-m','PyInstaller','--noconfirm','--distpath',$BuildDirectory,
        '--workpath',(Join-Path $BuildDirectory 'work'),(Join-Path $PSScriptRoot 'EasyFormat.spec')
    )
    & $Python @args_
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败（退出码 $LASTEXITCODE）。" }
    & $Python -B (Join-Path $PSScriptRoot 'check-native-icon.py') (Join-Path $BuildDirectory 'EasyFormat/EasyFormat.exe')
    if ($LASTEXITCODE -ne 0) { throw 'EXE 图标验证失败。' }
} finally {
    Pop-Location
}
$portable = Join-Path $BuildDirectory 'EasyFormat'
if (!(Test-Path -LiteralPath (Join-Path $portable '_internal/desktop_ui/locales/en/session.json') -PathType Leaf)) {
    throw '构建中缺少队列恢复英文文案。'
}
$unexpected = Get-ChildItem -LiteralPath $portable -File -Recurse | Where-Object { $_.Name -match 'WebEngine|WebView|Qt6Quick|Qt6Qml|VirtualKeyboard' }
if ($unexpected) { throw '构建中发现浏览器或 QML 组件，请检查依赖。' }
if ($ff) {
    $engine = Join-Path $portable 'engines/ffmpeg'
    $bin = Join-Path $engine 'bin'
    [void](New-Item -ItemType Directory -Path $bin -Force)
    foreach ($name in 'ffmpeg.exe','ffprobe.exe') { Copy-Item -LiteralPath (Join-Path $ff $name) -Destination $bin }
    foreach ($name in 'LICENSE','README.txt') { Copy-Item -LiteralPath (Join-Path $ffRoot $name) -Destination $engine }
}
Copy-Item -LiteralPath (Join-Path $root 'scripts/便携版使用说明.txt') -Destination $portable
& $Python -B (Join-Path $PSScriptRoot 'collect-licenses.py') --bundle $portable
if ($LASTEXITCODE -ne 0) { throw '第三方许可证收集失败。' }
Assert-EasyFormatVersion $portable $version
if ($signing) {
    $program = Join-Path $portable 'EasyFormat.exe'
    $signArgs = $signing.Arguments
    & $signing.Tool @signArgs $program
    if ($LASTEXITCODE -ne 0) { throw '主程序签名失败。' }
    Assert-EasyFormatSignature $program $signing
}
Write-Host "Windows 便携版：$(Join-Path $portable 'EasyFormat.exe')"
