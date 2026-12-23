<#
.SYNOPSIS
    Turn the come-back-to-your-desk pinger on or off.
    Purpose: registers or removes the ClaudeDeskPing scheduled task (desk-ping.py --tick every minute).

.DESCRIPTION
    dev-env #1752. Registers ClaudeDeskPing: desk-ping.py --tick, at sign-in and every minute. Each
    tick pings the phone (ntfy) while you're away from the desk and shows a toast while you're at it,
    for every open desk wait, from 06:00 to 22:00.

    Non-elevated and windowless (ADR-041): Limited run level, Interactive logon, pyw.exe with no
    console, marked Hidden, at normal priority (4). Registering again is safe and picks up a new
    -ScriptPath or a changed setting. It writes no HKCU keys, so a Claude desktop session may run it.

.PARAMETER ScriptPath
    The pinger to run. Defaults to the junctioned ~/.claude/scripts path, which tracks dev-env main;
    override only to test an unmerged worktree.

.PARAMETER Unregister
    Undo: back up the task definition to Documents\LOGS\ (write-if-absent, ADR-079), then remove it.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File register-desk-ping.ps1
    powershell -ExecutionPolicy Bypass -File register-desk-ping.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [string]$ScriptPath = (Join-Path $env:USERPROFILE '.claude\scripts\desk-ping.py'),
    [switch]$Unregister
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$TaskName = 'ClaudeDeskPing'
$LogsDir = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'LOGS'
$TaskBackup = Join-Path $LogsDir "${TaskName}Backup.xml"

function Test-NonEmpty([string]$Path) { (Test-Path $Path) -and (Get-Item $Path).Length -gt 0 }

if ($Unregister) {
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
        Write-Host "No scheduled task '$TaskName' to remove."
        return
    }
    if (-not (Test-NonEmpty $TaskBackup)) {
        if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
        try {
            Export-ScheduledTask -TaskName $TaskName -ErrorAction Stop |
                Out-File -FilePath $TaskBackup -Encoding unicode -ErrorAction Stop  # the export declares UTF-16
        } catch {
            throw "Failed to back up '$TaskName' to $TaskBackup -- refusing to remove it without a restorable backup (ADR-079). $_"
        }
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        throw "Unregister-ScheduledTask completed but '$TaskName' is still present at read-back."
    }
    Write-Host "Removed scheduled task '$TaskName' (definition backed up to $TaskBackup; restore with Register-ScheduledTask -Xml)."
    return
}

$launcher = Get-Command pyw.exe -ErrorAction SilentlyContinue
if (-not $launcher) { throw "pyw.exe (the Python launcher) is not on PATH; install Python with the py launcher first." }
$pyw = $launcher.Source
if (-not (Test-Path $ScriptPath)) { throw "desk-ping.py not found at $ScriptPath. Pull dev-env main first." }

$user = "{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
    -Priority 4 `
    -Hidden

$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$daily = New-ScheduledTaskTrigger -Daily -At '00:00'
$daily.Repetition = (New-ScheduledTaskTrigger -Once -At '00:00' -RepetitionInterval (New-TimeSpan -Minutes 1) `
    -RepetitionDuration (New-TimeSpan -Hours 24)).Repetition

$taskArgs = '-3 "{0}" --tick' -f $ScriptPath
Register-ScheduledTask -TaskName $TaskName `
    -Action (New-ScheduledTaskAction -Execute $pyw -Argument $taskArgs) `
    -Trigger @($atLogon, $daily) -Principal $principal -Settings $settings -Force `
    -Description "Pings desktop and phone while a step needs you at the desk. dev-env #1752." | Out-Null
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) { throw "Register-ScheduledTask completed but '$TaskName' is missing at read-back." }
if ($task.Actions[0].Execute -ne $pyw -or $task.Actions[0].Arguments -ne $taskArgs) {
    throw "Registered '$TaskName' but read back '$($task.Actions[0].Execute) $($task.Actions[0].Arguments)'."
}
if ($task.Settings.Priority -ne 4) { throw "Registered '$TaskName' but read back priority $($task.Settings.Priority), not 4." }
Start-ScheduledTask -TaskName $TaskName

Write-Host "Registered '$TaskName' (at sign-in and every minute; non-elevated, hidden)."
Write-Host "Status:   py -3 `"$ScriptPath`" --status"
Write-Host "Try it:   py -3 `"$ScriptPath`" --test"
Write-Host "Undo:     powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Unregister"
