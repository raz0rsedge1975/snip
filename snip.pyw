#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Snip - Bereichs-Screenshot (PNG/JPEG) und Bereichs-Video (MP4) fuer Windows.

Start (Windows-Python, nicht WSL):
    pip install mss pillow pynput imageio-ffmpeg
    pip install PyAudioWPatch    # optional: Ton (Systemton + Mikrofon) bei Videos
    pip install pywin32          # optional: Screenshot in die Zwischenablage
    pythonw snip.pyw             # oder Doppelklick auf snip.pyw

Als exe bauen (im venv, in dem die Pakete installiert sind):
    python -m PyInstaller --noconfirm --clean --noconsole --onefile --name Snip
        --collect-all imageio_ffmpeg --collect-all pyaudiowpatch
        --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 snip.pyw
    (alles in eine Zeile; --collect-all pyaudiowpatch nimmt PortAudio/WASAPI mit)

Aufbau (jede Klasse hat genau eine Aufgabe):
    ScreenApi         kapselt die mss-Bibliothek (alte und neue Version)
    Settings          Einstellungen laden/speichern (%APPDATA%\\snip\\config.json)
    Keymap            Tastenkombinationen umwandeln und pruefen
    WinTweaks         Windows-Details (DPI, dunkle Titelleiste)
    Theme             Dark-Mode-Farben, Schrift (Segoe UI Variable Text) und ttk-Stile
    Monitors          Bildschirmgeometrie
    FileNamer         Dateinamen mit Zeitstempel
    RegionSelector    Bereich mit der Maus aufziehen
    ImageEncoder      Bildformat (PNG/JPEG) und Qualitaet -> Speicherparameter
    ScreenshotTaker   Bereich als PNG oder JPEG speichern
    RecordingClock    gemeinsame Startuhr fuer Video und Ton
    Recorder          Bereich per FFmpeg als MP4 aufnehmen (ohne Ton)
    AudioBackend      laedt PyAudioWPatch bei Bedarf
    AudioDevices      findet Mikrofone
    AudioSource       Basisklasse: Ton in eine WAV-Datei schreiben (fuellt Stille auf)
    LoopbackSource    Systemton (WASAPI-Loopback)
    MicrophoneSource  Mikrofon
    AudioRecorder     steuert die Tonquellen einer Aufnahme
    Muxer             Video und Ton per FFmpeg zusammenfuegen
    RecordingFrame    roter Rahmen um den Aufnahmebereich
    ControlBar        Start/Stop-Leiste mit Ton-Schaltern unter dem Rahmen
    RecordingSession  Ablauf einer Videoaufnahme (bereit -> laeuft -> fertig)
    Toast             kurze Einblendung bei verstecktem Fenster
    RoundedButton     Knopf mit geglaetteten runden Ecken (Pillow)
    ModeSelector      Umschalter Screenshot/Video aus zwei RoundedButtons
    HotkeyDialog      Dialog zum Aufnehmen einer neuen Tastenkombination
    HotkeyManager     globale Hotkeys (pynput) mit Befehls-Queue
    ModeOptions       Format/FPS und Qualitaet, je nach Modus Screenshot oder Video
    SettingsPanel     Einstellungsbereich im Hauptfenster
    MainWindow        Hauptfenster
    SnipApp           Steuerung: verbindet alles
