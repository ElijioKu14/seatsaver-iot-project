<#
  Find which camera sensor this AMB82-mini has: build + upload the firmware for each common sensor
  and check whether the camera starts. The one that works is saved to device\seatsaver_cam\camera.txt,
  and every later build uses it. Double-click scripts\find_camera.bat. Log: tests\logs\find-camera.log
#>
param([string]$Port = "COM3", [string[]]$Sensors = @("gc2053", "sc2336", "gc4653", "f53", "gc5035", "f37", "imx307"))
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Logs = Join-Path $Root "tests\logs"
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Log = Join-Path $Logs "find-camera.log"
$dev = Join-Path $Root "scripts\device.ps1"
$probe = Join-Path $Root "scripts\probe_camera.py"
$CamFile = Join-Path $Root "device\seatsaver_cam\camera.txt"
function Log($line) { Write-Host $line; Add-Content -Path $Log -Value $line -Encoding UTF8 }
function Run($label, $script) {
  Log "== $label ($(Get-Date -Format HH:mm:ss))"
  & powershell -NoProfile -ExecutionPolicy Bypass -Command $script 2>&1 | ForEach-Object {
    $line = "$_"; Write-Host $line
    if ($line -notmatch "MiB /|KiB /| B / ") { Add-Content -Path $Log -Value $line -Encoding UTF8 }
  }
  return $LASTEXITCODE
}
"SeatSaver camera search $(Get-Date -Format s), port $Port" | Set-Content -Path $Log -Encoding UTF8
$found = $null
foreach ($s in $Sensors) {
  Log ""
  Log "######## Trying camera sensor: $s"
  $up = Run "upload $s" "& '$dev' -Upload -Port $Port -Camera $s"
  if ($up -ne 0) {
    Write-Host ""
    Write-Host ">>> Automatic upload didn't work. Put the board in upload mode by hand:" -ForegroundColor Yellow
    Write-Host ">>>   hold UART_DOWNLOAD, press and release RESET, release UART_DOWNLOAD" -ForegroundColor Yellow
    Read-Host "Press Enter when done"
    $up = Run "upload $s (manual)" "& '$dev' -Upload -Port $Port -Camera $s -ManualButtons -NoPrompt"
    if ($up -ne 0) { Log "RESULT ${s}: upload failed, stopping"; break }
    Write-Host ">>> Upload done. Press RESET on the board once." -ForegroundColor Yellow
  }
  $r = Run "probe $s" "python -u '$probe' $Port --seconds 75 --log '$(Join-Path $Logs "camera-$s.log")'"
  Log "RESULT ${s}: exit=$r"
  if ($r -eq 0) { $found = $s; break }
}
Log ""
if ($found) {
  Set-Content -Path $CamFile -Value $found -Encoding ASCII
  Log "FOUND camera sensor: $found (saved to device\seatsaver_cam\camera.txt; the board now runs this firmware)"
} else {
  Log "NOT FOUND: none of the sensors worked. Check the camera ribbon cable is plugged in fully (contacts facing the board)."
}
"DONE $(Get-Date -Format s)" | Add-Content -Path $Log -Encoding UTF8
