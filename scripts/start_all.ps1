<#
  SeatSaver - start everything on this Windows PC with one command.

    powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1           # backend + website
    powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Fake     # + fake camera (no board needed)
    powershell -ExecutionPolicy Bypass -File scripts\start_all.ps1 -Https    # + temporary public HTTPS address

  Fixed public address for phones on any network: run scripts\public_url.bat once (Tailscale Funnel); after
  that start_all finds it by itself and the table QR cards should point to it.

  -Https opens a free Cloudflare "quick tunnel" (no account) so phones get an https:// address. Phones only
  allow background reminders (Web Push) on HTTPS pages. The address is random and changes every start; it is
  reachable from the internet, so use it for tests and demos only.

  First run creates backend\.venv, installs packages and backend\.env. It prints the address to open
  on phones (same Wi-Fi). The table QR cards (test-room\qr, one per table: T1) are static: they are made once, the first
  time, and never remade here. If this PC's address no longer matches them, you get a warning; remake them from
  the staff view (Phone address card) or with scripts\make_qr.py.
#>
param([switch]$Fake, [switch]$Https, [int]$Port = 8000)
# "Continue", not "Stop": Windows PowerShell 5.1 turns any stderr text from python/pip into a fatal error
# under "Stop" (that broke the OpenCV check). Important steps check $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Venv = Join-Path $Backend ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Host "Python not found. Installing Python 3.12 with winget..."
  winget install --id Python.Python.3.12 -e --accept-source-agreements --accept-package-agreements
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
}
if (-not (Test-Path $Py)) {
  Write-Host "Creating virtual environment..."
  python -m venv $Venv
  if (-not (Test-Path $Py)) { Write-Host "Couldn't create backend\.venv (is Python installed?)." -ForegroundColor Red; exit 1 }
}
& $Py -m pip install -q --upgrade pip
& $Py -m pip install -q -r (Join-Path $Backend "requirements.txt") pyserial
if ($LASTEXITCODE -ne 0) { Write-Host "Installing the Python packages failed (see above)." -ForegroundColor Red; exit 1 }
# Live camera video in the staff view (optional: everything else works without it).
& $Py -c "import cv2" *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Installing OpenCV for the live camera video (one time, ~40 MB)..."
  & $Py -m pip install -q opencv-python-headless
  if ($LASTEXITCODE -ne 0) { Write-Host "OpenCV didn't install; the staff view will work without live video." -ForegroundColor Yellow }
}
# Record button in the staff view: saves .mp4 (H.264) with the ffmpeg in this package (optional; without it, .avi).
& $Py -c "import imageio_ffmpeg" *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Installing the video encoder for the Record button (one time, ~30 MB)..."
  & $Py -m pip install -q imageio-ffmpeg
  if ($LASTEXITCODE -ne 0) { Write-Host "imageio-ffmpeg didn't install; recordings will be saved as .avi." -ForegroundColor Yellow }
}
# Room-scan model (finds tables in the camera picture; 11 MB, one time). Optional: Room setup downloads it too.
if (-not (Test-Path (Join-Path $Backend "data\models\yolo11n.onnx"))) {
  Push-Location $Backend
  & $Py -c "from app import roomscan; roomscan.ensure_model()"
  Pop-Location
}

$EnvFile = Join-Path $Backend ".env"
if (-not (Test-Path $EnvFile)) {
  $key = -join ((48..57) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
  (Get-Content (Join-Path $Backend ".env.example")) -replace "^DEVICE_API_KEY=.*", "DEVICE_API_KEY=$key" | Set-Content $EnvFile
  Write-Host "Created backend\.env with a new device key (the firmware build picks it up automatically)."
}

# This PC's address on the local network (what phones and the camera use).
$cfg = Get-NetIPConfiguration -ErrorAction SilentlyContinue | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } |
       Sort-Object { $_.IPv4DefaultGateway.RouteMetric + $_.NetIPv4Interface.InterfaceMetric } | Select-Object -First 1
$ip = if ($cfg) { @($cfg.IPv4Address)[0].IPAddress } else { $null }
if (-not $ip) { $ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
       Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
       Sort-Object -Property InterfaceMetric | Select-Object -First 1).IPAddress }
if (-not $ip) {
  $ip = "127.0.0.1"
  Write-Host "This laptop has no Wi-Fi address: phones and QR cards won't work. Connect to the Wi-Fi, then run start_all again." -ForegroundColor Red
}
$Base = "http://${ip}:$Port"
$Tunnel = $null
# Fixed public address (Tailscale Funnel), set up once with scripts\public_url.bat, which saves it in
# backend\.env as PUBLIC_URL. Phones on ANY network use it; the board stays on this PC's Wi-Fi.
$Funnel = $null
$pu = Select-String -Path (Join-Path $Backend ".env") -Pattern "^PUBLIC_URL=(https://\S+)" -ErrorAction SilentlyContinue
if ($pu) { $Funnel = $pu.Matches[0].Groups[1].Value.TrimEnd("/") }
if ($Funnel) { $Base = $Funnel; $Https = $false }
if ($Https) {
  if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Host "Installing cloudflared with winget..."
    winget install --id Cloudflare.cloudflared -e --accept-source-agreements --accept-package-agreements
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
  }
  $TunnelLog = Join-Path $env:TEMP "seatsaver-tunnel.log"
  Remove-Item $TunnelLog -ErrorAction SilentlyContinue
  $Tunnel = Start-Process cloudflared -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$Port") -RedirectStandardError $TunnelLog -WindowStyle Hidden -PassThru
  $url = $null
  for ($i = 0; $i -lt 40 -and -not $url; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $TunnelLog) {
      $hit = Select-String -Path $TunnelLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com"
      if ($hit) { $url = $hit.Matches[0].Value }
    }
  }
  if ($url) { $Base = $url } else { Write-Host "Couldn't open the HTTPS tunnel; using $Base (see $TunnelLog)." -ForegroundColor Yellow }
}
# Table QR cards: static. Made only if there are none yet; otherwise just check they still point here.
# With the public address they point to it (works on any network); otherwise to this PC on the Wi-Fi.
$LanBase = "http://${ip}:$Port"
$QrTarget = if ($Funnel) { $Funnel } else { $LanBase }
$QrUrl = Join-Path $Root "test-room\qr\url.txt"
$QrWarn = $null
if ($QrTarget -like "*127.0.0.1*") {
  # no Wi-Fi address: don't make cards for this laptop's own loopback address
} elseif (-not (Test-Path $QrUrl)) {
  & $Py (Join-Path $Root "scripts\make_qr.py") --base $QrTarget
} else {
  $QrBase = (Get-Content $QrUrl -TotalCount 1).Trim().TrimEnd("/")
  if ($QrBase -ne $QrTarget) { $QrWarn = $QrBase }
}