"""

import ctypes
import datetime as dt
import io
import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import wave
from pathlib import Path
from tkinter import filedialog, ttk

import imageio_ffmpeg
import mss
from PIL import Image, ImageDraw, ImageTk
from pynput import keyboard


class ScreenApi:
    """Kapselt mss: neuere Versionen nennen die Klasse 'MSS', aeltere 'mss'."""

    @staticmethod
    def session():
        return getattr(mss, "MSS", None)() if hasattr(mss, "MSS") else mss.mss()


# ============================================================ Tastenkombinationen
class Keymap:
    """Wandelt Tk-Tastennamen in pynput-Kombinationen um und zurueck in Text."""

    MOD_KEYSYMS = {
        "Control_L": "<ctrl>", "Control_R": "<ctrl>",
        "Shift_L": "<shift>", "Shift_R": "<shift>",
        "Alt_L": "<alt>", "Alt_R": "<alt>",
    }
    MOD_ORDER = ("<ctrl>", "<alt>", "<shift>")
    SPECIAL = {
        "space": "<space>", "print": "<print_screen>", "pause": "<pause>",
        "insert": "<insert>", "home": "<home>", "end": "<end>",
        "prior": "<page_up>", "next": "<page_down>", "delete": "<delete>",
    }
    NAMES = {
        "<ctrl>": "Strg", "<alt>": "Alt", "<shift>": "Umschalt",
        "<print_screen>": "Druck", "<page_up>": "Bild↑", "<page_down>": "Bild↓",
    }

    @classmethod
    def key_from_keysym(cls, keysym):
        """Tk-Keysym -> pynput-Taste (z. B. 'F9' -> '<f9>'), None wenn nicht unterstuetzt."""
        low = keysym.lower()
        if re.fullmatch(r"f([1-9]|1\d|2[0-4])", low):
            return f"<{low}>"
        if len(keysym) == 1 and keysym.isalnum():
            return low
        return cls.SPECIAL.get(low)

    @classmethod
    def build(cls, modifiers, key):
        return "+".join([m for m in cls.MOD_ORDER if m in modifiers] + [key])

    @staticmethod
    def is_valid(combo):
        try:
            keyboard.HotKey.parse(combo)
            return True
        except Exception:
            return False

    @classmethod
    def to_text(cls, combo):
        parts = []
        for part in combo.split("+"):
            if part in cls.NAMES:
                parts.append(cls.NAMES[part])
            else:
                parts.append(part.strip("<>").upper())
        return "+".join(parts)


# ================================================================== Einstellungen
class Settings:
    """Persistente Einstellungen als JSON in %APPDATA%\\snip\\config.json."""

    DIR = Path(os.environ.get("APPDATA", Path.home())) / "snip"
    FILE = DIR / "config.json"
    FPS_CHOICES = (15, 24, 30, 60)
    QUALITY_LEVELS = ("Hoch", "Mittel", "Niedrig")      # gilt fuer Bild und Video
    QUALITY = {"Hoch": 20, "Mittel": 23, "Niedrig": 28}  # Video: CRF fuer libx264
    QUALITY_LEGACY = {"Normal": "Mittel", "Klein": "Niedrig"}  # alte config.json
    SHOT_FORMATS = ("PNG", "JPEG")
    DEFAULTS = {
        "hotkey_shot": "<ctrl>+<shift>+<f9>",
        "hotkey_rec": "<ctrl>+<shift>+<f10>",
        "shot_dir": str(Path.home() / "Pictures" / "Screenshots"),
        "video_dir": str(Path.home() / "Videos" / "Recordings"),
        "fps": 30,
        "quality": "Mittel",
        "shot_format": "PNG",
        "shot_quality": "Hoch",
        "hide_window": True,
        "audio_system": True,
        "audio_mic": False,
        "mic_device": "",
        "mode": "shot",
    }

    def __init__(self):
        self.data = dict(self.DEFAULTS)
        self.load()

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    @property
    def crf(self):
        return self.QUALITY[self.data["quality"]]

    def load(self):
        try:
            self.data.update(json.loads(self.FILE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        self._sanitize()

    def _sanitize(self):
        d, defaults = self.data, self.DEFAULTS
        for key in ("hotkey_shot", "hotkey_rec"):
            if not isinstance(d[key], str) or not Keymap.is_valid(d[key]):
                d[key] = defaults[key]
        if d["hotkey_shot"] == d["hotkey_rec"]:
            d["hotkey_shot"], d["hotkey_rec"] = defaults["hotkey_shot"], defaults["hotkey_rec"]
        if d["fps"] not in self.FPS_CHOICES:
            d["fps"] = defaults["fps"]
        d["quality"] = self.QUALITY_LEGACY.get(d["quality"], d["quality"])
        if d["quality"] not in self.QUALITY:
            d["quality"] = defaults["quality"]
        if d["shot_format"] not in self.SHOT_FORMATS:
            d["shot_format"] = defaults["shot_format"]
        if d["shot_quality"] not in self.QUALITY_LEVELS:
            d["shot_quality"] = defaults["shot_quality"]
        if d["mode"] not in ("shot", "rec"):
            d["mode"] = defaults["mode"]
        d["hide_window"] = bool(d["hide_window"])
        d["audio_system"] = bool(d["audio_system"])
        d["audio_mic"] = bool(d["audio_mic"])
        if not isinstance(d["mic_device"], str):
            d["mic_device"] = ""

    def save(self):
        try:
            self.DIR.mkdir(parents=True, exist_ok=True)
            self.FILE.write_text(json.dumps(self.data, indent=2, ensure_ascii=False),
                                 encoding="utf-8")
        except OSError:
            pass


# ======================================================================== Windows
class WinTweaks:
    """Kleine Windows-Anpassungen. Alles faengt Fehler ab (z. B. unter Linux)."""

    @staticmethod
    def set_dpi_aware():
        """Pixelkoordinaten von Tk und mss muessen uebereinstimmen (Skalierung)."""
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    @staticmethod
    def dark_titlebar(window):
        """Dunkle Titelleiste (Windows 10 20H1+/11)."""
        try:
            window.update()
            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            value = ctypes.c_int(1)
            for attribute in (20, 19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                    break
        except Exception:
            pass


class Theme:
    """Farben und ttk-Stile fuer den Dark Mode."""

    BG = "#1e1e1e"
    PANEL = "#2b2b2b"
    HOVER = "#3a3a3a"
    BORDER = "#3f3f3f"
    FG = "#e6e6e6"
    MUTED = "#9a9a9a"
    ACCENT = "#0a84ff"
    REC = "#ff5f57"
    FAMILIES = ("Segoe UI Variable Text", "Segoe UI")  # erste vorhandene wird genommen
    family = "Segoe UI"

    @classmethod
    def font(cls, size=10, bold=False):
        """Schrift als Tk-Tupel. Alle Stellen holen ihre Schrift hier ab."""
        return (cls.family, size, "bold") if bold else (cls.family, size)

    @classmethod
    def _resolve_font(cls, root):
        available = set(tkfont.families(root))
        for name in cls.FAMILIES:
            if name in available:
                cls.family = name
                break
        for named in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                      "TkCaptionFont"):
            try:
                tkfont.nametofont(named).configure(family=cls.family)
            except tk.TclError:
                pass

    @classmethod
    def apply(cls, root):
        cls._resolve_font(root)
        root.configure(bg=cls.BG)
        root.option_add("*TCombobox*Listbox.background", cls.PANEL)
        root.option_add("*TCombobox*Listbox.foreground", cls.FG)
        root.option_add("*TCombobox*Listbox.selectBackground", cls.ACCENT)
        root.option_add("*TCombobox*Listbox.selectForeground", "white")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", background=cls.BG, foreground=cls.FG, fieldbackground=cls.PANEL,
                        bordercolor=cls.BORDER, lightcolor=cls.BG, darkcolor=cls.BG,
                        troughcolor=cls.PANEL, selectbackground=cls.ACCENT,
                        selectforeground="white", font=cls.font())
        style.configure("TLabelframe", background=cls.BG, bordercolor=cls.BORDER)
        style.configure("TLabelframe.Label", background=cls.BG, foreground=cls.MUTED)
        style.configure("TCheckbutton", background=cls.BG, foreground=cls.FG)
        style.map("TCheckbutton", background=[("active", cls.BG)])
        style.configure("TEntry", fieldbackground=cls.PANEL, foreground=cls.FG)
        style.map("TEntry", fieldbackground=[("readonly", cls.PANEL)],
                  foreground=[("readonly", cls.FG)])
        style.configure("TCombobox", fieldbackground=cls.PANEL, background=cls.PANEL,
                        foreground=cls.FG, arrowcolor=cls.FG)
        style.map("TCombobox",
                  fieldbackground=[("disabled", cls.BG), ("readonly", cls.PANEL)],
                  foreground=[("disabled", cls.MUTED), ("readonly", cls.FG)],
                  arrowcolor=[("disabled", cls.MUTED)],
                  selectbackground=[("readonly", cls.PANEL)],
                  selectforeground=[("readonly", cls.FG)])
        style.configure("Muted.TLabel", foreground=cls.MUTED)


# ======================================================================= Hilfsklassen
class Monitors:
    """Geometrie der Bildschirme."""

    @staticmethod
    def virtual():
        """Virtueller Bildschirm ueber alle Monitore."""
        with ScreenApi.session() as sct:
            return dict(sct.monitors[0])

    @staticmethod
    def containing(box):
        """Monitor, auf dem die Mitte des Bereichs liegt."""
        x, y, w, h = box
        cx, cy = x + w // 2, y + h // 2
        with ScreenApi.session() as sct:
            for mon in sct.monitors[1:]:
                if (mon["left"] <= cx < mon["left"] + mon["width"]
                        and mon["top"] <= cy < mon["top"] + mon["height"]):
                    return dict(mon)
            return dict(sct.monitors[0])


class FileNamer:
    """Dateinamen mit Zeitstempel."""

    @staticmethod
    def next(directory, prefix, extension):
        directory.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        return directory / f"{prefix}_{stamp}.{extension}"


class Toast:
    """Kurze Einblendung unten rechts (wenn das Hauptfenster nicht sichtbar ist)."""

    @staticmethod
    def show(root, text, milliseconds=2500):
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        tk.Label(win, text=text, bg=Theme.PANEL, fg=Theme.FG, padx=14, pady=9,
                 font=Theme.font()).pack()
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"+{sw - win.winfo_width() - 20}+{sh - win.winfo_height() - 60}")
        win.after(milliseconds, win.destroy)


# ========================================================================== Knoepfe
class RoundedButton(tk.Canvas):
    """Knopf mit geglaetteten runden Ecken.

    Die Rundung wird mit Pillow vierfach ueberabgetastet gezeichnet und mit
    Transparenz auf den Untergrund gelegt (surface = Farbe des Elternbereichs),
    es bleiben also keine hellen Eckpixel. Stile:
        normal  grauer Knopf
        accent  blauer Hauptknopf
        ghost   unsichtbar, nur beim Ueberfahren hell (fuer Leisten)
    Mit set_selected(True) wird jeder Knopf blau (Umschalter)."""

    SCALE = 4
    PALETTE = {
        "normal": {"fill": Theme.PANEL, "hover": Theme.HOVER, "pressed": "#474747"},
        "accent": {"fill": Theme.ACCENT, "hover": "#2f95ff", "pressed": "#0066cc"},
    }
    SELECTED = {"fill": Theme.ACCENT, "hover": "#2f95ff", "pressed": "#0066cc"}
    _images = {}  # Cache der gerenderten Bilder (haelt auch die Referenzen)

    def __init__(self, parent, text, command=None, style="normal", surface=Theme.BG,
                 font=None, fg=None, padx=14, pady=8, radius=10, min_width=0,
                 outline=None, outline_width=2):
        super().__init__(parent, bg=surface, highlightthickness=0, bd=0, cursor="hand2")
        self._text = text
        self._command = command
        self._font = font or Theme.font()
        self._tkfont = tkfont.Font(font=self._font)
        if style == "ghost":
            self._palette = {"fill": surface, "hover": Theme.HOVER, "pressed": "#474747"}
        else:
            self._palette = self.PALETTE[style]
        self._fg = fg or ("white" if style == "accent" else Theme.FG)
        self._padx, self._pady = padx, pady
        self._radius = radius
        self._min_width = min_width
        self._outline = outline
        self._outline_width = outline_width
        self._selected = False
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._image = None
        self._fit()
        self.bind("<Configure>", lambda e: self._redraw(e.width, e.height))
        self.bind("<Enter>", lambda _e: self._set_hover(True))
        self.bind("<Leave>", lambda _e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    # ---- oeffentliche Schnittstelle
    def set_command(self, command):
        self._command = command

    def set_text(self, text):
        self._text = text
        self._fit()
        self._repaint()

    def set_fg(self, color):
        self._fg = color
        self._repaint()

    def set_min_width(self, min_width):
        self._min_width = min_width
        self._fit()
        self._repaint()

    def set_selected(self, selected):
        self._selected = bool(selected)
        self._repaint()

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)
        self._hover = self._pressed = False
        self.configure(cursor="hand2" if self._enabled else "arrow")
        self._repaint()

    # ---- Groesse und Zeichnen
    def _fit(self):
        width = max(self._min_width, self._tkfont.measure(self._text) + 2 * self._padx)
        height = self._tkfont.metrics("linespace") + 2 * self._pady
        self.configure(width=width, height=height)

    def _size(self):
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:  # noch nicht angezeigt: angeforderte Groesse
            width, height = int(self.cget("width")), int(self.cget("height"))
        return width, height

    def _repaint(self):
        self._redraw(*self._size())

    def _colors(self):
        colors = self.SELECTED if self._selected else self._palette
        if not self._enabled:
            return self._palette["fill"], Theme.MUTED
        if self._pressed:
            fill = colors["pressed"]
        elif self._hover:
            fill = colors["hover"]
        else:
            fill = colors["fill"]
        return fill, ("white" if self._selected else self._fg)

    def _redraw(self, width, height):
        if width < 4 or height < 4:
            return
        fill, text_color = self._colors()
        radius = min(self._radius, height // 2, width // 2)
        outline = self._outline if self._enabled else None
        self._image = self._render(width, height, radius, fill, outline,
                                   self._outline_width)
        self.delete("all")
        self.create_image(0, 0, image=self._image, anchor="nw")
        self.create_text(width / 2, height / 2, text=self._text, fill=text_color,
                         font=self._font)

    @classmethod
    def _render(cls, width, height, radius, fill, outline=None, outline_width=2):
        key = (width, height, radius, fill, outline, outline_width)
        image = cls._images.get(key)
        if image is None:
            s = cls.SCALE
            big = Image.new("RGBA", (width * s, height * s), (0, 0, 0, 0))
            ImageDraw.Draw(big).rounded_rectangle(
                (0, 0, width * s - 1, height * s - 1), radius=radius * s, fill=fill,
                outline=outline, width=outline_width * s if outline else 0)
            image = ImageTk.PhotoImage(big.resize((width, height), Image.LANCZOS))
            cls._images[key] = image
        return image

    # ---- Maus
    def _set_hover(self, hover):
        self._hover = hover and self._enabled
        if not hover:
            self._pressed = False
        self._repaint()

    def _on_press(self, _event):
        if self._enabled:
            self._pressed = True
            self._repaint()

    def _on_release(self, event):
        was_pressed = self._pressed
        self._pressed = False
        self._repaint()
        width, height = self._size()
        inside = 0 <= event.x < width and 0 <= event.y < height
        if was_pressed and inside and self._enabled and self._command:
            self._command()


class ModeSelector(tk.Frame):
    """Umschalter aus zwei RoundedButtons: genau einer ist aktiv."""

    def __init__(self, parent, options, value, on_change, surface=Theme.BG):
        super().__init__(parent, bg=surface)
        self.value = value
        self._on_change = on_change
        self._buttons = {}
        for text, key in options:
            button = RoundedButton(self, text, command=lambda k=key: self.select(k),
                                   surface=surface, padx=18, pady=9)
            button.set_selected(key == value)
            button.pack(side="left", padx=(0, 6))
            self._buttons[key] = button

    def select(self, key):
        self.value = key
        for name, button in self._buttons.items():
            button.set_selected(name == key)
        self._on_change(key)


# ========================================================================== Aufnahme
class RegionSelector:
    """Halbtransparentes Overlay ueber allen Monitoren: Bereich mit der Maus aufziehen."""

    def __init__(self, root):
        self.root = root
        self.box = None
        self._overlay = None
        self._canvas = None
        self._rect = None
        self._start = None

    def select(self):
        """Gibt (x, y, breite, hoehe) in Bildschirmpixeln zurueck, None bei Abbruch."""
        self.box = None
        self._rect = None
        self._start = None
        v = Monitors.virtual()
        ov = self._overlay = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.attributes("-alpha", 0.35)
        ov.configure(bg="black")
        ov.geometry(f"{v['width']}x{v['height']}+{v['left']}+{v['top']}")
        cv = self._canvas = tk.Canvas(ov, bg="black", highlightthickness=0, cursor="crosshair")
        cv.pack(fill="both", expand=True)
        cv.bind("<ButtonPress-1>", self._on_press)
        cv.bind("<B1-Motion>", self._on_drag)
        cv.bind("<ButtonRelease-1>", self._on_release)
        cv.bind("<ButtonPress-3>", self._cancel)
        ov.bind("<Escape>", self._cancel)
        ov.focus_force()
        self.root.wait_window(ov)
        self.root.update()  # sicherstellen, dass das Overlay wirklich weg ist
        return self.box

    def _cancel(self, _event=None):
        self._overlay.destroy()

    def _on_press(self, e):
        self._start = (e.x_root, e.y_root, e.x, e.y)
        self._rect = self._canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="white", width=2)

    def _on_drag(self, e):
        if self._rect is not None:
            _, _, cx, cy = self._start
            self._canvas.coords(self._rect, cx, cy, e.x, e.y)

    def _on_release(self, e):
        if self._start is None:
            self._cancel()
            return
        sx, sy = self._start[0], self._start[1]
        x0, x1 = sorted((sx, e.x_root))
        y0, y1 = sorted((sy, e.y_root))
        w, h = x1 - x0, y1 - y0
        w -= w % 2  # H.264 braucht gerade Abmessungen
        h -= h % 2
        if w >= 4 and h >= 4:
            self.box = (x0, y0, w, h)
        self._overlay.destroy()


class ImageEncoder:
    """Uebersetzt Bildformat und Qualitaetsstufe in Dateiendung und Pillow-Parameter.

    PNG ist verlustfrei, die Qualitaetsstufe spielt dort keine Rolle.
    JPEG 'Hoch' speichert ohne Farbunterabtastung (4:4:4), damit Schrift scharf bleibt."""

    JPEG_PARAMS = {
        "Hoch": {"quality": 95, "subsampling": 0},
        "Mittel": {"quality": 85},
        "Niedrig": {"quality": 70},
    }

    def __init__(self, image_format, quality):
        self.format = image_format if image_format in Settings.SHOT_FORMATS else "PNG"
        self.quality = quality if quality in self.JPEG_PARAMS else "Hoch"

    @property
    def extension(self):
        return "jpg" if self.format == "JPEG" else "png"

    def save(self, image, path):
        if self.format == "JPEG":
            image.convert("RGB").save(path, "JPEG", optimize=True,
                                      **self.JPEG_PARAMS[self.quality])
        else:
            image.save(path, "PNG")


class ScreenshotTaker:
    """Speichert einen Bildschirmbereich als PNG/JPEG (und optional in der Zwischenablage)."""

    def __init__(self, directory, encoder):
        self.directory = directory
        self.encoder = encoder

    def take(self, box):
        x, y, w, h = box
        with ScreenApi.session() as sct:
            shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
        image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        path = FileNamer.next(self.directory, "snip", self.encoder.extension)
        self.encoder.save(image, path)
        self._copy_to_clipboard(image)
        return path

    @staticmethod
    def _copy_to_clipboard(image):
        try:
            import win32clipboard
        except ImportError:
            return
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "BMP")
        data = buffer.getvalue()[14:]  # BMP-Dateikopf abschneiden -> DIB
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32clipboard.CF_DIB, data)
        finally:
            win32clipboard.CloseClipboard()


class RecordingClock:
    """Gemeinsame Startuhr fuer Video und Ton, damit beides synchron beginnt."""

    def __init__(self):
        self._event = threading.Event()
        self.t0 = 0.0

    @property
    def started(self):
        return self._event.is_set()

    def start(self):
        self.t0 = time.perf_counter()
        self._event.set()

    def wait(self, timeout=10.0):
        return self._event.wait(timeout)


class Recorder:
    """Nimmt einen Bereich (ohne Ton) auf und schickt die Rohbilder per Pipe an FFmpeg."""

    def __init__(self, box, path, fps, crf, clock):
        self.box = box
        self.path = path
        self.fps = fps
        self.frames_written = 0
        self._clock = clock
        self._stop = threading.Event()
        _, _, w, h = box
        command = [
            imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{w}x{h}",
            "-framerate", str(fps), "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path),
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=flags)
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    @property
    def duration(self):
        """Laenge des Videos in Sekunden (nach stop())."""
        return self.frames_written / self.fps

    def _capture_loop(self):
        x, y, w, h = self.box
        region = {"left": x, "top": y, "width": w, "height": h}
        expected = w * h * 4
        if not self._clock.wait():
            return
        t0 = self._clock.t0
        written = 0
        try:
            # mss-Instanz muss in dem Thread entstehen, der sie benutzt
            with ScreenApi.session() as sct:
                while not self._stop.is_set():
                    data = sct.grab(region).bgra
                    if len(data) == expected:
                        # Zeit halten: bei langsamer Aufnahme Bilder wiederholen
                        due = int((time.perf_counter() - t0) * self.fps) + 1
                        while written < due:
                            self._proc.stdin.write(data)
                            written += 1
                        self.frames_written = written
                    delay = t0 + written / self.fps - time.perf_counter()
                    if delay > 0:
                        time.sleep(delay)
        except (BrokenPipeError, OSError):
            pass

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
        try:
            self._proc.stdin.close()
        except OSError:
            pass
        self._proc.wait(timeout=60)


# ================================================================================ Ton
class AudioBackend:
    """Laedt PyAudioWPatch bei Bedarf. Ohne die Bibliothek laeuft Snip ohne Ton."""

    _module = None
    _tried = False

    @classmethod
    def module(cls):
        if not cls._tried:
            cls._tried = True
            try:
                import pyaudiowpatch
                cls._module = pyaudiowpatch
            except ImportError:
                cls._module = None
        return cls._module

    @classmethod
    def available(cls):
        return cls.module() is not None


class AudioDevices:
    """Findet Audiogeraete ueber die WASAPI-Schnittstelle."""

    @staticmethod
    def wasapi(pa):
        return pa.get_host_api_info_by_type(AudioBackend.module().paWASAPI)

    @classmethod
    def microphones(cls, pa):
        """Alle WASAPI-Eingabegeraete (ohne Loopback)."""
        api_index = cls.wasapi(pa)["index"]
        found = []
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            if (info["hostApi"] == api_index and info["maxInputChannels"] > 0
                    and not info.get("isLoopbackDevice", False)):
                found.append(info)
        return found

    @classmethod
    def microphone_names(cls):
        module = AudioBackend.module()
        if module is None:
            return []
        pa = module.PyAudio()
        try:
            return [info["name"] for info in cls.microphones(pa)]
        except Exception:
            return []
        finally:
            pa.terminate()


class AudioSource:
    """Basisklasse: nimmt Ton auf und schreibt ihn in eine WAV-Datei.

    Die Uhr (RecordingClock) legt den Nullpunkt fest. Entstehen Luecken, etwa weil
    WASAPI-Loopback bei Stille keine Daten liefert, werden sie mit Stille gefuellt,
    damit der Ton zeitlich zum Video passt."""

    label = "Ton"
    CHUNK = 1024
    GAP_TOLERANCE = 0.2  # Sekunden, ab denen eine Luecke aufgefuellt wird

    def __init__(self, wav_path, clock):
        self.wav_path = wav_path
        self.rate = 0
        self.channels = 0
        self._clock = clock
        self._pa = None
        self._stream = None
        self._wave = None
        self._frames = 0
        self._running = False
        self._lock = threading.Lock()

    def _select_device(self, pa):
        raise NotImplementedError

    def start(self):
        module = AudioBackend.module()
        if module is None:
            raise RuntimeError("PyAudioWPatch ist nicht installiert")
        self._pa = module.PyAudio()
        try:
            info = self._select_device(self._pa)
            self.rate = int(info["defaultSampleRate"])
            self.channels = max(1, int(info["maxInputChannels"]))
            self._wave = wave.open(str(self.wav_path), "wb")
            self._wave.setnchannels(self.channels)
            self._wave.setsampwidth(2)
            self._wave.setframerate(self.rate)
            self._running = True
            self._stream = self._pa.open(
                format=module.paInt16, channels=self.channels, rate=self.rate, input=True,
                input_device_index=info["index"], frames_per_buffer=self.CHUNK,
                stream_callback=self._on_data)
        except Exception:
            self.abort()
            raise

    def _on_data(self, in_data, frame_count, _time_info, _status):
        """Callback im Audio-Thread: Daten schreiben, vorher Luecken fuellen."""
        if self._running and self._clock.started:
            with self._lock:
                if self._wave is not None:
                    self._fill_gap(frame_count)
                    self._wave.writeframes(in_data)
                    self._frames += frame_count
        return (None, AudioBackend.module().paContinue)

    def _fill_gap(self, incoming):
        expected = int((time.perf_counter() - self._clock.t0) * self.rate) - incoming
        missing = expected - self._frames
        if missing > self.GAP_TOLERANCE * self.rate:
            self._write_silence(missing)

    def _write_silence(self, frames):
        block = 4096
        while frames > 0:
            n = min(frames, block)
            self._wave.writeframes(bytes(2 * self.channels * n))
            self._frames += n
            frames -= n

    def stop(self, duration):
        """Beenden und auf die Videolaenge (Sekunden) mit Stille auffuellen."""
        with self._lock:
            self._running = False
        self._close_stream()  # ausserhalb des Locks: wartet auf den Callback
        with self._lock:
            if self._wave is not None:
                target = int(duration * self.rate)
                if target > self._frames:
                    self._write_silence(target - self._frames)
                self._wave.close()
                self._wave = None
        self._terminate()

    def abort(self):
        """Abbrechen und die WAV-Datei verwerfen."""
        with self._lock:
            self._running = False
        self._close_stream()
        with self._lock:
            if self._wave is not None:
                self._wave.close()
                self._wave = None
        self._terminate()
        try:
            self.wav_path.unlink()
        except OSError:
            pass

    def _close_stream(self):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _terminate(self):
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


class LoopbackSource(AudioSource):
    """Systemton: WASAPI-Loopback des Standard-Ausgabegeraets."""

    label = "Systemton"

    def _select_device(self, pa):
        speakers = pa.get_device_info_by_index(AudioDevices.wasapi(pa)["defaultOutputDevice"])
        if speakers.get("isLoopbackDevice"):
            return speakers
        for loopback in pa.get_loopback_device_info_generator():
            if speakers["name"] in loopback["name"]:
                return loopback
        raise RuntimeError("kein Loopback-Gerät für die Standard-Ausgabe gefunden")


class MicrophoneSource(AudioSource):
    """Mikrofon: gewaehltes Geraet oder das Standard-Eingabegeraet."""

    label = "Mikrofon"

    def __init__(self, wav_path, clock, device_name=""):
        super().__init__(wav_path, clock)
        self.device_name = device_name

    def _select_device(self, pa):
        if self.device_name:
            for info in AudioDevices.microphones(pa):
                if info["name"] == self.device_name:
                    return info
        return pa.get_device_info_by_index(AudioDevices.wasapi(pa)["defaultInputDevice"])


class AudioRecorder:
    """Steuert die Tonquellen einer Aufnahme. Faellt eine Quelle aus, laeuft der Rest weiter."""

    def __init__(self, base, clock, system, microphone, mic_device):
        self.active = []
        self.warnings = []
        self._pending = []
        if system:
            self._pending.append(LoopbackSource(base.with_name(base.name + ".system.wav"), clock))
        if microphone:
            self._pending.append(MicrophoneSource(base.with_name(base.name + ".mic.wav"),
                                                  clock, mic_device))

    @property
    def wav_files(self):
        return [source.wav_path for source in self.active]

    def start(self):
        for source in self._pending:
            try:
                source.start()
                self.active.append(source)
            except Exception as exc:
                self.warnings.append(f"{source.label}: {exc}")
                source.abort()

    def stop(self, duration):
        for source in self.active:
            source.stop(duration)

    def abort(self):
        for source in self._pending:
            source.abort()

    def cleanup(self):
        for source in self._pending:
            try:
                source.wav_path.unlink()
            except OSError:
                pass


class Muxer:
    """Fuegt Video und Ton per FFmpeg zusammen (Video wird nicht neu codiert)."""

    SAMPLE_RATE = 48000

    @classmethod
    def mux(cls, video, wavs, output, duration):
        command = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(video)]
        for wav in wavs:
            command += ["-i", str(wav)]
        command += ["-filter_complex", cls._filter(len(wavs)),
                    "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}",
                    "-movflags", "+faststart", str(output)]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, creationflags=flags)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "FFmpeg-Fehler")

    @classmethod
    def _filter(cls, count):
        """Jede Quelle auf 48 kHz Stereo bringen, bei mehreren mischen."""
        fmt = f"aresample={cls.SAMPLE_RATE},aformat=channel_layouts=stereo"
        if count == 1:
            return f"[1:a]{fmt}[a]"
        parts = [f"[{i + 1}:a]{fmt}[a{i}]" for i in range(count)]
        inputs = "".join(f"[a{i}]" for i in range(count))
        mix = f"{inputs}amix=inputs={count}:duration=longest:normalize=0,alimiter=limit=0.95[a]"
        return ";".join(parts) + ";" + mix


# ============================================================== Aufnahme-Oberflaeche
class RecordingFrame:
    """Roter Rahmen aus vier schmalen Fenstern, AUSSERHALB des Aufnahmebereichs."""

    THICKNESS = 3

    def __init__(self, root, box):
        x, y, w, h = box
        t = self.THICKNESS
        parts = [
            (x - t, y - t, w + 2 * t, t),  # oben
            (x - t, y + h, w + 2 * t, t),  # unten
            (x - t, y, t, h),              # links
            (x + w, y, t, h),              # rechts
        ]
        self._windows = []
        for gx, gy, gw, gh in parts:
            win = tk.Toplevel(root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg=Theme.REC)
            win.geometry(f"{gw}x{gh}+{gx}+{gy}")
            self._windows.append(win)

    def close(self):
        for win in self._windows:
            win.destroy()


class ControlBar:
    """Kleine Leiste unter dem Aufnahmerahmen: Ton-Schalter, Start/Stop, Zeit, Abbrechen."""

    GAP = RecordingFrame.THICKNESS + 6
    TOGGLES = (("audio_system", "Ton"), ("audio_mic", "Mikro"))

    def __init__(self, root, box, on_toggle, on_cancel, settings):
        self._settings = settings
        self._win = tk.Toplevel(root)
        self._win.overrideredirect(True)
        self._win.attributes("-topmost", True)
        self._win.configure(bg=Theme.BORDER)
        inner = tk.Frame(self._win, bg=Theme.PANEL)
        inner.pack(padx=1, pady=1)
        self._audio_buttons = []
        if AudioBackend.available():
            for key, text in self.TOGGLES:
                button = RoundedButton(inner, text, style="ghost", surface=Theme.PANEL,
                                       fg=Theme.MUTED, font=Theme.font(9), padx=10, pady=5,
                                       radius=8)
                button.set_command(lambda k=key, b=button: self._flip(k, b))
                button.set_selected(settings[key])
                button.pack(side="left", padx=(2, 0), pady=3)
                self._audio_buttons.append(button)
        self._toggle = self._make_button(inner, "●  Start", on_toggle, Theme.REC)
        self._toggle.pack(side="left", padx=(2, 0), pady=3)
        self._timer = tk.Label(inner, text="00:00", bg=Theme.PANEL, fg=Theme.MUTED,
                               font=Theme.font(), width=6)
        self._timer.pack(side="left")
        self._cancel = self._make_button(inner, "✕", on_cancel, Theme.MUTED)
        self._cancel.pack(side="left", padx=(0, 2), pady=3)
        self._place(box)

    @staticmethod
    def _make_button(parent, text, command, color):
        return RoundedButton(parent, text, command, style="ghost", surface=Theme.PANEL,
                             fg=color, font=Theme.font(10, True), padx=12, pady=5, radius=8)

    def _flip(self, key, button):
        """Ton-Schalter umlegen: an = blau, aus = grau."""
        self._settings[key] = not self._settings[key]
        self._settings.save()
        button.set_selected(self._settings[key])

    def _place(self, box):
        """Unter den Rahmen setzen; passt das nicht auf den Monitor, darueber."""
        x, y, w, h = box
        self._win.update_idletasks()
        bw, bh = self._win.winfo_reqwidth(), self._win.winfo_reqheight()
        mon = Monitors.containing(box)
        px = x + w - bw  # rechtsbuendig zum Rahmen
        px = max(mon["left"], min(px, mon["left"] + mon["width"] - bw))
        py = y + h + self.GAP
        if py + bh > mon["top"] + mon["height"]:
            py = y - self.GAP - bh
            if py < mon["top"]:
                py = y + h - bh - 8  # Notloesung bei Vollbild: innerhalb des Bereichs
        self._win.geometry(f"+{px}+{py}")

    def set_recording(self, recording):
        if recording:
            self._toggle.set_text("■  Stop")
            self._toggle.set_fg("white")
            self._cancel.pack_forget()
            for button in self._audio_buttons:
                button.pack_forget()

    def set_time(self, text):
        self._timer.configure(text=text, fg=Theme.FG)

    def close(self):
        self._win.destroy()


class RecordingSession:
    """Ablauf einer Videoaufnahme: bereit (Start-Knopf) -> laeuft -> beendet."""

    def __init__(self, root, box, settings, was_state, on_finished):
        self.root = root
        self.box = box
        self.settings = settings
        self.was_state = was_state
        self._on_finished = on_finished  # (session, pfad|None, fehler|None, hinweis|None)
        self._recorder = None
        self._audio = None
        self._final_path = None
        self._started_at = 0.0
        self._frame = RecordingFrame(root, box)
        self._bar = ControlBar(root, box, self.toggle, self.cancel, settings)

    @property
    def is_recording(self):
        return self._recorder is not None

    def toggle(self):
        if self.is_recording:
            self.finish()
        else:
            self._start()

    def _start(self):
        clock = RecordingClock()
        system = self.settings["audio_system"]
        mic = self.settings["audio_mic"]
        use_audio = AudioBackend.available() and (system or mic)
        try:
            self._final_path = FileNamer.next(Path(self.settings["video_dir"]), "rec", "mp4")
            video_path = self._final_path
            if use_audio:  # Video erst ohne Ton, Zusammenbau beim Stopp
                video_path = self._final_path.with_name(self._final_path.stem + ".video.mp4")
                self._audio = AudioRecorder(self._final_path.with_suffix(""), clock,
                                            system, mic, self.settings["mic_device"])
                self._audio.start()
            self._recorder = Recorder(self.box, video_path, self.settings["fps"],
                                      self.settings.crf, clock)
        except Exception as exc:
            if self._audio:
                self._audio.abort()
                self._audio = None
            self._close_ui()
            self._on_finished(self, None, f"Aufnahme nicht möglich: {exc}", None)
            return
        clock.start()  # Video und Ton beginnen gemeinsam
        self._started_at = clock.t0
        self._bar.set_recording(True)
        self._tick()

    def _tick(self):
        if not self.is_recording:
            return
        seconds = int(time.perf_counter() - self._started_at)
        self._bar.set_time(f"{seconds // 60:02d}:{seconds % 60:02d}")
        self.root.after(250, self._tick)

    def finish(self):
        """Aufnahme beenden, Ton einbinden und Datei abschliessen."""
        recorder, self._recorder = self._recorder, None
        audio, self._audio = self._audio, None
        self._close_ui()
        path, error, warning = None, None, None
        if recorder:
            try:
                recorder.stop()
                path, warning = self._assemble(recorder, audio)
            except Exception as exc:
                error = f"Video konnte nicht abgeschlossen werden: {exc}"
        self._on_finished(self, path, error, warning)

    def _assemble(self, recorder, audio):
        """Video und Ton zusammenfuegen. Gibt (Datei, Hinweistext|None) zurueck."""
        if audio is None:
            return recorder.path, None
        final = self._final_path
        warnings = list(audio.warnings)
        try:
            audio.stop(recorder.duration)
            muxed = False
            if audio.active:
                try:
                    Muxer.mux(recorder.path, audio.wav_files, final, recorder.duration)
                    muxed = True
                except Exception as exc:
                    warnings.append(f"Ton konnte nicht eingebunden werden: {exc}")
            if not muxed:  # Video ohne Ton behalten
                os.replace(recorder.path, final)
            return final, "; ".join(warnings) or None
        finally:
            audio.cleanup()
            try:
                if recorder.path != final:
                    recorder.path.unlink()
            except OSError:
                pass

    def cancel(self):
        """Abbrechen, bevor aufgenommen wurde."""
        self._close_ui()
        self._on_finished(self, None, None, None)

    def _close_ui(self):
        self._frame.close()
        self._bar.close()


# ========================================================================== Hotkeys
class HotkeyDialog(tk.Toplevel):
    """Modaler Dialog: wartet auf eine Tastenkombination."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("Hotkey festlegen")
        self.configure(bg=Theme.BG)
        self.resizable(False, False)
        self.result = None
        self._modifiers = set()
        self._message = tk.StringVar(value="Tastenkombination drücken …\nEsc = abbrechen")
        tk.Label(self, textvariable=self._message, bg=Theme.BG, fg=Theme.FG,
                 font=Theme.font(11), padx=34, pady=26, justify="center").pack()
        self.geometry(f"+{parent.winfo_rootx() + 40}+{parent.winfo_rooty() + 40}")
        self.bind("<KeyPress>", self._on_press)
        self.bind("<KeyRelease>", self._on_release)
        self.update()
        WinTweaks.dark_titlebar(self)
        self.grab_set()
        self.focus_force()

    @classmethod
    def ask(cls, parent):
        dialog = cls(parent)
        parent.wait_window(dialog)
        return dialog.result

    def _on_press(self, event):
        keysym = event.keysym
        if keysym == "Escape":
            self.destroy()
            return
        if keysym in Keymap.MOD_KEYSYMS:
            self._modifiers.add(Keymap.MOD_KEYSYMS[keysym])
            return
        key = Keymap.key_from_keysym(keysym)
        if key is None:
            self._message.set("Diese Taste wird nicht unterstützt.\nAndere Taste drücken …")
            return
        if len(key) == 1 and not self._modifiers:
            self._message.set("Bitte mit Strg, Alt oder Umschalt kombinieren.")
            return
        combo = Keymap.build(self._modifiers, key)
        if not Keymap.is_valid(combo):
            self._message.set("Ungültige Kombination.")
            return
        self.result = combo
        self.destroy()

    def _on_release(self, event):
        self._modifiers.discard(Keymap.MOD_KEYSYMS.get(event.keysym))


