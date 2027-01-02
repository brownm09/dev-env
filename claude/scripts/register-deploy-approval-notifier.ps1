<#
.SYNOPSIS
    Turn the production-deploy approval notifier on or off.
    Purpose: registers or removes the ClaudeDeployApprovalNotifier scheduled task and the deploy-approve and signoff-approve URL schemes.

.DESCRIPTION
    dev-env #1380, ADR-163; signoff-approve: dev-env #1863, ADR-170 Amendment 8. Registers:

      ClaudeDeployApprovalNotifier  deploy-approval-notifier.py --tick, at sign-in and every
                                    2 minutes. Shows a Windows toast for each GitHub Actions run
                                    waiting on a production environment you can approve.
      deploy-approve: URL scheme    HKCU\Software\Classes\deploy-approve, whose handler is
                                    deploy-approval-notifier.py --approve "%1". The toast's
                                    Approve button opens it.
      signoff-approve: URL scheme   HKCU\Software\Classes\signoff-approve, whose handler is
                                    signoff-notify.py --approve "%1". A design sign-off
                                    notification's Approve merge button opens it.

    Non-elevated and windowless (ADR-041): Limited run level, Interactive logon, pyw.exe with no
    console, marked Hidden, at normal priority (4). Registering again is safe and picks up a new
    -ScriptPath or a changed setting.

    Run this from a normal terminal or a scheduled task, not from a Claude desktop session: that
    app's HKCU writes stay private to it, so the URL schemes would never reach Windows.

.PARAMETER ScriptPath
    The notifier to run. Defaults to the junctioned ~/.claude/scripts path, which tracks dev-env
    main; override only to test an unmerged worktree.

.PARAMETER SignoffScriptPath
    The sign-off notifier the signoff-approve: scheme runs. Defaults to the junctioned
    ~/.claude/scripts path; override only to test an unmerged worktree.

.PARAMETER Unregister
    Undo: back up the task definition and each URL-scheme key to Documents\LOGS\ (write-if-absent,
    ADR-079), remove them, and re-import any key of the same name another tool had registered
    before this one replaced it. A key whose handler isn't this script's notifier is left alone.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File register-deploy-approval-notifier.ps1
    powershell -ExecutionPolicy Bypass -File register-deploy-approval-notifier.ps1 -Unregister
#>
[CmdletBinding()]
param(
    [string]$ScriptPath = (Join-Path $env:USERPROFILE '.claude\scripts\deploy-approval-notifier.py'),
    [string]$SignoffScriptPath = (Join-Path $env:USERPROFILE '.claude\scripts\signoff-notify.py'),
    [switch]$Unregister
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$TaskName = 'ClaudeDeployApprovalNotifier'
$LogsDir = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'LOGS'
$TaskBackup = Join-Path $LogsDir "${TaskName}Backup.xml"

# One entry per URL scheme. Owner is the handler script's name, which marks a key as this script's.
$Schemes = @(
    @{ Name = 'deploy-approve'; Owner = 'deploy-approval-notifier'; Script = $ScriptPath
       Label = 'URL:Deploy approval (deploy-approval-notifier)'; BackupStem = 'DeployApprove' },
    @{ Name = 'signoff-approve'; Owner = 'signoff-notify'; Script = $SignoffScriptPath
       Label = 'URL:Design sign-off approval (signoff-notify)'; BackupStem = 'SignoffApprove' }
)
foreach ($s in $Schemes) {
    $s.RegPath = "HKCU\Software\Classes\$($s.Name)"
    $s.PsRegPath = "HKCU:\Software\Classes\$($s.Name)"
    $s.PriorBackup = Join-Path $LogsDir "$($s.BackupStem)ProtocolPrior.reg"
    $s.KeyBackup = Join-Path $LogsDir "$($s.BackupStem)ProtocolBackup.reg"
}

function Test-NonEmpty([string]$Path) { (Test-Path $Path) -and (Get-Item $Path).Length -gt 0 }

function Get-Handler($S) {
    # The handler command, or $null. Get-ItemProperty's '(default)' throws under StrictMode when the
    # key exists but has no default value, so read it through the key object instead.
    $key = Get-Item -Path "$($S.PsRegPath)\shell\open\command" -ErrorAction SilentlyContinue
    if ($null -eq $key) { return $null }
    return $key.GetValue('')
}

function Test-OurKey($S) { $h = Get-Handler $S; [bool]($h -and $h -like "*$($S.Owner)*") }

function Export-Key($S, [string]$File, [switch]$Overwrite) {
    # Back up before mutating (ADR-079). Write-if-absent so the first capture survives, unless the
    # caller is capturing a newer key that the existing file doesn't hold.
    if ((Test-NonEmpty $File) -and -not $Overwrite) { return }
    if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
    & reg.exe export $S.RegPath $File /y | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not (Test-NonEmpty $File)) {
        throw "Failed to back up $($S.RegPath) to $File -- refusing to change it without a restorable backup (ADR-079)."
    }
}

