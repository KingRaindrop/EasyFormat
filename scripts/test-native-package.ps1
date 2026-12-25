param([Parameter(Mandatory)][string]$Exe, [Parameter(Mandatory)][string]$Scratch, [switch]$SourceDetails, [switch]$SwitchMotion,
      [ValidateSet('hevc_nvenc','hevc_qsv','hevc_amf','libx265')][string]$ExpectedEncoder,
      [switch]$CpuSegments, [switch]$CpuAuto, [switch]$GpuPipeline, [switch]$Resume,
      [scriptblock]$AfterCheckpoint, [switch]$LeaveCheckpoint)
$ErrorActionPreference = 'Stop'
if (($AfterCheckpoint -or $LeaveCheckpoint) -and !$Resume) { throw 'Checkpoint options require -Resume.' }
if ($Resume -and ($SourceDetails -or $SwitchMotion -or $CpuSegments -or $CpuAuto -or $GpuPipeline -or $ExpectedEncoder)) {
    throw 'Run -Resume on its own. It uses a longer input and explicitly selects CPU encoding.'
}
if ($CpuSegments -and $CpuAuto) { throw 'Test the two CPU modes in separate runs.' }
if ($GpuPipeline -and ($CpuSegments -or $CpuAuto)) { throw 'Test the CPU and GPU modes in separate runs.' }
if (-not $IsWindows) { throw 'This check requires the Windows GUI.' }
$exePath = (Resolve-Path -LiteralPath $Exe).Path
$root = Split-Path -Parent $exePath
$ffmpeg = Join-Path $root 'engines/ffmpeg/bin/ffmpeg.exe'
$ffprobe = Join-Path $root 'engines/ffmpeg/bin/ffprobe.exe'
$Scratch = [System.IO.Path]::GetFullPath($Scratch)
if (Test-Path -LiteralPath $Scratch) { throw 'Use a new scratch directory.' }
function Assert-IdleDesktop {
    $existing = Get-CimInstance -ClassName Win32_Process | Where-Object {
        $_.Name -eq 'EasyFormat.exe' -or ($_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'desktop_app(\.py|\s|$)')
    }
    if ($existing) { throw 'Close EasyFormat before exercising single-instance package startup.' }
}