class HotkeyManager:
    """Globale Hotkeys. Die Callbacks laufen in einem fremden Thread, daher werden
    Befehle ueber eine Queue an den Tk-Hauptthread weitergereicht."""

    def __init__(self):
        self.commands = queue.Queue()
        self._listener = None

    def start(self, combo_shot, combo_rec):
        """Startet die Hotkeys. Gibt einen Fehlertext zurueck oder None."""
        self.stop()
        try:
            self._listener = keyboard.GlobalHotKeys({
                combo_shot: lambda: self.commands.put("shot"),
                combo_rec: lambda: self.commands.put("rec"),
            })
            self._listener.start()
        except Exception as exc:
            self._listener = None
            return f"Hotkeys nicht verfügbar: {exc}"
        return None

    def stop(self):
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def drain(self):
        """Alle anstehenden Befehle holen."""
        items = []
        try:
            while True:
                items.append(self.commands.get_nowait())
        except queue.Empty:
            return items


# ============================================================================ Fenster
class ModeOptions:
    """Zwei Einstellungszeilen, deren Inhalt vom Modus abhaengt.

    Screenshot: Format (PNG/JPEG) und Bildqualitaet (nur bei JPEG aktiv)
    Video:      Bilder pro Sekunde und Videoqualitaet
    Es werden nur Beschriftung und Werte getauscht, das Fenster behaelt seine Groesse."""

    LAYOUT = {
        "shot": (("Format", "shot_format", Settings.SHOT_FORMATS),
                 ("Bildqualität", "shot_quality", Settings.QUALITY_LEVELS)),
        "rec": (("Bilder pro Sekunde", "fps", Settings.FPS_CHOICES),
                ("Videoqualität", "quality", Settings.QUALITY_LEVELS)),
    }

    def __init__(self, parent, settings, row, mode):
        self.settings = settings
        self.mode = None
        self._rows = []
        self._labels = []
        for offset in range(2):
            label = tk.StringVar()
            widget = ttk.Label(parent, textvariable=label)
            widget.grid(row=row + offset, column=0, sticky="w", pady=3)
            self._labels.append((label, widget))
            combo = ttk.Combobox(parent, state="readonly", width=8)
            combo.grid(row=row + offset, column=1, columnspan=2, sticky="w",
                       padx=(10, 0), pady=3)
            combo.bind("<<ComboboxSelected>>", lambda _e, i=offset: self._changed(i))
            self._rows.append((label, combo))
        self._reserve_label_width(parent)
        self.set_mode(mode)

    def _reserve_label_width(self, parent):
        """Spalte so breit wie die breiteste moegliche Beschriftung: kein Springen.

        Gemessen wird das echte Label (Text + Innenabstand des ttk-Stils), nicht nur
        der Text. Die Auswahlfelder haben eine feste Breite (width=8) und springen nicht."""
        widest = 0
        for label, widget in self._labels:
            for rows in self.LAYOUT.values():
                for text, _key, _values in rows:
                    label.set(text)
                    widget.update_idletasks()
                    widest = max(widest, widget.winfo_reqwidth())
        parent.columnconfigure(0, minsize=widest)

    def set_mode(self, mode):
        self.mode = mode
        for (label, combo), (text, key, values) in zip(self._rows, self.LAYOUT[mode]):
            label.set(text)
            combo.configure(state="readonly", values=[str(v) for v in values])
            combo.set(str(self.settings[key]))
        self._update_states()

    def _changed(self, index):
        _text, key, values = self.LAYOUT[self.mode][index]
        chosen = self._rows[index][1].get()
        self.settings[key] = next(v for v in values if str(v) == chosen)
        self.settings.save()
        self._update_states()

    def _update_states(self):
        """Bei PNG ist die Bildqualitaet ohne Bedeutung: Feld ausgrauen."""
        lossless = self.mode == "shot" and self.settings["shot_format"] == "PNG"
        self._rows[1][1].configure(state="disabled" if lossless else "readonly")