function Remove-Scheme($S) {
    if (-not (Test-Path $S.PsRegPath)) {
        Write-Host "No $($S.RegPath) key to remove."
        return
    }
    if (-not (Test-OurKey $S)) {
        # Another tool owns this key now; it isn't ours to delete or replace.
        Write-Host "Left $($S.RegPath) alone: its handler isn't $($S.Owner) ('$(Get-Handler $S)')."
        return
    }
    Export-Key $S $S.KeyBackup
    Remove-Item -Path $S.PsRegPath -Recurse -Force
    if (Test-Path $S.PsRegPath) { throw "Removed $($S.RegPath) but it is still present at read-back." }
    Write-Host "Removed $($S.RegPath) (backed up to $($S.KeyBackup))."
    if (Test-NonEmpty $S.PriorBackup) {
        # reg import reports success on stderr, which 'Stop' would turn into a terminating error.
        $ErrorActionPreference = 'Continue'
        & reg.exe import $S.PriorBackup *> $null
        $code = $LASTEXITCODE
        $ErrorActionPreference = 'Stop'
        if ($code -ne 0 -or -not (Test-Path $S.PsRegPath)) {
            throw "Failed to restore the pre-existing $($S.RegPath) from $($S.PriorBackup) (reg import exit $code)."
        }
        Write-Host "Restored the $($S.Name) key that existed before registration, from $($S.PriorBackup)."
    }
}

function Register-Scheme($S, [string]$Pyw) {
    # A key some other tool registered under this name is captured so -Unregister can put it back.
    # It overwrites an older capture: the key present now is the one to restore.
    if ((Test-Path $S.PsRegPath) -and -not (Test-OurKey $S)) { Export-Key $S $S.PriorBackup -Overwrite }
    $command = '"{0}" -3 "{1}" --approve "%1"' -f $Pyw, $S.Script
    New-Item -Path "$($S.PsRegPath)\shell\open\command" -Force | Out-Null
    Set-ItemProperty -Path $S.PsRegPath -Name '(default)' -Value $S.Label
    Set-ItemProperty -Path $S.PsRegPath -Name 'URL Protocol' -Value ''
    Set-ItemProperty -Path "$($S.PsRegPath)\shell\open\command" -Name '(default)' -Value $command
    $readBack = Get-Handler $S
    if ($readBack -ne $command) { throw "Wrote the $($S.Name) handler but read back '$readBack'." }
    Write-Host "Handler ($($S.Name)):  $readBack"
}

if ($Unregister) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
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
        Write-Host "Removed scheduled task '$TaskName' (definition backed up to $TaskBackup)."
    } else {
        Write-Host "No scheduled task '$TaskName' to remove."
    }
    foreach ($s in $Schemes) { Remove-Scheme $s }
    return
}

$launcher = Get-Command pyw.exe -ErrorAction SilentlyContinue
if (-not $launcher) { throw "pyw.exe (the Python launcher) is not on PATH; install Python with the py launcher first." }
$pyw = $launcher.Source
foreach ($s in $Schemes) {
    if (-not (Test-Path $s.Script)) { throw "Handler not found at $($s.Script). Pull dev-env main first." }
}
if (-not (Get-Command gh.exe -ErrorAction SilentlyContinue)) { throw "gh.exe is not on PATH; the notifier polls GitHub through it." }

foreach ($s in $Schemes) { Register-Scheme $s $pyw }

# Scheduled task. Priority 4, not the default 7: Task Scheduler gives 7 low I/O and low memory
# priority, and under memory pressure that made a tick's gh and PowerShell starts take up to 52 s
# against 20 s and 30 s timeouts (dev-env #1387). 4 is what a process started from a
# terminal gets.
$user = "{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -Priority 4 `
    -Hidden

$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$daily = New-ScheduledTaskTrigger -Daily -At '00:00'
$daily.Repetition = (New-ScheduledTaskTrigger -Once -At '00:00' -RepetitionInterval (New-TimeSpan -Minutes 2) `
    -RepetitionDuration (New-TimeSpan -Hours 24)).Repetition

$taskArgs = '-3 "{0}" --tick' -f $ScriptPath
Register-ScheduledTask -TaskName $TaskName `
    -Action (New-ScheduledTaskAction -Execute $pyw -Argument $taskArgs) `
    -Trigger @($atLogon, $daily) -Principal $principal -Settings $settings -Force `
    -Description "Toasts GitHub Actions runs waiting on a production approval. dev-env #1380 / ADR-163." | Out-Null
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) { throw "Register-ScheduledTask completed but '$TaskName' is missing at read-back." }
if ($task.Actions[0].Execute -ne $pyw -or $task.Actions[0].Arguments -ne $taskArgs) {
    throw "Registered '$TaskName' but read back '$($task.Actions[0].Execute) $($task.Actions[0].Arguments)'."
}
if ($task.Settings.Priority -ne 4) { throw "Registered '$TaskName' but read back priority $($task.Settings.Priority), not 4." }
Start-ScheduledTask -TaskName $TaskName

Write-Host "Registered '$TaskName' (at sign-in and every 2 minutes; non-elevated, hidden) and the deploy-approve: and signoff-approve: URL schemes."
Write-Host "Status:   py -3 `"$ScriptPath`" --status"
Write-Host "Try it:   py -3 `"$ScriptPath`" --test-toast"
Write-Host "Sign-off: py -3 `"$SignoffScriptPath`" --test-toast --url <readout URL>"
Write-Host "Undo:     powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Unregister"
