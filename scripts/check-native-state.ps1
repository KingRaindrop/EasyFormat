# Read-only checks for test-native-package.ps1. Never clear or move existing
# desktop state, even if a previous test exited unexpectedly.
param(
    [Parameter(Mandatory)][string[]]$DataRoots,
    [string]$Source,
    [switch]$Pending,
    [switch]$BeforeLaunch
)
$ErrorActionPreference = 'Stop'
$entries = @(foreach ($root in $DataRoots) {
    if (!(Test-Path -LiteralPath $root)) { continue }
    $dir = Get-Item -LiteralPath $root -Force
    if (!$dir.PSIsContainer -or $dir.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unexpected application data folder. Leaving it untouched.'
    }
    if ($BeforeLaunch) {
        foreach ($name in 'queue-v1.json', 'queue-v1.results', 'recovery.ini.lock') {
            if (Test-Path -LiteralPath (Join-Path $root $name)) {
                throw 'Existing queue recovery data or lock detected. Use an isolated test account.'
            }
        }
        $logs = Join-Path $root 'diagnostics'
        if (Test-Path -LiteralPath $logs) {
            $dir = Get-Item -LiteralPath $logs -Force
            if (!$dir.PSIsContainer -or $dir.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw 'Unexpected diagnostics folder. Leaving it untouched.'
            }
            # A normal desktop launch consumes pending traces and may rotate
            # older reports. The test must not do that to the user's logs.
            if (Get-ChildItem -LiteralPath $logs -Force | Where-Object { $_.Name -match '^(native-.*\.pending|report-.*\.log)$' }) {
                throw 'Existing diagnostic records detected. Use an isolated test account.'
            }
        }
    }
    $file = Join-Path $root 'recovery.ini'
    if (!(Test-Path -LiteralPath $file)) { continue }
    $state = Get-Item -LiteralPath $file -Force
    if ($state.PSIsContainer -or $state.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Unexpected recovery file. Leaving it untouched.'
    }
    if (!$state.Length) { continue }
    if (!$Pending -or $state.Length -gt 65536) {
        throw 'Existing video recovery data detected. Leaving it untouched.'
    }
    [IO.File]::ReadAllText($file).Trim()
})
if (!$Pending) { return }
if (!$Source -or $entries.Count -ne 1 -or $entries[0] -cnotmatch '^\[recovery\]\r?\npendingVideosV1=([^\r\n]+)$') {
    throw 'Expected exactly one recovery file containing only the pending test batch.'
}
# QSettings stores a quoted JSON string in the INI value.
$records = ($Matches[1] | ConvertFrom-Json) | ConvertFrom-Json -NoEnumerate
if ($records -isnot [array] -or $records.Count -ne 1 -or $records[0].path -cne $Source -or $records[0].out_dir -or
    $records[0].source_folder -or $records[0].overwrite_source -or
    $records[0].request.mode -ne 'transcode' -or $records[0].request.target -ne 'mp4' -or
    $records[0].request.video_acceleration -ne 'cpu' -or $records[0].request.video_codec -ne 'hevc') {
    throw 'Refusing to restore anything except this test input with the original CPU HEVC settings.'
}
