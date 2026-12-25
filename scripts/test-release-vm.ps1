#requires -Version 7.0
# Run only inside a clean, disposable Windows x64 guest with an interactive
# desktop. Copy the local release files into the guest before taking a snapshot.
# Use a fresh snapshot for each historical build. Restore it after the test.
param(
    [Parameter(Mandatory)][string]$PreviousSetup,
    [Parameter(Mandatory)][string]$Setup,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$SetupSha256,
    [switch]$DisposableWindowsVm,
    [switch]$ExternalToolsOnly,
    [switch]$Interactive
)
$ErrorActionPreference = 'Stop'
if (!$DisposableWindowsVm -or !$IsWindows -or ![Environment]::Is64BitProcess -or ![Environment]::UserInteractive) {
    throw 'Use -DisposableWindowsVm only in a clean interactive Windows x64 guest.'
}
$machine = Get-CimInstance -ClassName Win32_ComputerSystem
if ($machine.Model -notmatch '^(Virtual Machine|VMware Virtual Platform|VirtualBox|KVM|QEMU|Parallels Virtual Platform)$') {
    throw 'No recognized virtual machine. Refusing to run production installers.'
}

# Both historical installers have pinned digests. Verify the new one against
# its separately recorded release digest before each invocation.
$legacy = @{
    '1.6.0' = '240CDC124D4B0E18502559C63D8E3CD84529D96D2B46064352361974AB1A9435'
    '1.7.0' = '6255D0C684359FD6E9E28044097E5F4C8C499B0D344894B82B1EBA16A9D5135F'
}
function Get-ProductionPackage([string]$File, [switch]$Prior) {
    $item = Get-Item -LiteralPath $File -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $item.VersionInfo.ProductName.Trim() -cne 'EasyFormat' -or $item.PSIsContainer) {
        throw 'Expected a local official EasyFormat setup file.'
    }
    $ver = [version]$item.VersionInfo.ProductVersion.Trim()
    if ($ver.Revision -ne 0) { throw 'Unexpected setup version.' }
    $versionName = $ver.ToString(3)
    $expectedDigest = if ($Prior) { $legacy[$versionName] } else { $SetupSha256 }
    if (!$expectedDigest -or (Get-FileHash -LiteralPath $item.FullName).Hash -ne $expectedDigest) {
        throw "Unknown or changed setup $versionName"
    }
    return @{ Path=$item.FullName; Version=$versionName; Digest=$expectedDigest }
}
$priorRelease = Get-ProductionPackage $PreviousSetup -Prior
$newRelease = Get-ProductionPackage $Setup
if ([version]$newRelease.Version -le [version]$priorRelease.Version) { throw 'An actual version increase is required.' }

$registration = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\EasyFormat.Desktop.Windows.x64_is1'
$settings = 'HKCU:\Software\EasyFormat'
$profiles = @((Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'EasyFormat'),
              (Join-Path ([Environment]::GetFolderPath('UserProfile')) 'AppData/LocalLow/EasyFormat'))
$links = foreach ($location in 'DesktopDirectory','Programs') {
    Join-Path ([Environment]::GetFolderPath($location)) 'EasyFormat.lnk'
}
function Get-EasyFormatVerbs {
    Get-ChildItem -LiteralPath 'HKCU:\Software\Classes\SystemFileAssociations' -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.PSPath 'shell\EasyFormat.Desktop.Open' } |
        Where-Object { Test-Path -LiteralPath $_ }
}
$menu = @(Get-EasyFormatVerbs)
foreach ($path in (@($registration, $settings) + $profiles + $links + $menu)) {
    if (Test-Path -LiteralPath $path) { throw "Existing EasyFormat state, use a fresh guest. $path" }
}
if (Get-Process -Name EasyFormat -ErrorAction SilentlyContinue) { throw 'The application is running.' }
$private = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) ('EasyFormatQA-' + [guid]::NewGuid().ToString('N'))
if ($private -notmatch '^[A-Za-z]:\\' -or [IO.DriveInfo]::new([IO.Path]::GetPathRoot($private)).DriveType -ne 'Fixed') {
    throw 'A guest-local user profile on a fixed volume is required.'
}
[void](New-Item -ItemType Directory -Path $private)
$installPath = Join-Path $private '旧版升级 Application'
$programPath = Join-Path $installPath 'EasyFormat.exe'
$tester = Join-Path $PSScriptRoot 'test-native-package.ps1'
Write-Host "VM-only test, logs and fixtures in $private"

