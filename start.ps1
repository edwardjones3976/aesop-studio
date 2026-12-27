param(
  [int]$Port = 8765,
  [string]$Data = $(if ($env:AESOP_DATA) { $env:AESOP_DATA } else { Join-Path $env:LOCALAPPDATA "AesopStudio" }),
  [switch]$NoBrowser
)
# $Port is the first port tried; if it is busy the server moves to the next free one and records it in server.port.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
. (Join-Path $root "scripts\studio-common.ps1")
New-Item -ItemType Directory -Force $Data | Out-Null
$state = Get-StudioState $Data
if ($state.Running) {
  Write-Host "Aesop Studio is already running on port $($state.Port). Use open.ps1 (or the desktop shortcut) to sign in."
  exit 0
}
$link = Join-Path $Data "launch-link.txt"
Remove-Item $link, (Join-Path $Data "server.port"), (Join-Path $Data "server.pid"), (Join-Path $Data "relogin.request") -ErrorAction SilentlyContinue
$log = Join-Path $Data "server.log"
# Keep the last five runs' logs: a crash is explained only there. Same scheme as keep_old_logs in tools\login_app.py.
foreach ($old in $log, "$log.err") {
  if ((Test-Path $old) -and (Get-Item $old).Length -gt 0) {
    for ($i = 4; $i -ge 1; $i--) {
      if (Test-Path "$old.$i") { Move-Item "$old.$i" "$old.$($i + 1)" -Force -ErrorAction SilentlyContinue }
    }
    Move-Item $old "$old.1" -Force -ErrorAction SilentlyContinue
  }
}
$p = Start-Process -FilePath "python" -ArgumentList @("-u", "-m", "aesop_studio", "--port", $Port, "--data", "`"$Data`"") `
  -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError "$log.err" -PassThru
for ($i = 0; $i -lt 450 -and -not (Test-Path $link); $i++) {
  if ($p.HasExited) { break }
  Start-Sleep -Milliseconds 200
}
if (-not (Test-Path $link)) {
  $why = (Get-Content "$log.err" -ErrorAction SilentlyContinue | Where-Object { $_.Trim() } | Select-Object -Last 3) -join " | "
  Write-Error "Server did not start: $why (see $log.err)"
}
$state = Get-StudioState $Data  # server.pid is written by the server itself: the real process, not a launcher stub
Write-Host "Aesop Studio running on http://127.0.0.1:$($state.Port) (PID $($state.Pid))"
if (-not $NoBrowser) { Start-Process ((Get-Content $link -Raw).Trim()) }