class SettingsPanel(ttk.LabelFrame):
    """Einstellungsbereich: Hotkeys, Ordner, Format/FPS, Qualitaet, Ton, Fensterverhalten."""

    HOTKEY_ROWS = (("hotkey_shot", "Hotkey Screenshot"), ("hotkey_rec", "Hotkey Video"))
    DIR_ROWS = (("shot_dir", "Ordner Bilder"), ("video_dir", "Ordner Videos"))
    MIC_DEFAULT = "Standard-Mikrofon"

    def __init__(self, parent, settings, on_hotkey_click, mode):
        super().__init__(parent, text=" Einstellungen ", padding=10)
        self.settings = settings
        self._on_hotkey_click = on_hotkey_click
        self._hotkey_buttons = {}
        self._dir_vars = {}
        self.columnconfigure(1, weight=1)
        row = 0
        for key, label in self.HOTKEY_ROWS:
            self._add_hotkey_row(row, key, label)
            row += 1
        for key, label in self.DIR_ROWS:
            self._add_dir_row(row, key, label)
            row += 1
        self.mode_options = ModeOptions(self, settings, row, mode)
        self._add_audio_rows(row + 2)
        self._add_hide_row(row + 5)

    def set_mode(self, mode):
        self.mode_options.set_mode(mode)

    def refresh_hotkeys(self):
        for key, button in self._hotkey_buttons.items():
            button.set_text(Keymap.to_text(self.settings[key]))

    def _add_hotkey_row(self, row, key, label):
        ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=3)
        button = RoundedButton(self, Keymap.to_text(self.settings[key]),
                               command=lambda k=key: self._on_hotkey_click(k),
                               padx=14, pady=7)
        button.grid(row=row, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=3)
        self._hotkey_buttons[key] = button

    def _add_dir_row(self, row, key, label):
        ttk.Label(self, text=label).grid(row=row, column=0, sticky="w", pady=3)
        var = tk.StringVar(value=self.settings[key])
        self._dir_vars[key] = var
        ttk.Entry(self, textvariable=var, state="readonly").grid(
            row=row, column=1, sticky="ew", padx=(10, 4), pady=3)
        RoundedButton(self, "…", command=lambda k=key: self._pick_dir(k),
                      padx=12, pady=5, min_width=40).grid(row=row, column=2, pady=3)

    def _pick_dir(self, key):
        chosen = filedialog.askdirectory(initialdir=self.settings[key], parent=self)
        if chosen:
            path = str(Path(chosen))
            self.settings[key] = path
            self._dir_vars[key].set(path)
            self.settings.save()

    def _add_audio_rows(self, row):
        """Zwei Haken (Systemton, Mikrofon) und die Auswahl des Mikrofons."""
        available = AudioBackend.available()
        suffix = "" if available else "  (PyAudioWPatch fehlt)"
        state = "normal" if available else "disabled"
        for offset, key, text in ((0, "audio_system", "Systemton aufnehmen"),
                                  (1, "audio_mic", "Mikrofon aufnehmen")):
            var = tk.BooleanVar(value=self.settings[key] and available)
            ttk.Checkbutton(
                self, text=text + suffix, variable=var, state=state,
                command=lambda k=key, v=var: self._set(k, v.get()),
            ).grid(row=row + offset, column=0, columnspan=3, sticky="w",
                   pady=(8 if offset == 0 else 2, 0))
        ttk.Label(self, text="Mikrofon").grid(row=row + 2, column=0, sticky="w", pady=3)
        combo = ttk.Combobox(
            self, state="readonly" if available else "disabled", values=[self.MIC_DEFAULT],
            postcommand=lambda: combo.configure(
                values=[self.MIC_DEFAULT] + AudioDevices.microphone_names()))
        combo.set(self.settings["mic_device"] or self.MIC_DEFAULT)
        combo.grid(row=row + 2, column=1, columnspan=2, sticky="ew", padx=(10, 0), pady=3)
        combo.bind("<<ComboboxSelected>>", lambda _e: self._set(
            "mic_device", "" if combo.get() == self.MIC_DEFAULT else combo.get()))

    def _add_hide_row(self, row):
        var = tk.BooleanVar(value=self.settings["hide_window"])
        check = ttk.Checkbutton(self, text="Fenster beim Aufnehmen verstecken", variable=var,
                                command=lambda: self._set("hide_window", var.get()))
        check.grid(row=row, column=0, columnspan=3, sticky="w", pady=(8, 0))

    def _set(self, key, value):
        self.settings[key] = value
        self.settings.save()