Write-Host ""
Write-Host "Starting SeatSaver at $Base  (this window shows the server log; Ctrl+C stops it)" -ForegroundColor Green
if ($Funnel) {
  Write-Host "  Phones (any network): $Base      (Tailscale Funnel, same address every start)" -ForegroundColor Green
  Write-Host "  Board + this PC:      same Wi-Fi ($LanBase)"
  $sp = Select-String -Path $EnvFile -Pattern "^STAFF_PASSWORD=(.*)"
  $spv = if ($sp) { $sp.Matches[0].Groups[1].Value.Trim() } else { "admin" }
  if ($spv -in @("admin", "change-me", "")) {
    Write-Host "  !! The site is on the internet and the staff password is the default. Staff login from the public" -ForegroundColor Red
    Write-Host "     address is blocked until you change STAFF_PASSWORD in backend\.env (then restart)." -ForegroundColor Red
  }
} else {
  Write-Host "  Phones: $Base$(if (-not $Https) { '   (same Wi-Fi; add -Https for background reminders)' })"
}
Write-Host "  Waiters: $Base/#/waiter      (this address is also shown in the staff view)"
if ($QrWarn) {
  Write-Host ""
  Write-Host "  !! The table QR cards point to $QrWarn, but they should point to $QrTarget." -ForegroundColor Yellow
  Write-Host "     Phones scanning them won't connect. Fix: staff view > Phone address > Make new QR cards (then print)," -ForegroundColor Yellow
  Write-Host "     or go back to the network/address the cards were made for." -ForegroundColor Yellow
} else {
  Write-Host "  Table QR cards (one per table): test-room\qr\table-cards.pdf  -> $QrTarget"
}
$mu = Select-String -Path $EnvFile -Pattern "^STAFF_USER=(.*)"
$staffUser = if ($mu) { $mu.Matches[0].Groups[1].Value } else { "admin" }
Write-Host "  Staff view:               http://127.0.0.1:$Port/#/staff   (login: $staffUser; password in backend\.env, default admin)"
Write-Host "                            Live camera video shows on this PC and the cafe Wi-Fi only."
Write-Host "  Camera board:             finds this computer by itself (firmware 0.3.0+), same Wi-Fi needed"
Write-Host "  If the board or phones can't connect, allow Python through Windows Firewall."
# Windows blocks incoming connections on "Public" networks (phone hotspots often are), so the board can't reach us.
$prof = Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object { $_.IPv4Connectivity -ne "Disconnected" }
foreach ($pr in @($prof)) {
  if ($pr.NetworkCategory -eq "Public") {
    Write-Host ""
    Write-Host "  !! Network '$($pr.Name)' is set to Public: the camera board and phones may be blocked." -ForegroundColor Yellow
    Write-Host "     Fix: Settings > Network & internet > Wi-Fi > (this network) > Network profile type: Private," -ForegroundColor Yellow
    Write-Host "     or tick 'Public networks' when Windows asks to allow Python." -ForegroundColor Yellow
  }
}
Write-Host ""
if ($Fake) {
  # No board: a made-up 4-table demo room with its own database, so the real room's data stays untouched.
  $env:SEATSAVER_ZONES = Join-Path $Root "test-room\zones-demo.json"
  $env:SEATSAVER_DB = Join-Path $Backend "data\seatsaver-demo.db"
  if (-not (Select-String -Path $EnvFile -Pattern "^CAMERA_SOURCE=.+" -Quiet)) {
    $env:CAMERA_SOURCE = "test"   # the staff view shows a moving test pattern
  }
}
if ($Fake) {
  Start-Process -FilePath $Py -ArgumentList @((Join-Path $Root "scripts\fake_device.py"), "--url", "http://127.0.0.1:$Port") -WorkingDirectory $Root
}
Start-Process "http://127.0.0.1:$Port/"
Set-Location $Backend
try {
  $env:PORT = "$Port"
  $env:PUBLIC_BASE = $Base     # the address phones use (the https tunnel with -Https), shown in the staff view
  $env:LAN_BASE = $LanBase     # this PC on the Wi-Fi (the board and the live video use this)
  $env:QR_TARGET = $QrTarget   # what the static table QR cards should point to
  & $Py -m uvicorn app.main:app --host 0.0.0.0 --port $Port
} finally {
  if ($Tunnel -and -not $Tunnel.HasExited) { Stop-Process -Id $Tunnel.Id -ErrorAction SilentlyContinue }
}
