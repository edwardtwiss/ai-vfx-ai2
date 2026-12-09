# Starts AI2 with the already-installed MCP SDK from the local gateway venv.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Server = Join-Path $Root 'ai2_server.py'
$Python = Join-Path (Split-Path -Parent $Root) 'gateway\.venv\Scripts\python.exe'
$Port = 8767

function Test-Ai2Service {
    $request = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/status")
    $request.Timeout = 1000
    try { $response = $request.GetResponse() }
    catch [System.Net.WebException] { $response = $_.Exception.Response }
    catch { return $false }
    if (-not $response) { return $false }
    try { return $response.Headers['Server'] -eq 'GEM12-AI2/0.2' }
    finally { $response.Close() }
}

function Test-PortOpen {
    try { return [bool](Test-NetConnection -ComputerName 127.0.0.1 -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue) }
    catch { return $false }
}

if (Test-Ai2Service) { 'AI2 0.2 is already listening on 127.0.0.1:8767.'; return }
if (Test-PortOpen) { throw "Port $Port is occupied by a different or older service; stop the verified AI2 process before restarting." }
if (-not (Test-Path -LiteralPath $Python)) { throw "Gateway Python environment not found: $Python. Install the gateway requirements first." }

$proc = Start-Process -FilePath $Python -ArgumentList @("`"$Server`"") -WorkingDirectory $Root -WindowStyle Hidden -PassThru
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 250
    if (Test-Ai2Service) { "AI2 started with gateway Python (PID $($proc.Id)); listening on http://127.0.0.1:$Port"; return }
    if ($proc.HasExited) { throw "AI2 exited during startup (code $($proc.ExitCode)). Check the gateway Python environment and local logs." }
}
throw "AI2 process started (PID $($proc.Id)) but port $Port did not open within 5 seconds."