$source = Join-Path $Scratch '视频便携校验.mp4'
# Qt may use LocalLow for low-integrity launches, even when PowerShell uses Local.
$dataRoots = @(
    Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'EasyFormat'
    Join-Path ([Environment]::GetFolderPath('UserProfile')) 'AppData/LocalLow/EasyFormat'
) | Sort-Object -Unique
function Assert-RecoveryState([switch]$Pending, [switch]$BeforeLaunch) {
    & (Join-Path $PSScriptRoot 'check-native-state.ps1') -DataRoots $dataRoots -Source $source `
        -Pending:$Pending -BeforeLaunch:$BeforeLaunch
}
Assert-IdleDesktop
Assert-RecoveryState -BeforeLaunch
[void](New-Item -ItemType Directory -Path $Scratch)
if ($Resume) {
    & $ffmpeg -v error -nostdin -n -f lavfi -i 'testsrc2=size=960x540:rate=24:duration=75' -f lavfi -i 'sine=frequency=630:duration=75' -c:v libx264 -preset ultrafast -c:a aac $source
} else {
    & $ffmpeg -v error -n -f lavfi -i 'testsrc2=size=640x480:rate=15:duration=0.55' -f lavfi -i 'sine=frequency=630:duration=0.55' -c:v libx264 -c:a aac $source
}
if ($LASTEXITCODE -ne 0) { throw 'Failed to create verification input.' }
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class WorkbenchInput {
    private delegate bool EnumCallback(IntPtr window, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumCallback callback, IntPtr data);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr handle, out uint processId);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetWindowText(IntPtr handle, StringBuilder text, int maxCount);
    public static IntPtr FindWindowForProcess(uint processId, string caption) {
        IntPtr result = IntPtr.Zero;
        var title = new StringBuilder(256);
        EnumWindows((window, _) => {
            if (!IsWindowVisible(window)) return true;
            GetWindowThreadProcessId(window, out uint owner);
            if (owner != processId) return true;
            title.Clear();
            GetWindowText(window, title, title.Capacity);
            if (title.ToString() != caption) return true;
            result = window;
            return false;
        }, IntPtr.Zero);
        return result;
    }
    [StructLayout(LayoutKind.Sequential)] public struct Point { public int X; public int Y; }
    [DllImport("user32.dll")] private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr handle, ref Point point);
    [DllImport("user32.dll", SetLastError=true)] private static extern bool PostMessageW(IntPtr handle, uint message, IntPtr wParam, IntPtr lParam);
    public static void Click(IntPtr handle, int x, int y) {
        var previous = SetThreadDpiAwarenessContext(new IntPtr(-4));
        try {
            var pt = new Point { X = x, Y = y };
            if (!ScreenToClient(handle, ref pt)) throw new InvalidOperationException("Invalid window handle");
            var location = new IntPtr((pt.Y << 16) | (pt.X & 0xffff));
            if (!PostMessageW(handle, 0x200, IntPtr.Zero, location) ||
                !PostMessageW(handle, 0x201, new IntPtr(1), location) ||
                !PostMessageW(handle, 0x202, IntPtr.Zero, location))
                throw new InvalidOperationException("Unable to queue targeted mouse click");
        } finally { if (previous != IntPtr.Zero) SetThreadDpiAwarenessContext(previous); }
    }
    public static void Arrow(IntPtr handle, int key) {
        if (!PostMessageW(handle, 0x100, new IntPtr(key), new IntPtr(1)) ||
            !PostMessageW(handle, 0x101, new IntPtr(key), new IntPtr(unchecked((int)0xc0000001))))
            throw new InvalidOperationException("Could not send a key to the test window");
    }
}
'@

function Find-Button($Window, [string]$Name, [int]$Seconds, [switch]$Enabled) {
    $filter = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Name)
    $deadline = [datetime]::UtcNow.AddSeconds($Seconds)
    $lastError = $null
    while ([datetime]::UtcNow -lt $deadline) {
        try {
            $widget = $Window.FindFirst([Windows.Automation.TreeScope]::Descendants, $filter)
            if ($widget -and (-not $Enabled -or $widget.Current.IsEnabled)) { return $widget }
        } catch [System.Management.Automation.MethodInvocationException] {
            # Qt replaces the inspector widgets when a new plan arrives. UIA
            # may briefly see a stale provider while traversing its descendants.
            $lastError = $_.Exception.GetBaseException().Message
        }
        Start-Sleep -Milliseconds 120
    }
    throw ("Could not find control: $Name. $lastError")
}

function Click-Button($Button, [IntPtr]$Handle) {
    $rect = $Button.Current.BoundingRectangle
    if ($rect.IsEmpty -or $Button.Current.IsOffscreen) { throw "Control is not visible: $($Button.Current.Name)" }
    [WorkbenchInput]::Click($Handle, [int]($rect.X + $rect.Width / 2), [int]($rect.Y + $rect.Height / 2))
}

function Test-SourceDetails($Window, $Process) {
    Click-Button (Find-Button $Window '源文件详情' 10 -Enabled) $Process.MainWindowHandle
    $deadline = [datetime]::UtcNow.AddSeconds(10)
    do {
        $handle = [WorkbenchInput]::FindWindowForProcess($Process.Id, '源文件详情')
        if ($handle -ne [IntPtr]::Zero) { break }
        Start-Sleep -Milliseconds 120
    } while ([datetime]::UtcNow -lt $deadline)
    if ($handle -eq [IntPtr]::Zero) { throw 'Source details dialog did not open.' }
    $dialog = [Windows.Automation.AutomationElement]::FromHandle($handle)
    Click-Button (Find-Button $dialog '文本报告' 10 -Enabled) $handle
    $report = Find-Button $dialog '源文件文本报告' 10 -Enabled
    $pattern = $report.GetCurrentPattern([Windows.Automation.TextPattern]::Pattern)
    $text = $pattern.DocumentRange.GetText(-1)
    foreach ($value in '视频信息','音频信息','640 × 480 px','平均帧率：15 fps','原始采样位深：未报告') {
        if (-not $text.Contains($value)) { throw "Missing report data: $value" }
    }
    [void](Find-Button $dialog '复制完整报告' 10 -Enabled)
    Click-Button (Find-Button $dialog '关闭' 10 -Enabled) $handle
    Write-Host 'Packaged UI verified: extended media facts and the read-only report are available.'
}

function Test-SwitchMotion($Window, $Process) {
    $filter = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::AutomationIdProperty, 'showSettings')
    $settings = $Window.FindFirst([Windows.Automation.TreeScope]::Descendants, $filter)
    if (-not $settings) { $settings = Find-Button $Window '工具链设置' 10 -Enabled }
    Click-Button $settings $Process.MainWindowHandle
    $deadline = [datetime]::UtcNow.AddSeconds(10)
    do {
        $handle = [WorkbenchInput]::FindWindowForProcess($Process.Id, '设置 · EasyFormat')
        if ($handle -ne [IntPtr]::Zero) { break }
        Start-Sleep -Milliseconds 120
    } while ([datetime]::UtcNow -lt $deadline)
    if ($handle -eq [IntPtr]::Zero) { throw 'Settings did not open.' }
    $dialog = [Windows.Automation.AutomationElement]::FromHandle($handle)
    [void](Find-Button $dialog '界面语言' 10 -Enabled)
    [void](Find-Button $dialog '诊断记录' 10 -Enabled)
    Click-Button (Find-Button $dialog '外观' 10 -Enabled) $handle
    foreach ($name in '暖阳金','杏子橙','鸢尾蓝','青柠绿','摩卡棕','恢复默认色') {
        [void](Find-Button $dialog $name 5 -Enabled)
    }
    Click-Button (Find-Button $dialog '常规与引擎' 10 -Enabled) $handle
    [void](Find-Button $dialog '操作模式和格式切换动画' 10 -Enabled)
    Click-Button (Find-Button $dialog '转换与资源' 10 -Enabled) $handle
    foreach ($name in '实时负载','转换优先级','批次并发','GPU 并发','CPU 占用上限','GPU 编码负载阈值','恢复资源默认值') {
        [void](Find-Button $dialog $name 5 -Enabled)
    }
    Click-Button (Find-Button $dialog '完成' 10 -Enabled) $handle
    Write-Host 'Packaged UI verified: native motion preference, live resource page and conversion settings are available.'
}

function Set-ParallelOptions($Window, $Process) {
    # Send keys only to the test window, after focusing the specified Qt control.
    function Select-ControlStep([string]$Name, [int]$Key, [int]$Count) {
        $filter = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Name)
        $field = $Window.FindAll([Windows.Automation.TreeScope]::Descendants, $filter) |
            Where-Object { $_.Current.IsKeyboardFocusable } | Select-Object -First 1
        if (-not $field) { throw "Missing focusable control $Name." }
        for ($tab = 0; $tab -lt 45 -and -not $field.Current.HasKeyboardFocus; $tab++) {
            [WorkbenchInput]::Arrow($Process.MainWindowHandle, 0x09)
            Start-Sleep -Milliseconds 70
        }
        if (-not $field.Current.HasKeyboardFocus) { throw "Focus could not reach $Name." }
        for ($index = 0; $index -lt $Count; $index++) {
            [WorkbenchInput]::Arrow($Process.MainWindowHandle, $Key)
            Start-Sleep -Milliseconds 80
        }
    }
    Select-ControlStep '视频加速' 0x28 1
    [void](Find-Button $Window 'CPU · libx265' 5)
    if ($Resume) { return }
    Click-Button (Find-Button $Window '展开设置' 5 -Enabled) $Process.MainWindowHandle
    [void](Find-Button $Window '智能分配线程和分段' 5 -Enabled)
    if ($CpuAuto) { return }
    Select-ControlStep '智能分配线程和分段' 0x20 1
    [void](Find-Button $Window 'CPU 编码线程数，0 为自动' 5 -Enabled)
    Select-ControlStep 'CPU 编码线程数，0 为自动' 0x26 5
    Select-ControlStep '单文件分段并行' 0x28 1
    Start-Sleep -Milliseconds 300
    $names = $Window.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition) |
        ForEach-Object { $_.Current.Name }
    if (-not ($names -match '5 线程.*2 段')) { throw 'Thread or segment selection did not reach the preview.' }
    Write-Host 'Packaged UI verified: CPU libx265, 5 encoding threads and two segments.'
}

function Start-Workbench([switch]$Empty) {
    Assert-IdleDesktop
    # Every launch, including a restart, can consume crash records or update
    # a video recovery entry. Never use an existing user session as a fixture.
    Assert-RecoveryState -BeforeLaunch -Pending:$Empty
    $oldToolsDir, $oldQpa = $env:FORMAT_FACTORY_FFMPEG_DIR, $env:QT_QPA_PLATFORM
    try {
        $env:FORMAT_FACTORY_FFMPEG_DIR = $null
        $env:QT_QPA_PLATFORM = $null
        $options = @{}
        if (-not $Empty) { $options.ArgumentList = '--open="' + $source + '"' }
        # The window under test must be visible for Qt UI Automation.
        Start-Process -FilePath $exePath @options -WorkingDirectory $Scratch -PassThru
    } finally {
        $env:FORMAT_FACTORY_FFMPEG_DIR = $oldToolsDir
        $env:QT_QPA_PLATFORM = $oldQpa
    }
}

function Wait-Workbench($Process) {
    $deadline = [datetime]::UtcNow.AddSeconds(25)
    do {
        $process.Refresh()
        if ($process.HasExited) { throw "EasyFormat exited with code $($process.ExitCode)." }
        if ($process.MainWindowTitle -like '*精密媒体工作台*') { break }
        Start-Sleep -Milliseconds 120
    } while ([datetime]::UtcNow -lt $deadline)
    if ($process.MainWindowTitle -notlike '*精密媒体工作台*') { throw 'Native workbench did not open.' }
    return [Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)
}

$process = Start-Workbench
try {
    $window = Wait-Workbench $process
    [void](Find-Button $window '转换就绪文件' 20 -Enabled)  # The packaged file and FFmpeg have been loaded.
    if ($SourceDetails) { Test-SourceDetails $window $process }
    if ($SwitchMotion) { Test-SwitchMotion $window $process }
    Click-Button (Find-Button $window '明确转码' 10 -Enabled) $process.MainWindowHandle
    foreach ($codec in 'H.264','HEVC (H.265)','AV1','VP9') { [void](Find-Button $window $codec 10 -Enabled) }
    Click-Button (Find-Button $window 'HEVC (H.265)' 10 -Enabled) $process.MainWindowHandle
    foreach ($caption in '视频高级设置','展开设置','预计体积','预计压缩率','预计用时') {
        [void](Find-Button $window $caption 10)
    }
    Write-Host 'Packaged UI verified: video settings and size, compression and duration estimates are present.'
    if ($ExpectedEncoder) {
        $vendor = @{ hevc_nvenc = 'NVIDIA NVENC'; hevc_qsv = 'Intel QSV'; hevc_amf = 'AMD AMF'; libx265 = 'CPU' }
        [void](Find-Button $window "$($vendor[$ExpectedEncoder]) · $ExpectedEncoder" 10)
        Write-Host "Packaged UI verified: automatically selected $ExpectedEncoder."
    }
    if ($CpuSegments -or $CpuAuto -or $Resume) {
        # Let the HEVC preview replace its widgets before moving keyboard focus.
        [void](Find-Button $window '1 项已通过预览' 10)
        Start-Sleep -Milliseconds 300
        Set-ParallelOptions $window $process
    }
    Start-Sleep -Milliseconds 300
    if ($Resume) {
        Assert-RecoveryState
        [void](Find-Button $window '1 个本地文件' 5)
    }
    Click-Button (Find-Button $window '转换就绪文件' 20 -Enabled) $process.MainWindowHandle
    $out = Join-Path $Scratch '已转换'
    if ($Resume) {
        $cache = Join-Path $out '.easyformat-resume'
        $cancel = Find-Button $window '取消批次' 10 -Enabled
        $deadline = [datetime]::UtcNow.AddSeconds(90)
        do {
            # Completed segments live directly under the cache. Active encoder
            # outputs in a staging subfolder are not yet checkpoints.
            if ([IO.Directory]::Exists($cache) -and [IO.Directory]::GetFiles($cache, '*.mp4').Length) { break }
            if ($process.HasExited -or [datetime]::UtcNow -ge $deadline) { throw 'No video segment was saved.' }
            Start-Sleep -Milliseconds 40
        } while ($true)
        Click-Button $cancel $process.MainWindowHandle
        [void](Find-Button $window '继续转换' 15 -Enabled)
        [void](Find-Button $window '1 项视频未完成' 10)
        Assert-RecoveryState -Pending
        $saved = [IO.Directory]::GetFiles($cache, '*.mp4').Length
        if (-not $saved -or [IO.Directory]::GetFiles($out, '*.mp4').Length) { throw 'Expected saved parts and no published output after cancel.' }
        Write-Host "Cancelled after $saved saved segment(s). Restarting the packaged application without arguments."
        if (-not $process.CloseMainWindow() -or -not $process.WaitForExit(15000)) { throw 'Test window did not close.' }
        Assert-RecoveryState -Pending
        # Optional upgrade occurs while the application is fully closed.
        if ($AfterCheckpoint) { & $AfterCheckpoint }
        if ($LeaveCheckpoint) { return }
        $process = Start-Workbench -Empty
        $window = Wait-Workbench $process
        [void](Find-Button $window '1 项视频未完成' 10)
        [void](Find-Button $window '0 个本地文件' 5)
        [void](Find-Button $window ([IO.Path]::GetFileName($source)) 5)
        $restore = Find-Button $window '恢复到队列' 20 -Enabled
        Assert-RecoveryState -Pending
        Click-Button $restore $process.MainWindowHandle
        [void](Find-Button $window 'CPU · libx265' 15)
        [void](Find-Button $window '1 个本地文件' 5)
        $start = Find-Button $window '转换就绪文件' 20 -Enabled
        Assert-RecoveryState -Pending
        Click-Button $start $process.MainWindowHandle
    }
    $deadline = [datetime]::UtcNow.AddSeconds($(if ($Resume) { 180 } else { 30 }))
    $result = $null
    do {
        if (Test-Path -LiteralPath $out) {
            $result = Get-ChildItem -LiteralPath $out -File -Filter '*.mp4' | Select-Object -First 1
            if ($result) { break }
        }
        Start-Sleep -Milliseconds 120
    } while ([datetime]::UtcNow -lt $deadline)
    if (-not $result) { throw 'The packaged run did not publish a video.' }
    $streams = (& $ffprobe -v error -of json -show_entries 'stream=codec_name,codec_tag_string' $result.FullName | Out-String | ConvertFrom-Json).streams
    if ($LASTEXITCODE -ne 0 -or $streams[0].codec_name -ne 'hevc' -or $streams[0].codec_tag_string -ne 'hvc1' -or $streams[1].codec_name -ne 'aac') {
        throw 'Expected HEVC/hvc1 video and retained AAC in the resulting MP4.'
    }
    if ($CpuSegments) {
        $frames = (& $ffprobe -v error -select_streams v:0 -show_frames -show_entries frame=key_frame -of json $result.FullName | Out-String | ConvertFrom-Json).frames
        if ($LASTEXITCODE -ne 0 -or $frames.Count -ne 9 -or $frames[4].key_frame -ne 1) {
            throw 'Expected nine frames with a new keyframe at the second segment.'
        }
        & $ffmpeg -v error -nostdin -xerror -i $result.FullName -f null -
        if ($LASTEXITCODE -ne 0) { throw 'Segmented output did not decode.' }
        Write-Host 'Packaged UI verified: HEVC decoded through the join with all nine frames.'
    }
    if ($CpuAuto -or $GpuPipeline -or $Resume) {
        $pattern = if ($Resume) { '^断点续转.*已复用 [1-9]\d* 段' }
                   elseif ($CpuAuto) { 'CPU 负载.*线程预算 \d+.*整片转换.*已调整 \d+ 次' }
                   else { '^GPU 全流程.*解码.*(NVENC|QSV|AMF) 编码' }
        $deadline = [datetime]::UtcNow.AddSeconds(5)
        $choice = $null
        do {
            # Publication can precede the Qt refresh that replaces the progress
            # widgets. A stale automation element is transient during that update.
            try {
                $choice = $window.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition) |
                    ForEach-Object { $_.Current.Name } |
                    Where-Object { $_ -match $pattern } | Select-Object -First 1
            } catch {
                if ($process.HasExited -or [datetime]::UtcNow -ge $deadline) { throw }
                $window = [Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)
            }
            if ($choice) { break }
            Start-Sleep -Milliseconds 100
        } while ([datetime]::UtcNow -lt $deadline)
        if (-not $choice) { throw "Expected conversion details after completion matching $pattern." }
        Write-Host "Packaged UI verified: $choice"
    }
    if ($Resume) {
        [void](Find-Button $window '已写出 1 个文件' 10)
        Assert-RecoveryState
        if ([IO.Directory]::GetFiles($out, '*.mp4').Length -ne 1 -or
            ([IO.Directory]::Exists($cache) -and [IO.Directory]::GetFiles($cache, '*.mp4').Length)) {
            throw 'Expected exactly one published video and no remaining saved segments.'
        }
        $frames = & $ffprobe -v error -select_streams v:0 -count_frames -show_entries stream=nb_read_frames -of csv=p=0 $result.FullName
        if ($LASTEXITCODE -ne 0 -or $frames -ne '1800') { throw 'Expected 1800 decoded frames.' }
        $hashes = foreach ($file in $source,$result.FullName) {
            & $ffmpeg -v error -nostdin -xerror -i $file -map 0:a:0 -c:a copy -f hash -
            if ($LASTEXITCODE -ne 0) { throw 'Failed to verify AAC packets.' }
        }
        if ($hashes.Count -ne 2 -or $hashes[0] -ne $hashes[1]) { throw 'Audio changed during resume.' }
        Write-Host 'Packaged UI verified: resumed 1800 frames, unchanged AAC packets, one output, recovery record and saved segments cleared.'
    }
    if ($process.Modules | Where-Object { $_.ModuleName -match '(?i)webengine|webview|qt6quick|qt6qml' }) {
        throw 'The native process loaded a browser or QML library.'
    }
    Write-Host "Packaged UI verified: all four MP4 options visible, MP4 HEVC/hvc1 + AAC output, no browser libraries."
} finally {
    $process.Refresh()
    if (-not $process.HasExited) {
        [void]$process.CloseMainWindow()
        if (-not $process.WaitForExit(4000)) { $process.Kill(); $process.WaitForExit() }
    }
}
