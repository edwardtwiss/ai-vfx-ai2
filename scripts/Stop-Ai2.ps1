# Stops AI2 only when the recorded process is verified as this exact server.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $Root 'data\ai2.pid'
$Server = Join-Path $Root 'ai2_server.py'
if (-not (Test-Path -LiteralPath $PidFile)) { 'AI2 has no PID record.'; return }

$p = (Get-Content -LiteralPath $PidFile -Raw).Trim()
if ($p -notmatch '^\d+$') { throw 'AI2 PID record is invalid; it was left unchanged.' }
$proc = Get-CimInstance Win32_Process -Filter "ProcessId=$p" -ErrorAction SilentlyContinue
if ($proc) {
    if ($proc.ExecutablePath -notmatch '\\python(?:w)?\.exe$' -or $proc.CommandLine -notlike "*$Server*") {
        Remove-Item -LiteralPath $PidFile -Force
        'Removed a stale AI2 PID record. The referenced process was not AI2 and was left running.'
        return
    }
} else {
    # Some managed shells cannot inspect another user's process details. Fall back
    # only when the recorded PID owns 127.0.0.1:8767 and that server identifies as AI2.
    $listener = netstat -ano -p tcp | Where-Object { $_ -match '^\s*TCP\s+127\.0\.0\.1:8767\s+0\.0\.0\.0:0\s+LISTENING\s+(\d+)\s*$' }
    $owner = if ($listener -and $listener -match '(\d+)\s*$') { $Matches[1] } else { '' }
    $request = [System.Net.HttpWebRequest]::Create('http://127.0.0.1:8767/api/status')
    $request.Timeout = 1000
    try { $response = $request.GetResponse() }
    catch [System.Net.WebException] { $response = $_.Exception.Response }
    $banner = if ($response) { $response.Headers['Server']; $response.Close() } else { '' }
    if ($owner -ne $p -or $banner -notmatch '^GEM12-AI2/0\.\d+$') {
        'The recorded process could not be verified as the AI2 listener; nothing was stopped and the PID record was left in place.'
        return
    }
}
Stop-Process -Id ([int]$p) -ErrorAction Stop
for ($i = 0; $i -lt 20 -and (Get-Process -Id ([int]$p) -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 250 }
if (Get-Process -Id ([int]$p) -ErrorAction SilentlyContinue) { throw "AI2 process $p did not stop." }
Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
"AI2 stopped (PID $p)."
