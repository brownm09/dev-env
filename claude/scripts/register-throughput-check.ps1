<#
.SYNOPSIS
    Turn the throughput sampler on or off.

.DESCRIPTION
    Purpose: register the ClaudeThroughputCheck scheduled task, which runs throughput-check.py sample
    every 10 minutes and at sign-in (dev-env#1867, ADR-187).

    Each run appends one read-only reading (host CPU and memory, emulators and adb, Docker, merge
    queues and runs) to Documents\LOGS\throughput-check.jsonl, outside AppData, so a workstream
    manager can tell a sustained stall from a busy moment. The task is non-elevated and
    windowless (ADR-041): Limited run level, Interactive logon, pyw.exe, marked Hidden, and each
    run is stopped after 4 minutes (the script stops starting calls 180 seconds in, so its
    last call ends inside the limit however many repos there are). Registering again is safe: it replaces the definition.

.PARAMETER ScriptPath
    The sampler to run. Defaults to the junctioned ~/.claude/scripts path, which tracks dev-env
    main; override only to test an unmerged worktree.

.PARAMETER Unregister
    Undo: back up the task definition to Documents\LOGS\ClaudeThroughputCheckBackup.xml
    (write-if-absent, ADR-079), then remove the task. The log stays. This alone isn't lasting:
    the task is in claude/machine-installs.json, so dev-env-doctor reports it missing and its
    install step registers it again. To keep it off on a machine, also add
    "skip_installs": ["throughput-check"] to ~/.claude/machine.json.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File register-throughput-check.ps1
    powershell -ExecutionPolicy Bypass -File register-throughput-check.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [string]$ScriptPath = (Join-Path $env:USERPROFILE '.claude\scripts\throughput-check.py'),
    [switch]$Unregister
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$TaskName = 'ClaudeThroughputCheck'
$LogsDir = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'LOGS'
$BackupPath = Join-Path $LogsDir 'ClaudeThroughputCheckBackup.xml'

function Backup-Task {
    # Back up before mutating (ADR-079); write-if-absent so the first capture survives.
    if ((Test-Path $BackupPath) -and (Get-Item $BackupPath).Length -gt 0) { return }
    if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
    try {
        Export-ScheduledTask -TaskName $TaskName -ErrorAction Stop |
            Out-File -FilePath $BackupPath -Encoding unicode -ErrorAction Stop  # the export declares UTF-16
    } catch {
        throw "Failed to back up '$TaskName' to $BackupPath -- refusing to change it without a restorable backup (ADR-079). $_"
    }
}

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($Unregister) {
    if (-not $existing) {
        Write-Host "No scheduled task '$TaskName' to remove."
        return
    }
    Backup-Task
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        throw "Unregister-ScheduledTask completed but '$TaskName' is still present at read-back."
    }
    Write-Host "Removed scheduled task '$TaskName' (definition backed up to $BackupPath). The log stays."
    return
}

$launcher = Get-Command pyw.exe -ErrorAction SilentlyContinue
if (-not $launcher) { throw "pyw.exe (the Python launcher) is not on PATH; install Python with the py launcher first." }
if (-not (Test-Path $ScriptPath)) { throw "Logger not found at $ScriptPath. Pull dev-env main first." }
if ($existing) { Backup-Task }

$action = New-ScheduledTaskAction -Execute $launcher.Source -Argument ('-3 "{0}" sample' -f $ScriptPath)
# Minute 4 of every 10: off the 2- and 5-minute boundaries other tasks fire on, away from the
# memory-trend reading at minute 7 and win11-init-tools' idle memory trim at minute 1.
$every10 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(4) `
    -RepetitionInterval (New-TimeSpan -Minutes 10)  # no duration: repeats indefinitely
# The task runs only while the user is signed in; a reading at sign-in starts the boot's series.
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME)
$principal = New-ScheduledTaskPrincipal -UserId ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME) `
    -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 4) `
    -Hidden

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($every10, $atLogon) `
    -Principal $principal -Settings $settings -Force `
    -Description "Logs a throughput reading (host, emulators, Docker, merge queues) every 10 minutes. Observes only. dev-env #1867 / ADR-187." | Out-Null

if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
    throw "Register-ScheduledTask completed but '$TaskName' is missing at read-back."
}
Start-ScheduledTask -TaskName $TaskName
Write-Host "Registered and started scheduled task '$TaskName' (every 10 minutes and at sign-in; non-elevated, hidden)."
Write-Host "Log:    $(Join-Path $LogsDir 'throughput-check.jsonl')"
Write-Host "Report: py -3 `"$ScriptPath`" report"
Write-Host "Undo:   powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Unregister"
