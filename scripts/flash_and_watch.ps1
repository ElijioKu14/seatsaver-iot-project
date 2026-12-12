<#
  Flash and watch in one go: set up tools, build + upload the firmware, then watch the board for 3 minutes.
  Everything is also written to tests\logs\flash-run.log. Double-click scripts\flash_and_watch.bat to start.
#>
param([string]$Port = "", [double]$Minutes = 3, [switch]$Manual)
$ErrorActionPreference = "Continue"
# Find the board's USB-serial port (CH340) if none was given: the COM number differs between computers.
if (-not $Port) {
  $ch = Get-PnpDevice -Class Ports -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -match "CH34|USB-SERIAL|USB Serial" } | Select-Object -First 1
  if ($ch -and $ch.FriendlyName -match "\((COM\d+)\)") { $Port = $Matches[1] }
  if (-not $Port) {
    Write-Host "Board not found: plug the AMB82-mini in with a data USB cable (Device Manager > Ports should show USB-SERIAL CH340)." -ForegroundColor Red
    Read-Host "Press Enter to close"; exit 1
  }
  Write-Host "Board found on $Port ($($ch.FriendlyName))"
}
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path $Root "tests\logs"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Log = Join-Path $Logs "flash-run.log"
$Status = Join-Path $Logs "flash-status.txt"
"started $(Get-Date -Format s)" | Set-Content $Status
function Log($line) { Write-Host $line; Add-Content -Path $Log -Value $line -Encoding UTF8 }
function Run($label, $script) {
  Log "== $label ($(Get-Date -Format HH:mm:ss))"
  & powershell -NoProfile -ExecutionPolicy Bypass -Command $script 2>&1 | ForEach-Object {
    $line = "$_"
    Write-Host $line
    # Keep the log readable: skip download progress lines.
    if ($line -notmatch "MiB /|KiB /| B / ") { Add-Content -Path $Log -Value $line -Encoding UTF8 }
  }
  $code = $LASTEXITCODE
  "$label exit=$code" | Add-Content $Status
  return $code
}
function Show-PortUsers {
  # Programs that often keep a COM port open. Names only, for the log.
  $hits = Get-Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ProcessName -match "arduino|serial|putty|ttermpro|teraterm|coolterm|realterm|cura|upload_image|amebapro|python|node" -and $_.Id -ne $PID
  } | Select-Object -Property ProcessName, Id, MainWindowTitle
  Log "Programs that might be holding ${Port}:"
  if ($hits) { $hits | ForEach-Object { Log ("  {0} (pid {1}) {2}" -f $_.ProcessName, $_.Id, $_.MainWindowTitle) } } else { Log "  (none of the usual ones found)" }
  $dev = Get-PnpDevice -Class Ports -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -match $Port }
  if ($dev) { Log ("Device Manager: {0} status={1}" -f $dev.FriendlyName, $dev.Status) }
}
function Wait-Port($label) {
  if ((Run "port check ($label)" "python '$(Join-Path $Root "scripts\port_check.py")' $Port") -eq 0) { return $true }
  Show-PortUsers
  Write-Host ""
  Write-Host ">>> $Port is busy. Close any serial monitor (Arduino IDE, PuTTY, Tera Term...)," -ForegroundColor Yellow
  Write-Host ">>> or unplug the board's USB cable and plug it back in. Waiting up to 3 minutes..." -ForegroundColor Yellow
  return ((Run "port wait ($label)" "python '$(Join-Path $Root "scripts\port_check.py")' $Port --wait 180") -eq 0)
}

"SeatSaver flash run $(Get-Date -Format s) on $env:COMPUTERNAME, port $Port" | Set-Content -Path $Log -Encoding UTF8
Run "python" "python --version" | Out-Null
$dev = Join-Path $Root "scripts\device.ps1"
$cli = Join-Path $env:LOCALAPPDATA "arduino-cli\arduino-cli.exe"
$installed = (Test-Path $cli) -and ((& $cli core list 2>$null) -match "realtek:AmebaPro2")
if ($installed) {
  Log "== setup: Realtek board package already installed, skipping"
  "setup skipped (installed)" | Add-Content $Status
} elseif ((Run "setup" "& '$dev' -Setup") -ne 0) { "FAILED at setup" | Add-Content $Status; exit 1 }

if (-not (Wait-Port "before upload")) { "FAILED: $Port busy before upload" | Add-Content $Status; exit 1 }
if ($Manual) {
  Write-Host ""
  Write-Host ">>> Put the board in upload mode now:" -ForegroundColor Yellow
  Write-Host ">>>   1. Press and HOLD the UART_DOWNLOAD button (the 'D' / download button)" -ForegroundColor Yellow
  Write-Host ">>>   2. While holding it, press and release RESET ('R')" -ForegroundColor Yellow
  Write-Host ">>>   3. Release UART_DOWNLOAD" -ForegroundColor Yellow
  Read-Host "Press Enter when done"
  Log "== board put in upload mode by hand"
  $upArgs = "-Upload -Port $Port -ManualButtons -NoPrompt"
} else { $upArgs = "-Upload -Port $Port" }
$up = Run "upload" "& '$dev' $upArgs"
if ($up -ne 0 -and -not $Manual) {
  # Auto Flash only works once the board runs firmware built with it, so fall back to the buttons.
  Write-Host ""
  Write-Host ">>> Automatic upload didn't work. Put the board in upload mode by hand:" -ForegroundColor Yellow
  Write-Host ">>>   1. Press and HOLD the UART_DOWNLOAD button" -ForegroundColor Yellow
  Write-Host ">>>   2. While holding it, press and release RESET" -ForegroundColor Yellow
  Write-Host ">>>   3. Release UART_DOWNLOAD" -ForegroundColor Yellow
  Read-Host "Press Enter when done"
  Log "== board put in upload mode by hand (after auto upload failed)"
  $Manual = $true
  $up = Run "upload (manual)" "& '$dev' -Upload -Port $Port -ManualButtons -NoPrompt"
}
if ($up -ne 0) { "FAILED at upload" | Add-Content $Status; exit 1 }
if ($Manual) {
  Write-Host ""
  Write-Host ">>> Upload done. Press RESET on the board once (without holding anything) to start the new firmware." -ForegroundColor Yellow
  Read-Host "Press Enter when done"
}

Start-Sleep -Seconds 3
if (-not (Wait-Port "before monitor")) { "FAILED: $Port busy before monitor" | Add-Content $Status; exit 1 }
Write-Host ""
Write-Host ">>> If nothing appears in the next few seconds, press the RESET button on the board once." -ForegroundColor Yellow
Run "monitor" "python -u '$(Join-Path $Root "scripts\serial_monitor.py")' --port $Port --minutes $Minutes" | Out-Null
"DONE $(Get-Date -Format s)" | Add-Content $Status
