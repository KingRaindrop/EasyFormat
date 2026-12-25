#requires -Version 7.0
param(
    [string]$Payload = (Join-Path $PSScriptRoot '../releases/native/EasyFormat'),
    [string]$Destination,
    [ValidatePattern('^\d{1,5}\.\d{1,5}\.\d{1,5}$')][string]$Version,
    [string]$SignThumbprint,
    [string]$TimestampUrl,
    [string]$Compiler,
    [string]$Python = 'python',
    [switch]$TestBuild,
    [switch]$ExternalToolsOnly,
    [switch]$FileOnly
)
$ErrorActionPreference = 'Stop'
if ($FileOnly -and !$TestBuild) {throw '-FileOnly only supports -TestBuild.'}
if (!$IsWindows) {throw '请在 Windows 上运行。'}
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'windows-release.ps1')
$current = Get-EasyFormatVersion $root
if (!$Version) { $Version = $current }
if ($Version.Split('.') | Where-Object { [int]$_ -gt 65535 }) {throw '版本号的每段不能超过 65535。'}
if (!$TestBuild -and $Version -cne $current) { throw '正式版版本号必须与 desktop_ui/release.json 一致。' }
if ($TestBuild -and ($SignThumbprint -or $TimestampUrl)) { throw '测试安装程序不使用正式签名。' }
$signing = Get-EasyFormatSigner $SignThumbprint $TimestampUrl
if (!$Compiler) {
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $Compiler = @($command.Source,
        (Join-Path $env:LOCALAPPDATA 'Programs/Inno Setup 7/ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 7/ISCC.exe'),
        (Join-Path $root 'releases/installer-build/compiler/ISCC.exe')) |
        Where-Object {$_ -and (Test-Path -LiteralPath $_ -PathType Leaf)} | Select-Object -First 1
}
if (!$Compiler -or !(Test-Path -LiteralPath $Compiler -PathType Leaf)) {
    throw '需要 Inno Setup 7。请用 -Compiler 指定 ISCC.exe。'
}
$Compiler = (Resolve-Path -LiteralPath $Compiler).ProviderPath
$Payload = (Resolve-Path -LiteralPath $Payload).ProviderPath
if ($ExternalToolsOnly -and (Test-Path -LiteralPath (Join-Path $Payload 'engines'))) {
    throw 'ExternalToolsOnly 需要不含 engines 的原生构建，请省略 -FfmpegDirectory 重新构建。'
}
if (!$TestBuild) { Assert-EasyFormatVersion $Payload $Version }
if ($signing) { Assert-EasyFormatSignature (Join-Path $Payload 'EasyFormat.exe') $signing }
if (!$Destination) {
    $Destination = if ($TestBuild) {Join-Path $root "releases/installer-build/test-$Version"} else {Join-Path $root 'releases'}
}
$Destination = [IO.Path]::GetFullPath($Destination)
if ($Destination -eq $Payload -or $Destination.StartsWith($Payload+'\',[StringComparison]::OrdinalIgnoreCase)) {
    throw '请将安装包输出到便携目录外。'
}
$fileName = if ($TestBuild) {'EasyFormat-Setup-Test.exe'} else {'EasyFormat-Setup.exe'}
$output = Join-Path $Destination $fileName
if (Test-Path -LiteralPath $output) {throw "输出文件已存在，请使用新的 -Destination 目录。$output"}
$requiredPaths = @('EasyFormat.exe','_internal\desktop_ui\assets\easyformat.ico','_internal\PySide6\Qt6Widgets.dll',
         '_internal\desktop_ui\locales\languages.json','_internal\desktop_ui\locales\en\parameters.json',
         '_internal\desktop_ui\locales\en\main.json','_internal\desktop_ui\locales\en\desktop.json',
         '_internal\desktop_ui\locales\en\core.json','_internal\desktop_ui\assets\easyformat.svg',
         '_internal\desktop_ui\locales\en\appearance.json','_internal\desktop_ui\locales\en\diagnostics.json',
         '_internal\desktop_ui\locales\en\failures.json','_internal\desktop_ui\locales\en\session.json')
$digests = @{AppDigest = 'EasyFormat.exe'}
if (!$ExternalToolsOnly) {
    $engines = @{
        FfmpegDigest = 'engines\ffmpeg\bin\ffmpeg.exe'
        FfprobeDigest = 'engines\ffmpeg\bin\ffprobe.exe'
        LicenseDigest = 'engines\ffmpeg\LICENSE'
        ReadmeDigest = 'engines\ffmpeg\README.txt'
    }
    $digests += $engines
    $requiredPaths += @($engines.Values)
}
foreach ($required in $requiredPaths) {
    if (!(Test-Path -LiteralPath (Join-Path $Payload $required) -PathType Leaf)) {throw "缺少 $required"}
}
$bytes = 0L
$engineBytes = 0L
foreach ($entry in (Get-ChildItem -LiteralPath $Payload -Recurse -Force)) {
    if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw "安装源不允许包含链接。$entry"}
    if ($entry.PSIsContainer) {continue}
    if ($ExternalToolsOnly -and $entry.Name -in 'ffmpeg.exe','ffprobe.exe') {
        throw "ExternalToolsOnly 安装源不允许包含随附工具。$entry"
    }
    $name = [IO.Path]::GetRelativePath($Payload,$entry.FullName)
    if ($name -eq '便携版使用说明.txt') {continue}
    if ($name -notmatch '^(EasyFormat\.exe|_internal\\.+|engines\\ffmpeg\\(bin\\(ffmpeg|ffprobe)\.exe|LICENSE|README\.txt))$' -or
        $name -match '__pycache__|\.(log|pyc|tmp)$') {throw "请使用干净的原生发布目录。检测到 $name"}
    $bytes += $entry.Length
    if ($name.StartsWith('engines\ffmpeg\')) { $engineBytes += $entry.Length }
}
$sizeMB = [Math]::Ceiling($bytes / 1000000)
$baseMB = [Math]::Ceiling(($bytes - $engineBytes) / 1000000)
$toolsMB = [Math]::Ceiling($engineBytes / 1000000)
$art = Join-Path $root 'releases/installer-build/art'
[void](New-Item -ItemType Directory -Path $Destination,$art -Force)
$platform = $env:QT_QPA_PLATFORM
try {
    $env:QT_QPA_PLATFORM = 'windows'
    & $Python -B (Join-Path $PSScriptRoot 'installer/art.py') $art
} finally {
    $env:QT_QPA_PLATFORM = $platform
}
if ($LASTEXITCODE -ne 0) {throw '安装向导图形生成失败。'}
$arguments = @('/Q', "/DBuildVersion=$Version", "/DPayload=$Payload", "/DOutput=$Destination",
               "/DArt=$art", "/DSizeMB=$sizeMB", "/DBaseMB=$baseMB", "/DToolsMB=$toolsMB")
foreach ($key in $digests.Keys) {
    $hash = (Get-FileHash -LiteralPath (Join-Path $Payload $digests[$key]) -Algorithm SHA256).Hash
    $arguments += "/D$key=$hash"
}
if ($ExternalToolsOnly) {$arguments += '/DExternalToolsOnly=1'}
if ($TestBuild) {$arguments += '/DTestBuild=1'}
if ($FileOnly) {$arguments += '/DFileOnly=1'}
if ($signing) {
    # Inno also signs the installed uninstaller and its temporary copies.
    $arguments += '/DSignRelease=1'
    $arguments += '/SEasyFormatPublisher=$q' + $signing.Tool.Replace('$','$$') + '$q ' +
        ($signing.Arguments -join ' ') + ' $f'
}
$arguments += (Join-Path $PSScriptRoot 'installer/EasyFormat.iss')
& $Compiler @arguments
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $output -PathType Leaf)) {throw 'Inno Setup 构建失败。'}
if ($signing) { Assert-EasyFormatSignature $output $signing }
Get-Item -LiteralPath $output | Select-Object FullName,Length,@{Name='Version'; Expression={$_.VersionInfo.ProductVersion}}
Get-FileHash -LiteralPath $output | Format-List Algorithm,Hash
