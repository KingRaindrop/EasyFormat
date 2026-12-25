# Run only with trusted, locally compiled -TestBuild installers. Test verbs never enter HKCU\Software\Classes.
param(
    [Parameter(Mandatory)][string]$Setup,
    [string]$UpgradeSetup,
    [switch]$SameVersionUpgrade,
    [string]$PreviousPayload,
    [switch]$CheckMigration,
    [string]$Python = 'python',
    [ValidateSet('en','zhcn')][string]$Language,
    [switch]$CheckExplorerMenu,
    [switch]$FileOnly,
    [switch]$SkipBundledTools,
    [switch]$ExternalToolsOnly,
    [switch]$SwitchToolsOnUpgrade,
    [string]$TestRoot = (Join-Path $PSScriptRoot '../releases'),
    [string]$Payload = (Join-Path $PSScriptRoot '../releases/native/EasyFormat')
)
$ErrorActionPreference = 'Stop'
if (!$IsWindows -or ![Environment]::Is64BitProcess) { throw 'Use Windows x64 PowerShell 7.' }
if ($FileOnly -and $CheckExplorerMenu) { throw 'File-only builds must not register Explorer verbs.' }
if ($SameVersionUpgrade -and (!$PreviousPayload -or !$UpgradeSetup)) {
    throw 'A same-version upgrade requires both the previous payload and the replacement installer.'
}
if ($PreviousPayload -and !$UpgradeSetup) { throw 'Use -PreviousPayload with -UpgradeSetup.' }
if ($ExternalToolsOnly -and $SwitchToolsOnUpgrade) { throw 'ExternalToolsOnly does not change installed engines.' }
if ($CheckMigration -and (!$PreviousPayload -or $SkipBundledTools -or $SwitchToolsOnUpgrade)) {
    throw 'Migration requires distinct payloads with bundled tools enabled throughout.'
}
$testName = if ($FileOnly) { 'EasyFormat File Test' } else { 'EasyFormat Install Test' }
$uninstallKey = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\EasyFormat.InstallTest.44875B8A_is1'
$registration = "HKCU:\$uninstallKey"
$menuRoot = 'HKCU:\Software\EasyFormat.InstallTest.44875B8A'
$prefsRoot = 'HKCU:\Software\EasyFormat.UninstallTest.44875B8A'
$prefs = Join-Path $prefsRoot 'EasyFormat'
$release = (Resolve-Path -LiteralPath $TestRoot).ProviderPath
$source = (Resolve-Path -LiteralPath $Payload).ProviderPath
$scratch = Join-Path $release ('installer-check-' + [guid]::NewGuid().ToString('N'))
$migration = Join-Path $scratch 'migration'
$testTemp = Join-Path $scratch 'temp'
$testState = Join-Path $scratch 'install-test.ini'
$protected = Join-Path $scratch '非空 目录'
$install = Join-Path $scratch '自定义 安装路径'
$alternate = Join-Path $scratch '禁止 重定位'
$external = Join-Path $scratch '外部 FFmpeg'
$testData = Join-Path $install 'uninstall-test-data'
$ipc = Join-Path $testData 'ipc'
$cache = Join-Path $testData 'cache\qtpipelinecache-x86_64-little_endian-llp64'
$initialExternal = $ExternalToolsOnly -and (!$PreviousPayload -or !(Test-Path -LiteralPath (Join-Path $PreviousPayload 'engines')))
if ($CheckMigration -and $initialExternal) { throw 'Migration requires the prior bundled engines.' }
$initialTools = !$SkipBundledTools -and !$initialExternal
$upgradeTools = $initialTools -xor $SwitchToolsOnUpgrade
$toolFiles = @('engines\ffmpeg\bin\ffmpeg.exe', 'engines\ffmpeg\bin\ffprobe.exe',
               'engines\ffmpeg\LICENSE', 'engines\ffmpeg\README.txt')
$marker = '用户文件.txt'
$sentinel = [guid]::NewGuid().ToString('N')
$userFiles = [Collections.Generic.List[string]]::new()
$activeProcess = $null

function Get-TestSetup([string]$Path) {
    $item = Get-Item -LiteralPath $Path
    if ($item.Name -cne 'EasyFormat-Setup-Test.exe' -or $item.VersionInfo.ProductName.TrimEnd() -cne $testName -or
        $item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Use the dedicated -TestBuild executable. Refusing to run a production installer.'
    }
    return $item.FullName
}

