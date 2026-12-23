<#
  Registers the Windows scheduled task "SAP Portal API": the portal API (and its scheduler) starts when Windows
  starts and keeps running when nobody is logged in. Run once, in PowerShell **as Administrator**:

      cd "D:\ARYAN GUPTA OLD LAPTOP BACKUP\PROJECTS\Picfair\PICFARE FINAL\portal\backend"
      powershell -ExecutionPolicy Bypass -File .\install_api_task.ps1

  It asks for YOUR Windows password. The task must run as your account with the password stored, because the
  passwords entered in the portal (and the SMTP password) are in your Windows Credential Manager, which a task
  without a stored password (or the SYSTEM account) cannot read.

  Remove it again:   powershell -ExecutionPolicy Bypass -File .\install_api_task.ps1 -Remove
#>
param([switch]$Remove, [string]$TaskName = "SAP Portal API")

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$bat = Join-Path $here "run_api_service.bat"

if ($Remove) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed the task '$TaskName'."
    exit 0
}
if (-not (Test-Path $bat)) { throw "Not found: $bat" }

$user = "$env:USERDOMAIN\$env:USERNAME"
$cred = Get-Credential -UserName $user -Message "Your Windows password, so the portal API can run while you are signed out"

$action   = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`"" -WorkingDirectory $here
$triggers = @(
    (New-ScheduledTaskTrigger -AtStartup),
    (New-ScheduledTaskTrigger -AtLogOn -User $user)          # also starts it if it is not running when you sign in
)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -WakeToRun `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $settings `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null

Write-Host "Registered '$TaskName' (runs as $user, at start-up and at sign-in, also when you are signed out)."
Write-Host "Starting it now..."
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 8
try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$(if ($env:PORTAL_API_PORT) { $env:PORTAL_API_PORT } else { 8010 })/api/v1/health" -TimeoutSec 10
    Write-Host "Portal API is up: $($r.StatusCode)"
} catch {
    Write-Host "The API did not answer yet. Check $here\logs\api_service.log"
}
