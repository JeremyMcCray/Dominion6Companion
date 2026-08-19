# Dominions 6 Companion — Army Editor overlay launcher.
# Starts the companion server if needed, opens the editor as a compact app window,
# and pins it always-on-top so it floats over the game (windowed / borderless).
$ErrorActionPreference = 'SilentlyContinue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$url  = 'http://127.0.0.1:8770'

# 1. make sure the server is up
$up = $false
try { $r = Invoke-WebRequest -Uri "$url/api/state" -UseBasicParsing -TimeoutSec 2; $up = $true } catch {}
if (-not $up) {
  Write-Host 'Starting companion server...'
  $py = (Get-Command python -ErrorAction SilentlyContinue).Source
  if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
  if (-not $py) { Write-Host 'Python not found on PATH.'; exit 1 }
  Start-Process -FilePath $py -ArgumentList "`"$here\server.py`"" -WorkingDirectory $here -WindowStyle Minimized
  foreach ($i in 1..20) {
    Start-Sleep -Milliseconds 500
    try { Invoke-WebRequest -Uri "$url/api/state" -UseBasicParsing -TimeoutSec 2 | Out-Null; $up = $true; break } catch {}
  }
  if (-not $up) { Write-Host 'Server did not come up.'; exit 1 }
}

# 2. open the overlay as an app window (Edge, falling back to Chrome, then default browser)
$title = 'Dom6 Army Overlay'
$args2 = "--app=$url/overlay --window-size=460,780"
$edge   = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
if (-not (Test-Path $edge)) { $edge = "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe" }
$chrome = "$env:ProgramFiles\Google\Chrome\Application\chrome.exe"
if (-not (Test-Path $chrome)) { $chrome = "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe" }

if (Test-Path $edge)        { Start-Process -FilePath $edge   -ArgumentList $args2 }
elseif (Test-Path $chrome)  { Start-Process -FilePath $chrome -ArgumentList $args2 }
else                        { Start-Process "$url/overlay"; Write-Host 'No Edge/Chrome found; opened in default browser (not pinned).'; exit 0 }

# 3. pin the window always-on-top
Add-Type @'
using System;
using System.Runtime.InteropServices;
public class Win {
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
  public static readonly IntPtr TOPMOST = new IntPtr(-1);
  public const uint NOMOVE = 0x2, NOSIZE = 0x1, SHOWWINDOW = 0x40;
}
'@
$pinned = $false
foreach ($i in 1..40) {
  Start-Sleep -Milliseconds 500
  $p = Get-Process | Where-Object { $_.MainWindowTitle -like "*$title*" } | Select-Object -First 1
  if ($p -and $p.MainWindowHandle -ne 0) {
    [Win]::SetWindowPos($p.MainWindowHandle, [Win]::TOPMOST, 0, 0, 0, 0, [Win]::NOMOVE -bor [Win]::NOSIZE -bor [Win]::SHOWWINDOW) | Out-Null
    $pinned = $true
    break
  }
}
if ($pinned) { Write-Host 'Overlay pinned always-on-top.' }
else { Write-Host 'Overlay opened (could not find its window to pin — it will still work, just not always-on-top).' }