function Assert-TestIsolation([switch]$MenuExpected) {
    $node32 = $uninstallKey.Replace('Software\', 'Software\WOW6432Node\')
    foreach ($path in @("HKLM:\$uninstallKey", "HKLM:\$node32")) {
        if (Test-Path -LiteralPath $path) { throw "Unexpected machine-wide test registration $path" }
    }
    if ($FileOnly -and ((Test-Path -LiteralPath $registration) -or (Test-Path -LiteralPath "HKCU:\$node32"))) {
        throw 'A file-only test must never create a Windows uninstall registration.'
    }
    foreach ($folder in 'DesktopDirectory', 'Programs') {
        $shortcut = Join-Path ([Environment]::GetFolderPath($folder)) "$testName.lnk"
        if (Test-Path -LiteralPath $shortcut) { throw "Unexpected test shortcut $shortcut" }
    }
    if (!$MenuExpected) {
        if (Test-Path -LiteralPath $menuRoot) { throw "Unexpected test menu $menuRoot" }
        return
    }
    $labels = @{ en = 'Open with EasyFormat'; zhcn = '用 EasyFormat 打开' }
    $expectedLabels = if ($Language) { @($labels[$Language]) } else { $labels.Values }
    foreach ($extension in 'mp4', 'mp3', 'png', 'pdf') {
        $verb = "$menuRoot\SystemFileAssociations\.$extension\shell\EasyFormat.Desktop.Open"
        $properties = Get-ItemProperty -LiteralPath $verb
        $command = (Get-Item -LiteralPath "$verb\command").GetValue('')
        if ($properties.'EasyFormat.Desktop.Managed' -ne 1 -or $properties.MUIVerb -cnotin $expectedLabels -or
            $properties.MultiSelectModel -ne 'Single' -or $command -cne ('"{0}\EasyFormat.exe" --open="%1"' -f $install)) {
            throw "Incorrect test menu for .$extension"
        }
    }
    Write-Host 'Verified isolated Explorer verbs and quoted executable paths.'
}

function Get-CheckedFiles([string]$Directory) {
    $root = Get-Item -LiteralPath $Directory -Force
    if (!$root.PSIsContainer -or $root.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Unexpected directory $Directory"
    }
    foreach ($item in Get-ChildItem -LiteralPath $Directory -Force -Recurse) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            !$item.FullName.StartsWith($root.FullName + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "Unexpected link or path $($item.FullName)"
        }
        if (!$item.PSIsContainer) { $item }
    }
}

