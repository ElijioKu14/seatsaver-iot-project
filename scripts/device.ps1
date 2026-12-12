<#
  SeatSaver - build and upload the AMB82-mini firmware on Windows.

  First time:   powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Setup
  Build only:   powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Build
  Upload:       powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Upload [-Port COM5] [-ManualButtons]
  Watch serial: powershell -ExecutionPolicy Bypass -File scripts\device.ps1 -Monitor [-Port COM5]

  Upload uses Realtek's "Auto Flash Mode" first, so no button presses should be needed.
  If it fails, run again with -ManualButtons and, when told, put the board in upload mode:
    hold UART_DOWNLOAD, press and release RESET, then release UART_DOWNLOAD.
#>
param(
  [switch]$Setup, [switch]$Build, [switch]$Upload, [switch]$Monitor,
  [string]$Port = "", [switch]$ManualButtons, [switch]$NoPrompt,
  [string]$Camera = ""   # camera sensor: f37 (default), gc2053, sc2336, gc4653, f53, ... (see camera.txt)
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Sketch = Join-Path $Root "device\seatsaver_cam"
$BoardUrl = "https://github.com/Ameba-AIoT/ameba-arduino-pro2/raw/main/Arduino_package/package_realtek_amebapro2_index.json"
$Mode = if ($ManualButtons) { "Disable" } else { "Enable" }
# The camera sensor is remembered in device\seatsaver_cam\camera.txt once find_camera has found it.
$CamFile = Join-Path $Sketch "camera.txt"
if (-not $Camera -and (Test-Path $CamFile)) { $Camera = (Get-Content $CamFile -TotalCount 1).Trim() }
if (-not $Camera) { $Camera = "f37" }
$Fqbn = "realtek:AmebaPro2:Ameba_AMB82-MINI:01_AutoUploadMode=$Mode,04_CameraOption=$Camera"
# Realtek's toolchain is ~270 MB from GitHub; the default 60 s download timeout is too short.
$env:ARDUINO_NETWORK_CONNECTION_TIMEOUT = "1800s"

function Need-ArduinoCli {
  if (Get-Command arduino-cli -ErrorAction SilentlyContinue) { return }
  # No admin rights needed: download the official release into the user's AppData and use it from there.
  $dir = Join-Path $env:LOCALAPPDATA "arduino-cli"
  $exe = Join-Path $dir "arduino-cli.exe"
  if (-not (Test-Path $exe)) {
    Write-Host "Downloading arduino-cli 1.3.1 from GitHub..."
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $zip = Join-Path $env:TEMP "arduino-cli.zip"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/arduino/arduino-cli/releases/download/v1.3.1/arduino-cli_1.3.1_Windows_64bit.zip" -OutFile $zip
    Expand-Archive -Force -Path $zip -DestinationPath $dir
  }
  $env:Path = "$dir;$env:Path"
  $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
  if ($userPath -notlike "*$dir*") { [System.Environment]::SetEnvironmentVariable("Path", "$userPath;$dir", "User") }
  arduino-cli version
}

function Get-LanIp {
  # The PC's address on the network that has the internet gateway (skips WSL/Hyper-V/VPN adapters).
  $cfg = Get-NetIPConfiguration -ErrorAction SilentlyContinue | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } |
         Sort-Object { $_.IPv4DefaultGateway.RouteMetric + $_.NetIPv4Interface.InterfaceMetric } | Select-Object -First 1
  if ($cfg) { return @($cfg.IPv4Address)[0].IPAddress }
  return (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
          Sort-Object -Property InterfaceMetric | Select-Object -First 1).IPAddress
}

