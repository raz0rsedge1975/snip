# Snip

Schlanker Ersatz für das Windows-Snipping-Tool: Bereichs-Screenshot (PNG/JPEG) und
Bereichs-Video (MP4, optional mit Systemton und Mikrofon). Python, tkinter, Dark Mode.

## Funktionen

- **Screenshot**: Bereich mit der Maus aufziehen, Speichern als PNG oder JPEG
  (Qualität Hoch / Mittel / Niedrig). Mit `pywin32` zusätzlich in die Zwischenablage.
- **Video**: Bereich wählen, roter Rahmen mit Start/Stop-Leiste, MP4 (H.264) mit
  wählbarer Bildrate (15/24/30/60) und Qualität (Hoch / Mittel / Niedrig).
  Systemton (WASAPI-Loopback) und Mikrofon über PyAudioWPatch.
- **Globale Hotkeys**, im Fenster änderbar (Standard: Strg+Umschalt+F9 Screenshot,
  Strg+Umschalt+F10 Video).
- Die Einstellungen im Fenster richten sich nach dem Umschalter Screenshot/Video.
- Einstellungen liegen in `%APPDATA%\snip\config.json`.

## Start

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\pythonw.exe snip.pyw
```

Oder Doppelklick auf `snip.pyw`, wenn die Pakete im Standard-Python installiert sind.

## exe bauen

```powershell
.\build.ps1                        # venv unter E:\Downloads\.venv
.\build.ps1 -Venv .\.venv          # anderes venv
```

Ergebnis: `dist\Snip.exe`. Das Skript ruft PyInstaller ausdrücklich mit dem Python aus
dem venv auf. Mit dem globalen `pyinstaller` fehlen sonst die Pakete in der exe
(`ModuleNotFoundError: No module named 'imageio_ffmpeg'`).

## Aufbau

Jede Klasse hat genau eine Aufgabe, die Übersicht steht im Docstring von `snip.pyw`.
Wichtige Klassen:

| Klasse | Aufgabe |
|---|---|
| `Settings` | Einstellungen laden, prüfen, speichern |
| `RegionSelector` | Bereich mit der Maus aufziehen |
| `ImageEncoder` / `ScreenshotTaker` | Bild als PNG/JPEG speichern |
| `Recorder`, `AudioRecorder`, `Muxer` | Video, Ton, Zusammenfügen per FFmpeg |
| `RecordingSession` | Ablauf einer Videoaufnahme |
| `ModeOptions` | Format/FPS und Qualität je nach Modus |
| `HotkeyManager` | globale Hotkeys (pynput) |
| `MainWindow` / `SnipApp` | Hauptfenster und Steuerung |