function Invoke-TestSetup([string]$Exe, [string]$Step, [string]$To, [switch]$Reject) {
    # Other EasyFormat installations have distinct paths and AppIds. Leave them running.
    foreach ($app in Get-Process -Name EasyFormat -ErrorAction SilentlyContinue) {
        if ($app.Path -and $app.Path.StartsWith($scratch + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "The test application is in use. Leaving it untouched: $($app.Path)"
        }
    }
    $log = Join-Path $scratch "$Step.log"
    $menu = $CheckExplorerMenu -and $Step -eq 'upgrade'
    $options = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', ('/LOG="{0}"' -f $log))
    if ($Step -ne 'uninstall') {
        if ($Language) { $options += "/LANG=$Language" }
        $options += '/SP-', '/NOCLOSEAPPLICATIONS', '/NORESTARTAPPLICATIONS', '/RESTARTEXITCODE=3010'
        $menuTask = if ($menu) { 'explorermenu' } else { '!explorermenu' }
        $withTools = if ($Step -eq 'upgrade') { $upgradeTools } else { $initialTools }
        $externalSetup = if ($Step -eq 'upgrade') { $ExternalToolsOnly } else { $initialExternal }
        $tasks = "!desktopicon,!startmenuicon,$menuTask"
        if (!$externalSetup) { $tasks += $(if ($withTools) { ',ffmpeg' } else { ',!ffmpeg' }) }
        $options += '/MERGETASKS="{0}"' -f $tasks
        if ($FileOnly) { $options += '/TESTSTATE="{0}"' -f $testState }
        if ($To) { $options += '/DIR="{0}"' -f $To }
    }
    # Only the test process needs these isolated extraction and external tools paths.
    $savedTemp, $savedTmp, $savedTools = $env:TEMP, $env:TMP, $env:FORMAT_FACTORY_FFMPEG_DIR
    try {
        $env:TEMP = $env:TMP = $testTemp
        $env:FORMAT_FACTORY_FFMPEG_DIR = $external
        $script:activeProcess = Start-Process -FilePath $Exe -ArgumentList $options -WindowStyle Hidden -PassThru
    } finally {
        $env:TEMP, $env:TMP, $env:FORMAT_FACTORY_FFMPEG_DIR = $savedTemp, $savedTmp, $savedTools
    }
    if (!$activeProcess.WaitForExit(180000)) { throw "Timeout during $Step. Inspect $log" }
    if (($activeProcess.ExitCode -eq 0) -eq $Reject.IsPresent) {
        throw "$Step returned $($activeProcess.ExitCode). Inspect $log"
    }
    if ($Step -eq 'uninstall') {
        # Inno can finish deleting its original executable from a temporary child.
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        while ((Test-Path -LiteralPath $registration) -or (Test-Path -LiteralPath $Exe) -or
               (Test-Path -LiteralPath ([IO.Path]::ChangeExtension($Exe, '.dat')))) {
            if ([DateTime]::UtcNow -ge $deadline) { throw "Uninstall did not finish cleanup. Inspect $log" }
            Start-Sleep -Milliseconds 100
        }
    }
    Assert-TestIsolation -MenuExpected:$menu
}

function Remove-TestUninstallHelper {
    # The uninstaller has already exited successfully. Give its temporary helper time to self-delete.
    $deadline = [DateTime]::UtcNow.AddSeconds(2)
    while (@(Get-ChildItem -LiteralPath $testTemp -Force).Count -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if ([IO.Path]::GetDirectoryName($scratch) -cne $release -or
        [IO.Path]::GetFileName($scratch) -cnotmatch '^installer-check-[0-9a-f]{32}$' -or
        $testTemp -cne (Join-Path $scratch 'temp')) { throw 'Unexpected temporary directory.' }
    foreach ($dir in $release, $scratch, $testTemp) {
        if ((Resolve-Path -LiteralPath $dir).ProviderPath -cne $dir -or
            (Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Unexpected link or location $dir"
        }
    }
    $items = @(Get-ChildItem -LiteralPath $testTemp -Force)
    if (!$items.Count) { return }
    $helper = $items[0]
    if ($items.Count -ne 1 -or !$helper.PSIsContainer -or $helper.Name -cnotmatch '^is-[A-Z0-9]{10}-uninstall\.tmp$' -or
        $helper.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        (Resolve-Path -LiteralPath $helper.FullName).ProviderPath -cne (Join-Path $testTemp $helper.Name)) {
        throw "Unexpected temporary content. Inspect $testTemp"
    }
    $files = @(Get-ChildItem -LiteralPath $helper.FullName -Force)
    if ($files.Count -ne 2 -or (Compare-Object @('_unins.tmp', '_unins-done.tmp') $files.Name -CaseSensitive)) {
        throw "Unexpected uninstaller helper contents. Inspect $testTemp"
    }
    foreach ($file in $files) {
        if ($file.PSIsContainer -or $file.LinkType -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint -or
            (Resolve-Path -LiteralPath $file.FullName).ProviderPath -cne (Join-Path $helper.FullName $file.Name)) {
            throw "Unexpected helper file $($file.FullName)"
        }
    }
    foreach ($file in $files) { Remove-Item -LiteralPath $file.FullName -Force }
    if (@(Get-ChildItem -LiteralPath $helper.FullName -Force).Count) { throw "Helper changed. Inspect $testTemp" }
    Remove-Item -LiteralPath $helper.FullName
}

function New-TestUserFile([string]$Directory, [string]$Name = $marker) {
    [void][IO.Directory]::CreateDirectory($Directory)
    $path = Join-Path $Directory $Name
    if (Test-Path -LiteralPath $path) { throw "Fixture path already exists: $path" }
    [IO.File]::WriteAllText($path, $sentinel)
    $userFiles.Add($path)
}

function Assert-TestUserFiles {
    foreach ($path in $userFiles) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf) -or [IO.File]::ReadAllText($path) -cne $sentinel) {
            throw "The installer changed an unmanaged file: $path"
        }
    }
}