function Invoke-ProductionSetup([hashtable]$Release, [string]$Action) {
    if ((Get-FileHash -LiteralPath $Release.Path).Hash -ne $Release.Digest) { throw 'Setup digest changed.' }
    $externalUpdate = $ExternalToolsOnly -and $Action -eq 'upgrade'
    $selection = if ($externalUpdate) { 'desktopicon,startmenuicon,!explorermenu' }
                 else { 'ffmpeg,desktopicon,startmenuicon,!explorermenu' }
    $options = @('/NORESTART', '/SP-', '/LANG=zhcn', '/NOCLOSEAPPLICATIONS', '/NORESTARTAPPLICATIONS',
                 ('/MERGETASKS="{0}"' -f $selection),
                 ('/DIR="{0}"' -f $installPath), ('/LOG="{0}\{1}.log"' -f $private,$Action))
    $params = @{FilePath=$Release.Path; PassThru=$true; Wait=$true}
    if ($Interactive) {
        Write-Host 'Keep the proposed installation path. Do not launch the program at the end.'
        if ($externalUpdate) { Write-Host 'Verify the external tools notice and no FFmpeg checkbox.' }
        else { Write-Host 'Enable both supplied tools.' }
    } else {
        $params.WindowStyle = 'Hidden'
        $options += '/VERYSILENT','/SUPPRESSMSGBOXES'
    }
    $child = Start-Process @params -ArgumentList $options
    if ($child.ExitCode -ne 0) { throw "$Action failed with code $($child.ExitCode)" }
    $entry = Get-ItemProperty -LiteralPath $registration
    if ($entry.InstallLocation.TrimEnd('\') -ne $installPath -or $entry.DisplayVersion -ne $Release.Version) {
        throw 'Unexpected version or installation folder.'
    }
    foreach ($file in 'EasyFormat.exe','engines\ffmpeg\bin\ffmpeg.exe','engines\ffmpeg\bin\ffprobe.exe') {
        $item = Get-Item -LiteralPath (Join-Path $installPath $file)
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected installed link.' }
    }
    Write-Host "Verified $Action $($entry.DisplayVersion)"
}

Invoke-ProductionSetup $priorRelease 'install'
$previousDigest = (Get-FileHash -LiteralPath $programPath).Hash
# The UI automation targets Chinese controls and the test starts with a blank guest profile.
[void](New-Item -Path "$settings\EasyFormat\appearance" -Force)
[void](New-ItemProperty -LiteralPath "$settings\EasyFormat\appearance" -Name language -Value zh_CN -PropertyType String)
$firstRun = Join-Path $private 'resume'
$secondRun = Join-Path $private 'uninstall'
$upgradeAction = {
    Invoke-ProductionSetup $newRelease 'upgrade'
    if ((Get-FileHash -LiteralPath $programPath).Hash -eq $previousDigest -or
        (Get-Item -LiteralPath $programPath).VersionInfo.ProductVersion.Trim() -ne ($newRelease.Version + '.0')) {
        throw 'The new application was not installed.'
    }
    if ((Get-ItemProperty -LiteralPath "$settings\EasyFormat\appearance").language -ne 'zh_CN') {
        throw 'The upgrade changed the language preference.'
    }
}
& $tester -Exe $programPath -Scratch $firstRun -Resume -AfterCheckpoint $upgradeAction
& $tester -Exe $programPath -Scratch $secondRun -Resume -LeaveCheckpoint
$pending = Join-Path $secondRun '已转换\.easyformat-resume'
if (!(Get-ChildItem -LiteralPath $pending -Filter '*.mp4' -File)) { throw 'Missing pending checkpoint.' }
$sentinels = @{}
foreach ($file in (Join-Path $firstRun '视频便携校验.mp4'), (Join-Path $secondRun '视频便携校验.mp4'),
                  (Join-Path $firstRun '已转换\视频便携校验.mp4')) {
    $sentinels[$file] = (Get-FileHash -LiteralPath $file).Hash
}

$uninstall = Join-Path $installPath 'unins000.exe'
if ((Get-ItemProperty -LiteralPath $registration).UninstallString.Trim('"') -ne $uninstall -or
    (Get-Item -LiteralPath $uninstall).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Unexpected uninstaller path.'
}
$remove = Start-Process -FilePath $uninstall -WindowStyle Hidden -PassThru -Wait -ArgumentList @(
    '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',('/LOG="{0}\uninstall.log"' -f $private))
if ($remove.ExitCode -ne 0) { throw "Uninstall failed with code $($remove.ExitCode)" }
$deadline = [datetime]::UtcNow.AddSeconds(20)
while ((Test-Path -LiteralPath $uninstall) -and [datetime]::UtcNow -lt $deadline) { Start-Sleep -Milliseconds 200 }
foreach ($path in (@($registration, $settings, $installPath) + $profiles + $links + @(Get-EasyFormatVerbs))) {
    if (Test-Path -LiteralPath $path) { throw "Left behind after uninstall. $path" }
}
if ((Test-Path -LiteralPath $pending) -and (Get-ChildItem -LiteralPath $pending -Force)) {
    throw 'Uninstaller did not clear verified pending segments.'
}
foreach ($file in $sentinels.Keys) {
    if ((Get-FileHash -LiteralPath $file).Hash -ne $sentinels[$file]) { throw "User file changed. $file" }
}
Write-Host 'Verified real upgrade, recovery, uninstall cleanup and original files. Revert the VM snapshot.'
