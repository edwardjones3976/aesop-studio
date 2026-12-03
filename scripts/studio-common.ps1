# Shared by start.ps1, open.ps1 and stop.ps1. The server writes server.port and server.pid (its own pid) once it has
# bound; these helpers trust those files plus an HTTP probe, not netstat, because Windows sometimes reports a
# listener's owner as PID 0 and the Store python alias is a launcher stub whose pid is not the server's.

function Test-StudioPort([int]$Port) {
  # Studio answers every request with "Server: AesopStudio" (a 401 for an unsigned /api call is fine).
  try {
    $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/ping")
    $req.Timeout = 2000
    try { $resp = $req.GetResponse() } catch [System.Net.WebException] { $resp = $_.Exception.Response }
    if (-not $resp) { return $false }
    $ok = [string]$resp.Headers["Server"] -match '^AesopStudio'
    $resp.Close()
    return $ok
  } catch { return $false }
}

function Read-IntFile([string]$Path) {
  if (-not (Test-Path $Path)) { return 0 }
  $raw = Get-Content $Path -Raw -ErrorAction SilentlyContinue
  if ([string]::IsNullOrWhiteSpace($raw)) { return 0 }
  $n = 0
  if ([int]::TryParse($raw.Trim(), [ref]$n)) { return $n }
  return 0
}

function Get-StudioState([string]$Data) {
  # Returns @{ Running; Port; Pid } for the Studio that owns this data directory.
  $portFile = Join-Path $Data "server.port"
  $pidFile = Join-Path $Data "server.pid"
  $port = Read-IntFile $portFile
  $procId = Read-IntFile $pidFile
  $pidAlive = ($procId -gt 0) -and [bool](Get-Process -Id $procId -ErrorAction SilentlyContinue)
  $running = $port -gt 0 -and $pidAlive -and (Test-StudioPort $port)
  return @{ Running = $running; Port = $port; Pid = $procId }
}