function New-TestUninstallData {
    # TestBuild redirects all application state to these isolated locations.
    New-TestUserFile $testData
    # The queue journal and its results file are managed, but neighboring
    # files with similar names and paths recorded inside the journal are not.
    New-TestUserFile $testData 'queue-v1.json.backup'
    New-TestUserFile $testData 'queue-v1.results.personal'
    $journal = @{ path = (Join-Path $testData $marker) } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText((Join-Path $testData 'queue-v1.json'), $journal)
    [IO.File]::WriteAllText((Join-Path $testData 'queue-v1.results'), $journal)
    New-TestUserFile $ipc 'desktop-personal.lock'
    New-TestUserFile $cache 'my-cache'
    [IO.File]::WriteAllLines((Join-Path $testData 'recovery.ini'), @('[recovery]', 'pendingVideosV1=[]'))
    [IO.File]::WriteAllText((Join-Path $ipc ('desktop-' + $sentinel.Substring(0, 24) + '.lock')), 'test')
    [IO.File]::WriteAllText((Join-Path $cache ($sentinel + $sentinel)), 'test')
    if ($FileOnly) { return }
    foreach ($key in $prefsRoot, $prefs, "$prefs\appearance", "$prefs\conversion") {
        [void](New-Item -Path $key)
    }
    $appearance = @{ language = 'en'; accent = 'iris'; theme = 'dark'; switchMotion = 'true' }
    foreach ($name in $appearance.Keys) {
        [void](New-ItemProperty -LiteralPath "$prefs\appearance" -Name $name -Value $appearance[$name] -PropertyType String)
    }
    [void](New-ItemProperty -LiteralPath "$prefs\conversion" -Name 'resourcesV1' -Value '{}' -PropertyType String)
}

function Assert-TestPreferencesRemoved {
    if ($FileOnly) { return }
    foreach ($key in "$prefs\appearance", "$prefs\conversion", $prefs, $prefsRoot) {
        if (!(Test-Path -LiteralPath $key)) { continue }
        $entry = Get-Item -LiteralPath $key
        if ($entry.ValueCount -or $entry.SubKeyCount) { throw "Preferences remain after uninstall: $key" }
        Remove-Item -LiteralPath $key
    }
}

function Get-TestEntry {
    if (!$FileOnly) { return Get-ItemProperty -LiteralPath $registration }
    # Only the non-registry test build accepts this UTF-16 INI. Never source a command from it.
    $file = Get-Item -LiteralPath $testState -Force
    if ($file.PSIsContainer -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint -or
        $file.Length -gt 4096 -or $file.FullName -ne $testState) { throw 'Unexpected test state file.' }
    $section = ''
    $entry = @{}
    foreach ($line in [IO.File]::ReadAllLines($testState)) {
        if ($line -match '^\s*\[(.+)\]\s*$') { $section = $Matches[1]; continue }
        if ($section -eq 'Install' -and $line -match '^(InstallLocation|DisplayVersion)=(.*)$') {
            if ($entry.ContainsKey($Matches[1])) { throw 'Ambiguous file-only state.' }
            $entry[$Matches[1]] = $Matches[2]
        }
    }
    return $entry
}

