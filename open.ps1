param([int]$Port = 8765, [string]$Data = $(if ($env:AESOP_DATA) { $env:AESOP_DATA } else { Join-Path $env:LOCALAPPDATA "AesopStudio" }))
# One-click open + sign-in. If Studio is running, ask it (via a file only this Windows user can write) for a fresh
# one-time sign-in link and open it; otherwise start Studio, which opens its own link.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "scripts\studio-common.ps1")
$link = Join-Path $Data "launch-link.txt"
# Running = the port Studio recorded answers as Studio (netstat and the pid file alone are not trustworthy).
$state = Get-StudioState $Data
if (-not $state.Running) { & (Join-Path $PSScriptRoot "start.ps1") -Port $Port -Data $Data; exit $LASTEXITCODE }
$before = if (Test-Path $link) { Get-Content $link -Raw } else { "" }
$relogin = Join-Path $Data "relogin.request"
New-Item -ItemType File -Force $relogin | Out-Null
for ($i = 0; $i -lt 40; $i++) {
  Start-Sleep -Milliseconds 250
  $now = if (Test-Path $link) { Get-Content $link -Raw } else { "" }
  if ($now -and $now -ne $before) { Start-Process $now.Trim(); exit 0 }
}
Remove-Item $relogin -ErrorAction SilentlyContinue
Write-Error "Studio is running but did not issue a new sign-in link; try stop.ps1 then start.ps1."