function Write-Secrets {
  # Wi-Fi, PC address and device key go from backend\.env into device\seatsaver_cam\secrets.h (not in git).
  $envFile = Join-Path $Root "backend\.env"
  if (-not (Test-Path $envFile)) {
    $key = -join ((48..57) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
    (Get-Content (Join-Path $Root "backend\.env.example")) -replace "^DEVICE_API_KEY=.*", "DEVICE_API_KEY=$key" | Set-Content $envFile
  }
  $v = @{}
  # Read as UTF-8: Wi-Fi names can have non-English letters (e.g. a phone hotspot named in Chinese).
  Get-Content $envFile -Encoding UTF8 | ForEach-Object { if ($_ -match '^\s*([A-Z0-9_]+)\s*=\s*(.*)$') { $v[$Matches[1]] = $Matches[2].Trim() } }
  $ssid = $v["WIFI_SSID"]; $pass = $v["WIFI_PASS"]; $key = $v["DEVICE_API_KEY"]; $server = $v["SERVER_HOST"]
  if (-not $server) { $server = Get-LanIp }
  if (-not $ssid -or $ssid -eq "YOUR_WIFI_NAME") { Write-Host "Wi-Fi not set: add WIFI_SSID and WIFI_PASS to backend\.env" -ForegroundColor Yellow }
  # C string literal from the UTF-8 bytes; non-ASCII bytes become octal escapes so no encoding can mangle them.
  function C($x) {
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    foreach ($b in [Text.Encoding]::UTF8.GetBytes("$x")) {
      if ($b -eq 34) { [void]$sb.Append('\"') }
      elseif ($b -eq 92) { [void]$sb.Append('\\') }
      elseif ($b -lt 32 -or $b -gt 126) { [void]$sb.Append('\' + [Convert]::ToString([int]$b, 8).PadLeft(3, '0')) }
      else { [void]$sb.Append([char]$b) }
    }
    [void]$sb.Append('"')
    return $sb.ToString()
  }
  $lines = @("// Written by scripts\device.ps1 from backend\.env on $(Get-Date -Format s). Not in git.", "#pragma once")
  if ($ssid) { $lines += "#define WIFI_SSID $(C $ssid)" }
  if ($pass) { $lines += "#define WIFI_PASS $(C $pass)" }
  if ($server) { $lines += "#define SERVER_HOST $(C $server)" }
  if ($key) { $lines += "#define DEVICE_API_KEY $(C $key)" }
  foreach ($n in 2, 3) {
    if ($v["WIFI_SSID$n"]) { $lines += "#define WIFI_SSID$n $(C $v["WIFI_SSID$n"])"; $lines += "#define WIFI_PASS$n $(C $v["WIFI_PASS$n"])" }
  }
  Set-Content -Path (Join-Path $Sketch "secrets.h") -Value $lines -Encoding ASCII
  $second = ""
  foreach ($n in 2, 3) { if ($v["WIFI_SSID$n"]) { $second += " then '$($v["WIFI_SSID$n"])'" } }
  Write-Host "Firmware settings: Wi-Fi '$ssid'$second, server ${server}:8000 (from backend\.env)"
}

function Find-Port {
  if ($Port) { return $Port }
  $list = arduino-cli board list --format json | ConvertFrom-Json
  $ports = @($list.detected_ports | Where-Object { $_.port.protocol -eq "serial" })
  if ($ports.Count -eq 0) { throw "No serial port found. Plug the AMB82-mini in (Micro USB) and check Device Manager > Ports." }
  $pick = $ports | Where-Object { $_.port.properties.vid -in @("0x1A86", "0x1a86") } | Select-Object -First 1
  if (-not $pick) { $pick = $ports | Select-Object -First 1 }
  Write-Host "Using port $($pick.port.address) ($($pick.port.label))"
  return $pick.port.address
}

if ($Setup) {
  Need-ArduinoCli
  if (-not (Test-Path (Join-Path $env:LOCALAPPDATA "Arduino15\arduino-cli.yaml"))) { arduino-cli config init | Out-Null }
  arduino-cli config add board_manager.additional_urls $BoardUrl
  arduino-cli core update-index
  $ok = $false
  for ($try = 1; $try -le 3 -and -not $ok; $try++) {
    Write-Host "Installing Realtek AmebaPro2 board package (attempt $try of 3)..."
    arduino-cli core install realtek:AmebaPro2
    $ok = ($LASTEXITCODE -eq 0)
  }
  if (-not $ok) { Write-Host "Couldn't install the Realtek board package (network?)." -ForegroundColor Red; exit 1 }
  arduino-cli core list
  python -m pip install pyserial | Out-Null
  python (Join-Path $Root "scripts\gen_zones_h.py")
  Write-Host "Setup done. Next: edit device\seatsaver_cam\config.h (Wi-Fi + PC IP), then -Build and -Upload."
}
if ($Build -or $Upload) {
  Need-ArduinoCli
  python (Join-Path $Root "scripts\gen_zones_h.py")
  Write-Secrets
  arduino-cli compile --fqbn $Fqbn $Sketch
  if ($LASTEXITCODE -ne 0) { Write-Host "Build failed (see above)." -ForegroundColor Red; exit 1 }
}
if ($Upload) {
  $p = Find-Port
  if ($ManualButtons -and -not $NoPrompt) {
    Write-Host ""
    Write-Host ">>> Put the board in upload mode now: hold UART_DOWNLOAD, press and release RESET, release UART_DOWNLOAD." -ForegroundColor Yellow
    Read-Host "Press Enter when done"
  }
  # Realtek's upload tool can print "open fail" and still exit 0, so check its output too.
  $out = @(arduino-cli upload -p $p --fqbn $Fqbn $Sketch 2>&1 | ForEach-Object { $s = "$_"; Write-Host $s; $s })
  $code = $LASTEXITCODE
  $bad = @($out | Where-Object { $_ -match "open fail|loading fail|nop fail|Error in opening serial port|download fail" })
  if ($code -ne 0 -or $bad.Count -gt 0) {
    if ($out -match "open fail|Error in opening serial port") {
      Write-Host "Upload failed: $p is in use by another program. Close any serial monitor (Arduino IDE, PuTTY...)," -ForegroundColor Red
      Write-Host "or unplug the board and plug it back in, then try again." -ForegroundColor Red
    } elseif (-not $ManualButtons) {
      Write-Host "Auto upload failed. Run again with -ManualButtons." -ForegroundColor Yellow
    } else {
      Write-Host "Upload failed (see above)." -ForegroundColor Red
    }
    exit 1
  }
  Write-Host "Uploaded. Press RESET on the board once to start the new firmware."
}
if ($Monitor) {
  $p = Find-Port
  python (Join-Path $Root "scripts\serial_monitor.py") --port $p
}
if (-not ($Setup -or $Build -or $Upload -or $Monitor)) { Get-Help $MyInvocation.MyCommand.Path }