class MainWindow(tk.Tk):
    """Hauptfenster: Modus waehlen, 'Neu', Statuszeile, Einstellungen."""

    def __init__(self, settings, on_new, on_open_folder, on_hotkey_click):
        super().__init__()
        self.settings = settings
        self._on_new = on_new
        self._on_open_folder = on_open_folder
        self.title("Snip")
        self.resizable(False, False)
        Theme.apply(self)
        self.status_var = tk.StringVar(value="Bereit.")
        self._build(on_hotkey_click)
        self.update()
        WinTweaks.dark_titlebar(self)

    @property
    def mode(self):
        return self._modes.value

    def _build(self, on_hotkey_click):
        top = ttk.Frame(self, padding=(14, 14, 14, 6))
        top.pack(fill="x")
        self._modes = ModeSelector(top, (("Screenshot", "shot"), ("Video", "rec")),
                                   self.settings["mode"], self._mode_changed)
        self._modes.pack(side="left")
        self._new_button = RoundedButton(top, "Neu", command=lambda: self._on_new(self.mode),
                                         padx=18, pady=9, outline=Theme.ACCENT)
        self._new_button.pack(side="right")

        status = ttk.Frame(self, padding=(14, 6, 14, 0))
        status.pack(fill="x")
        ttk.Label(status, textvariable=self.status_var, style="Muted.TLabel",
                  wraplength=330, justify="left").pack(side="left", fill="x", expand=True)
        self._open_button = RoundedButton(status, "Ordner öffnen",
                                          command=self._on_open_folder, padx=12, pady=7)
        self._open_button.set_enabled(False)
        self._open_button.pack(side="right")
        # "Neu" exakt so breit wie "Ordner oeffnen"
        self._new_button.set_min_width(int(self._open_button.cget("width")))

        self.panel = SettingsPanel(self, self.settings, on_hotkey_click, self.mode)
        self.panel.pack(fill="x", padx=14, pady=(10, 14))

    def _mode_changed(self, mode):
        self.settings["mode"] = mode
        self.settings.save()
        self.panel.set_mode(mode)

    def set_status(self, text, can_open_folder=False):
        self.status_var.set(text)
        self._open_button.set_enabled(can_open_folder)


