<#
  SeatSaver: fixed public https address with Tailscale Funnel (free plan). Run via scripts\public_url.bat.

  1. Installs Tailscale if needed (winget).
  2. Signs this PC in to your Tailscale account (a browser opens the first time; create a free account there).
  3. Turns on Funnel for port 8000 in the background. The first time, Tailscale prints a link to approve
     HTTPS/Funnel for your account: open it, approve, then run this again.
  Afterwards start_all finds the address by itself. The address stays the same every time.
#>
param([string]$Mode = "", [int]$Port = 8000)
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Root "backend\.env"
function Set-PublicUrl([string]$url) {
  # backend\.env keeps PUBLIC_URL=<address> (start_all reads it); empty = no public address.
  $lines = @()
  if (Test-Path $EnvFile) { $lines = @(Get-Content $EnvFile -Encoding UTF8 | Where-Object { $_ -notmatch "^PUBLIC_URL=" }) }
  if ($url) { $lines += "PUBLIC_URL=$url" }
  [System.IO.File]::WriteAllLines($EnvFile, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
}
$Ts = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if (-not $Ts -and (Test-Path "$env:ProgramFiles\Tailscale\tailscale.exe")) { $Ts = "$env:ProgramFiles\Tailscale\tailscale.exe" }

if ($Mode -eq "off") {
  if ($Ts) { & $Ts funnel --https=443 off }
  Set-PublicUrl ""
  Write-Host "Public address turned off. start_all goes back to the Wi-Fi address." -ForegroundColor Green
  exit 0
}
if (-not $Ts) {
  Write-Host "Installing Tailscale with winget..."
  winget install --id Tailscale.Tailscale -e --accept-source-agreements --accept-package-agreements
  $Ts = "$env:ProgramFiles\Tailscale\tailscale.exe"
  if (-not (Test-Path $Ts)) { Write-Host "Tailscale didn't install. Get it from https://tailscale.com/download and run this again." -ForegroundColor Red; exit 1 }
}
& $Ts status *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Signing this PC in to Tailscale (a browser window opens; use or create your free account)..."
  & $Ts up
}
if (-not (Test-Path $EnvFile)) {
  Write-Host "backend\.env doesn't exist yet. Run scripts\start_all.bat once first, then this again." -ForegroundColor Red
  exit 1
}
Write-Host "Turning on the public address for port $Port..."
& $Ts funnel --bg $Port
$fs = (& $Ts funnel status 2>&1) -join "`n"
Write-Host $fs
# The address is https://<this PC's Tailscale name> (status wording differs between Tailscale versions).
$dns = $null
try { $dns = ((& $Ts status --json | Out-String | ConvertFrom-Json).Self.DNSName).TrimEnd(".") } catch { }
$on = ($fs -match "Funnel on" -or $fs -match "Available on the internet") -and $fs -match "127\.0\.0\.1:$Port|localhost:$Port|:$Port"
if ($on -and -not $dns -and $fs -match "(https://[A-Za-z0-9.-]+\.ts\.net)") { $dns = $Matches[1] -replace "^https://", "" }
if ($on -and $dns) {
  $url = "https://$dns"
  Set-PublicUrl $url
  Write-Host ""
  Write-Host "Saved in backend\.env as PUBLIC_URL (start_all uses it)."
  Write-Host "Public address: $url" -ForegroundColor Green
  Write-Host "Next: change STAFF_PASSWORD in backend\.env, start SeatSaver (start_all.bat), then in the staff view"
  Write-Host "      Phone address > Make new QR cards, and print them. The address never changes after this."
} else {
  Write-Host ""
  Write-Host "Funnel isn't on yet. If Tailscale printed a link above, open it, approve HTTPS/Funnel, then run" -ForegroundColor Yellow
  Write-Host "scripts\public_url.bat again." -ForegroundColor Yellow
}
