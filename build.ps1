# Baut dist\Snip.exe mit dem Python aus dem venv.
# Aufruf:  .\build.ps1                       (Standard-venv E:\Downloads\.venv)
#          .\build.ps1 -Venv C:\pfad\.venv   (anderes venv)
param(
    [string]$Venv = "E:\Downloads\.venv"
)

$ErrorActionPreference = "Stop"
$python = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "Kein Python im venv gefunden: $python"
}

# Vorab pruefen, ob die Pakete in genau diesem venv liegen
& $python -c "import imageio_ffmpeg, mss, PIL, pynput, PyInstaller"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Pakete fehlen im venv. Installieren mit: & '$python' -m pip install -r requirements.txt"
}

Set-Location $PSScriptRoot
& $python -m PyInstaller --noconfirm --clean --noconsole --onefile --name Snip `
    --collect-all imageio_ffmpeg --collect-all pyaudiowpatch `
    --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 `
    snip.pyw
if ($LASTEXITCODE -ne 0) { Write-Error "PyInstaller ist fehlgeschlagen." }

Write-Host "Fertig: $(Join-Path $PSScriptRoot 'dist\Snip.exe')"