# ========================================================================= Steuerung
class SnipApp:
    """Verbindet Fenster, Hotkeys, Bereichsauswahl, Screenshot und Videoaufnahme."""

    def __init__(self):
        WinTweaks.set_dpi_aware()
        self.settings = Settings()
        self.hotkeys = HotkeyManager()
        self.window = MainWindow(self.settings, on_new=self._on_new_clicked,
                                 on_open_folder=self._open_folder,
                                 on_hotkey_click=self._change_hotkey)
        self.selector = RegionSelector(self.window)
        self.session = None
        self.busy = False
        self.last_path = None
        self._state_before = "normal"
        self.window.protocol("WM_DELETE_WINDOW", self.shutdown)

    def run(self):
        self._start_hotkeys()
        self.window.after(50, self._poll)
        self.window.mainloop()

    # ---- Hotkeys und Befehle
    def _start_hotkeys(self):
        error = self.hotkeys.start(self.settings["hotkey_shot"], self.settings["hotkey_rec"])
        if error:
            self.window.set_status(error)

    def _poll(self):
        for command in self.hotkeys.drain():
            self.handle(command)
        self.window.after(50, self._poll)

    def _on_new_clicked(self, mode):
        # kurz warten, damit der Knopf losgelassen ist, bevor das Fenster verschwindet
        self.window.after(100, lambda: self.handle(mode))

    def handle(self, command):
        if self.session:
            if command == "rec":
                self.session.toggle()
            return  # waehrend einer Videositzung keine Screenshots
        if self.busy:
            return
        self.busy = True
        try:
            self._capture(command)
        except Exception as exc:
            self._restore_window(self._state_before)
            self._report(f"Fehler: {exc}")
        finally:
            self.busy = False

    def _capture(self, command):
        self._state_before = self.window.state()
        self._hide_window()
        box = self.selector.select()
        if not box:
            self._restore_window(self._state_before)
            return
        time.sleep(0.15)  # Overlay sicher ausgeblendet
        if command == "shot":
            try:
                encoder = ImageEncoder(self.settings["shot_format"],
                                       self.settings["shot_quality"])
                path = ScreenshotTaker(Path(self.settings["shot_dir"]), encoder).take(box)
            finally:
                self._restore_window(self._state_before)
            self._report(f"Gespeichert: {path.name}", path)
        else:
            self.session = RecordingSession(self.window, box, self.settings,
                                            self._state_before, self._on_session_finished)

    def _on_session_finished(self, session, path, error, warning=None):
        self.session = None
        self._restore_window(session.was_state)
        if error:
            self._report(error)
        elif path:
            text = f"Gespeichert: {path.name}"
            if warning:
                text += f"\nHinweis: {warning}"
            self._report(text, path)

    # ---- Fenster
    def _hide_window(self):
        if self.settings["hide_window"]:
            self.window.withdraw()
            self.window.update()
            time.sleep(0.2)

    def _restore_window(self, state):
        if not self.settings["hide_window"]:
            return
        if state == "normal":
            self.window.deiconify()
            self.window.lift()
        elif state == "iconic":
            self.window.iconify()

    def _report(self, text, path=None):
        self.last_path = path
        self.window.set_status(text, can_open_folder=path is not None)
        if self.window.state() != "normal":
            Toast.show(self.window, text)

    def _open_folder(self):
        if self.last_path is not None:
            try:
                os.startfile(str(self.last_path.parent))
            except (AttributeError, OSError):
                pass

    # ---- Hotkey aendern
    def _change_hotkey(self, key):
        self.hotkeys.stop()  # waehrend der Eingabe keine Hotkeys ausloesen
        combo = HotkeyDialog.ask(self.window)
        other = "hotkey_rec" if key == "hotkey_shot" else "hotkey_shot"
        if combo and combo == self.settings[other]:
            self.window.set_status("Diese Kombination ist schon vergeben.")
        elif combo:
            self.settings[key] = combo
            self.settings.save()
            self.window.panel.refresh_hotkeys()
        self._start_hotkeys()

    def shutdown(self):
        if self.session:
            if self.session.is_recording:
                self.session.finish()
            else:
                self.session.cancel()
        self.hotkeys.stop()
        self.window.destroy()


if __name__ == "__main__":
    SnipApp().run()