function Get-TestUninstaller {
    $entry = Get-TestEntry
    $location = ([string]$entry.InstallLocation).TrimEnd('\')
    if ($location -notin @($install, $protected, $alternate)) { throw "Unexpected registered path $location" }
    $uninstaller = Join-Path $location 'unins000.exe'
    if ((!$FileOnly -and ([string]$entry.UninstallString).Trim('"') -ne $uninstaller) -or
        !(Test-Path -LiteralPath $uninstaller -PathType Leaf) -or
        !(Test-Path -LiteralPath (Join-Path $location 'unins000.dat') -PathType Leaf)) {
        throw "Refusing to run an unexpected uninstaller in $location"
    }
    # Never execute a command string from the registry or traverse a link during teardown.
    $null = Get-CheckedFiles $scratch
    return $uninstaller
}

function Assert-TestInstallation([bool]$WithTools) {
    $entry = Get-TestEntry
    if (([string]$entry.InstallLocation).TrimEnd('\') -ne $install -or !$entry.DisplayVersion -or
        (Test-Path -LiteralPath $alternate)) { throw 'Unexpected path, version or relocation.' }
    $null = Get-TestUninstaller
    Assert-TestUserFiles
    $expectedCount = $manifest.Count
    if (!$WithTools) { $expectedCount -= @($toolFiles | Where-Object { $manifest.ContainsKey($_) }).Count }
    $count = 0
    foreach ($file in Get-CheckedFiles $install) {
        $name = [IO.Path]::GetRelativePath($install, $file.FullName)
        if ($userFiles.Contains($file.FullName) -or $name -match '^unins000\.(exe|dat|msg)$') { continue }
        if (!$WithTools -and $name -in $toolFiles) { throw "Unselected tool was installed: $name" }
        if (!$manifest.ContainsKey($name) -or (Get-FileHash -LiteralPath $file.FullName).Hash -ne $manifest[$name]) {
            throw "Unexpected or damaged installed file $name"
        }
        $count++
    }
    if ($count -ne $expectedCount) { throw "Installed $count of $expectedCount expected files" }
    Write-Host "Verified $count installed SHA-256 digests, bundled tools $WithTools, version $($entry.DisplayVersion), path $install"
    return [version]$entry.DisplayVersion
}

$initial = Get-TestSetup $Setup
$upgrade = if ($UpgradeSetup) { Get-TestSetup $UpgradeSetup } else { $initial }
if ((Get-Item -LiteralPath $release).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Expected a local release folder.'
}
function Get-TestManifest([string]$Folder, [switch]$WithoutEngines) {
    $manifest = @{}
    foreach ($file in Get-CheckedFiles $Folder) {
        $name = [IO.Path]::GetRelativePath($Folder, $file.FullName)
        if ($name -eq 'EasyFormat.exe' -or $name -match '^(_internal|engines)\\') {
            $manifest[$name] = (Get-FileHash -LiteralPath $file.FullName).Hash
        }
    }
    if (!$manifest.ContainsKey('EasyFormat.exe') -or !$manifest.ContainsKey($icon)) { throw 'Incomplete source payload.' }
    if ($WithoutEngines) {
        if ((Test-Path -LiteralPath (Join-Path $Folder 'engines')) -or
            ($manifest.Keys -match '(^|\\)(ffmpeg|ffprobe)\.exe$')) {
            throw 'An external-tools payload must exclude both binaries and the engines directory.'
        }
    } elseif (Compare-Object $toolFiles @($manifest.Keys | Where-Object { $_ -like 'engines\*' })) {
        throw 'Expected only FFmpeg, ffprobe and both accompanying license and readme files in engines.'
    }
    return $manifest
}

function Invoke-CheckpointMigration([string]$Step) {
    $digest = $manifest['EasyFormat.exe']
    & $Python -I -B (Join-Path $PSScriptRoot 'test-release-migration.py') $Step $install $digest $migration
    if ($LASTEXITCODE -ne 0) { throw "Failed to $Step the migration fixture." }
}

$icon = '_internal\desktop_ui\assets\easyformat.ico'
$latest = Get-TestManifest $source -WithoutEngines:$ExternalToolsOnly
$manifest = if ($PreviousPayload) {
    $priorFolder = (Resolve-Path -LiteralPath $PreviousPayload).ProviderPath
    Get-TestManifest $priorFolder -WithoutEngines:$initialExternal
} else { $latest }
if ($ExternalToolsOnly -and $initialTools) {
    # The public update may not replace or remove any of the prior tools.
    # Verify the exact original files both before and after the upgrade.
    foreach ($name in $toolFiles) { $latest.Add($name, $manifest[$name]) }
}
if ($SameVersionUpgrade -and $manifest['EasyFormat.exe'] -eq $latest['EasyFormat.exe']) {
    throw 'Expected different application binaries for the same-version upgrade.'
}
if ($CheckMigration -and $manifest['EasyFormat.exe'] -eq $latest['EasyFormat.exe']) {
    throw 'An upgrade migration test requires genuinely different EasyFormat executables.'
}
Assert-TestIsolation
if (Test-Path -LiteralPath $registration) { throw 'An existing test installation is registered. Leaving it untouched.' }
if (Test-Path -LiteralPath $prefsRoot) { throw 'Existing test preferences found. Leaving them untouched.' }
[void](New-Item -Path $scratch -ItemType Directory)
[void](New-Item -Path $testTemp -ItemType Directory)
if ($FileOnly) {
    # Prime Windows INI APIs with a BOM so Chinese paths round-trip on every system locale.
    [IO.File]::WriteAllText($testState, '[Install]' + [Environment]::NewLine, [Text.Encoding]::Unicode)
    Write-Host 'File-only mode. Testing actual Inno files with simulated registration and no Explorer menu.'
}
Write-Host "Installer test folder $scratch"
try {
    New-TestUserFile $protected
    New-TestUserFile $external 'ffmpeg.exe'
    New-TestUserFile $external 'ffprobe.exe'
    Invoke-TestSetup $initial 'reject' $protected -Reject
    Assert-TestUserFiles
    if ((Test-Path -LiteralPath $registration) -or ($FileOnly -and (Get-TestEntry).Count) -or
        @(Get-ChildItem -LiteralPath $protected -Force).Count -ne 1) {
        throw 'Initial installation wrote to an unrelated nonempty directory.'
    }

    Invoke-TestSetup $initial 'install' $install
    $version = Assert-TestInstallation $initialTools
    New-TestUserFile $install
    if ($initialTools) {
        # Deselecting the tools on upgrade must not remove the whole directory.
        New-TestUserFile (Join-Path $install 'engines\ffmpeg\bin')
    }
    [IO.File]::WriteAllText((Join-Path $install $icon), 'repair fixture')
    Invoke-TestSetup $initial 'repair'
    if ((Assert-TestInstallation $initialTools) -ne $version) { throw 'Same-version repair changed the version.' }

    if ($CheckMigration) { Invoke-CheckpointMigration 'save' }
    [IO.File]::WriteAllText((Join-Path $install $icon), 'upgrade fixture')
    Invoke-TestSetup $upgrade 'upgrade' $alternate
    $manifest = $latest
    $actual = Assert-TestInstallation $upgradeTools
    if ($CheckMigration) {
        Invoke-CheckpointMigration 'resume'
        $mediaHashes = @{}
        foreach ($file in Get-CheckedFiles $migration) {
            $mediaHashes[$file.FullName] = (Get-FileHash -LiteralPath $file.FullName).Hash
        }
    }
    if ($SameVersionUpgrade) {
        if ($actual -ne $version) { throw 'Repack changed the version.' }
    } elseif ($actual -lt $version -or ($UpgradeSetup -and $actual -eq $version)) {
        throw 'Upgrade version did not increase.'
    }
    New-TestUninstallData
} finally {
    $hasEntry = if ($FileOnly) { (Get-TestEntry).InstallLocation } else { Test-Path -LiteralPath $registration }
    if ($activeProcess -and $activeProcess.HasExited -and $hasEntry) {
        $tempWasEmpty = !(Get-ChildItem -LiteralPath $testTemp -Force)
        Invoke-TestSetup (Get-TestUninstaller) 'uninstall'
    }
}
if (Test-Path -LiteralPath $registration) { throw 'Test uninstall entry was not removed.' }
Assert-TestPreferencesRemoved
foreach ($name in 'queue-v1.json', 'queue-v1.results') {
    if (Test-Path -LiteralPath (Join-Path $testData $name)) { throw "Queue state remains after uninstall: $name" }
}
Assert-TestUserFiles
if ($tempWasEmpty) { Remove-TestUninstallHelper }
$expected = @('reject.log', 'install.log', 'repair.log', 'upgrade.log', 'uninstall.log')
if ($CheckMigration) {
    foreach ($name in 'fixture.mp4', 'h264\fixture.mp4', 'hevc\fixture.mp4') {
        $path = Join-Path $migration $name
        if (!$mediaHashes.ContainsKey($path) -or (Get-FileHash -LiteralPath $path).Hash -ne $mediaHashes[$path]) {
            throw "Migration input or result changed during uninstall. Inspect $scratch"
        }
        $expected += [IO.Path]::GetRelativePath($scratch, $path)
    }
}
$expected += @($userFiles | ForEach-Object { [IO.Path]::GetRelativePath($scratch, $_) })
if ($FileOnly) { $expected += 'install-test.ini' }
$files = @(Get-CheckedFiles $scratch)
$names = @($files | ForEach-Object { [IO.Path]::GetRelativePath($scratch, $_.FullName) })
$difference = Compare-Object $expected $names
if ($difference) { throw "Unexpected files after uninstall: $($difference.InputObject). Inspect $scratch" }
foreach ($file in $files) { Remove-Item -LiteralPath $file.FullName -Force }
$dirs = @((Join-Path $migration 'h264'), (Join-Path $migration 'hevc'), $migration, $cache, (Join-Path $testData 'cache'), $ipc, $testData, $external,
          (Join-Path $install 'engines\ffmpeg\bin'), (Join-Path $install 'engines\ffmpeg'), (Join-Path $install 'engines'),
          $install, $protected, $testTemp, $scratch)
foreach ($dir in $dirs) {
    if (!(Test-Path -LiteralPath $dir)) { continue }
    if (@(Get-ChildItem -LiteralPath $dir -Force).Count) { throw "Unexpected directories after uninstall. Inspect $dir" }
    Remove-Item -LiteralPath $dir
}
Write-Host 'Passed directory guards, repair, upgrade, tool selection, uninstall cleanup and user file preservation.'
