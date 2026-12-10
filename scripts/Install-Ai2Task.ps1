$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path (Split-Path -Parent $Root) 'gateway\.venv\Scripts\python.exe'
$Server = Join-Path $Root 'ai2_server.py'
if (-not (Test-Path -LiteralPath $Python)) { throw "Gateway Python environment is missing: $Python" }
if (-not (Test-Path -LiteralPath $Server)) { throw "AI2 server script is missing: $Server" }

$TaskName = 'GEM12AI2'
$User = "$env:USERDOMAIN\$env:USERNAME"
$Action = New-ScheduledTaskAction -Execute $Python -Argument "`"$Server`"" -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings `
  -Description 'Starts the loopback-only GEM12 AI2 chat hub for the signed-in user.' -Force | Out-Null

$listening = Test-NetConnection -ComputerName 127.0.0.1 -Port 8767 -InformationLevel Quiet -WarningAction SilentlyContinue
if (-not $listening) {
  Start-ScheduledTask -TaskName $TaskName
  Write-Output "Registered and started $TaskName at logon for $User."
} else {
  Write-Output "Registered $TaskName at logon for $User (port 8767 already listening; kept running instance)."
}
