#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
==============================================================================
  YDK Overlay Translator (v1.2.1) - Native Seamless Screen Overlay Translator
==============================================================================
  1. Translates English text displayed anywhere on screen into Japanese.
  2. Seamless In-Place Replacement ("元から日本語だった様な綺麗な見た目"):
     - Samples exact local background color (with vertical gradient awareness)
       and inpaints/erases ONLY the English glyphs without artificial borders.
     - Samples exact original foreground text color (white, black, gray, blue,
       accent colors) and detects font weight (Regular/Medium vs Bold).
     - Matches original English font pixel height 1:1 (with descender compensation
       and intelligent multi-line wrapping / width fitting).
     - Renders anti-aliased TrueType Japanese glyphs (Yu Gothic Medium/Bold)
       directly onto seamless PIL image patches.
  3. Snipping-Tool style Region (Lasso/Box) lock & Window Lock modes.
  4. Manual Shot & Smart Auto Watch modes with 3-Stage Token Minimization:
     - Stage 1: Perceptual Pixel Diff Gate (0 Token, skips unchanged frames)
     - Stage 2: Persistent Windows.Media.Ocr In-Memory Engine + SHA256 Line Cache (0 Token)
     - Stage 3: Micro-Batch Translation (Google Free 0-Token / PC2 Ollama 0-Token / Gemini Flash Min-Token)
  5. Instant Scroll-Clear & Zero-Errno22 In-Memory OCR Pipe:
     - Immediately clears old overlay on mouse-wheel, scroll keys, window move,
       or unpatched background movement (<75ms), then auto-retranslates on settle.
     - Streams PNG bytes over an in-memory Base64 pipe to WinRT MemoryStream
       (zero temporary disk files, zero WinRT StorageFile locks, zero Errno 22).
==============================================================================
"""

import argparse
import base64
import ctypes
from ctypes import wintypes
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import tkinter as tk
from tkinter import ttk
from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageTk, ImageFilter
import numpy as np

# Guard against invalid stdout/stderr file descriptors (-1/-2) under pythonw.exe (prevents Errno 22)
if sys.stdout is None or getattr(sys.stdout, "fileno", lambda: -1)() < 0:
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass
if sys.stderr is None or getattr(sys.stderr, "fileno", lambda: -1)() < 0:
    try:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    except Exception:
        pass

# ---------------------------------------------------------------------------
# 1. Windows DPI Awareness & Win32 Constants (1:1 Screen Coordinate Accuracy)
# ---------------------------------------------------------------------------
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
dwmapi = ctypes.windll.dwmapi

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Prevents overlay from appearing in screenshots!

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

APP_DIR = pathlib.Path(__file__).resolve().parent
LOCAL_DATA_DIR = pathlib.Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "YDK_Overlay_Translator"
try:
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    LOCAL_DATA_DIR = pathlib.Path(tempfile.gettempdir())

OCR_PS1_PATH = APP_DIR / "winrt_ocr_worker.ps1"
if not OCR_PS1_PATH.exists():
    OCR_PS1_PATH = LOCAL_DATA_DIR / "winrt_ocr_worker.ps1"

CACHE_PATH = LOCAL_DATA_DIR / "translation_cache.json"
LEGACY_CACHE_PATH = APP_DIR / "translation_cache.json"

FONTS_DIR = pathlib.Path(r"C:\Windows\Fonts")
FONT_REGULAR_CANDIDATES = [
    FONTS_DIR / "YuGothM.ttc",
    FONTS_DIR / "meiryo.ttc",
    FONTS_DIR / "YuGothR.ttc",
    FONTS_DIR / "msgothic.ttc",
]
FONT_BOLD_CANDIDATES = [
    FONTS_DIR / "YuGothB.ttc",
    FONTS_DIR / "meiryob.ttc",
    FONTS_DIR / "YuGothM.ttc",
]

_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont] = {}


def get_ja_font(px_size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Loads anti-aliased Windows Japanese TrueType font at exact pixel height."""
    px_size = max(10, min(72, int(px_size)))
    key = (bold, px_size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = FONT_BOLD_CANDIDATES if bold else FONT_REGULAR_CANDIDATES
    for p in candidates:
        if p.exists():
            try:
                f = ImageFont.truetype(str(p), px_size, index=0)
                _FONT_CACHE[key] = f
                return f
            except Exception:
                continue
    f = ImageFont.load_default()
    _FONT_CACHE[key] = f
    return f


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if vw <= 0 or vh <= 0:
        vw = user32.GetSystemMetrics(0)
        vh = user32.GetSystemMetrics(1)
    return vx, vy, vw, vh


def clamp_bbox_to_virtual_screen(bbox: tuple[int, int, int, int]) -> tuple[int, int, int, int] | None:
    """Clamps a screen bbox to the active virtual desktop and rejects minimized/tiny regions."""
    if not bbox or len(bbox) != 4:
        return None
    vx, vy, vw, vh = get_virtual_screen_rect()
    x1 = max(vx, int(bbox[0]))
    y1 = max(vy, int(bbox[1]))
    x2 = min(vx + vw, int(bbox[2]))
    y2 = min(vy + vh, int(bbox[3]))
    if (x2 - x1) < 20 or (y2 - y1) < 14:
        return None
    return (x1, y1, x2, y2)


def safe_grab_bbox(bbox: tuple[int, int, int, int]) -> Image.Image | None:
    """
    Safely captures a screen region after clamping to the virtual desktop.
    Retries once on transient GDI/DWM errors and never raises unhandled OSError/Errno 22.
    """
    cb = clamp_bbox_to_virtual_screen(bbox)
    if not cb:
        return None
    for attempt in range(2):
        try:
            return ImageGrab.grab(bbox=cb, all_screens=True)
        except Exception:
            if attempt == 0:
                time.sleep(0.02)
    return None


def set_window_click_through_and_exclude_capture(tk_win: tk.Wm, click_through: bool = True, exclude_capture: bool = True):
    """Applies Win32 WS_EX_TRANSPARENT (click-through) and WDA_EXCLUDEFROMCAPTURE (no self-capture flicker)."""
    tk_win.update_idletasks()
    parent = user32.GetParent(tk_win.winfo_id())
    hwnd = parent if parent else tk_win.winfo_id()

    ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ex_style |= WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
    if click_through:
        ex_style |= WS_EX_TRANSPARENT
    else:
        ex_style &= ~WS_EX_TRANSPARENT
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)

    if exclude_capture:
        try:
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
    return hwnd


def get_top_window_at_cursor() -> tuple[int, str, tuple[int, int, int, int]]:
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    hwnd = user32.WindowFromPoint(pt)
    if not hwnd:
        return 0, "", (0, 0, 0, 0)
    GA_ROOT = 2
    root_hwnd = user32.GetAncestor(hwnd, GA_ROOT)
    if root_hwnd:
        hwnd = root_hwnd

    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value.strip() or f"Window (0x{hwnd:X})"

    rect = wintypes.RECT()
    try:
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
    except Exception:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))

    return hwnd, title, (rect.left, rect.top, rect.right, rect.bottom)


def get_window_bbox(hwnd: int) -> tuple[int, int, int, int] | None:
    if not hwnd or not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
        return None
    rect = wintypes.RECT()
    try:
        if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
    except Exception:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return clamp_bbox_to_virtual_screen((rect.left, rect.top, rect.right, rect.bottom))



# ---------------------------------------------------------------------------
# 2. Persistent Local WinRT OCR Engine + English OCR Sanitizer (0 Tokens)
# ---------------------------------------------------------------------------
def clean_ocr_english_text(raw: str) -> str:
    """
    Repairs common OCR artifacts when recognizing English text on Windows
    (such as '0 「' -> 'or', 'f0 「' -> 'for', 't0'/'tO' -> 'to') and filters noise.
    """
    if not raw:
        return ""
    text = raw.strip()
    text = re.sub(r"([A-Za-z0oO])\s*[\u300c\u30ec\uff9a](?=\s|$|[.,!?;:])", r"\1r", text)
    text = re.sub(r"\b([A-Za-z]*)[0O]([a-z]+)\b", lambda m: m.group(1) + "o" + m.group(2), text)
    text = re.sub(r"\b([a-z]+)[0O]\b", lambda m: m.group(1) + "o", text)
    text = re.sub(r"\b0([a-z]+)\b", lambda m: "o" + m.group(1), text)
    text = re.sub(r"(?<=[a-z])1(?=[a-z])", "l", text)
    ascii_letters = len(re.findall(r"[A-Za-z]", text))
    jp_chars = len(re.findall(r"[\u3000-\u30ff\u4e00-\u9fff\uff66-\uff9f]", text))
    if ascii_letters >= 4 and jp_chars > 0 and (ascii_letters / max(1, ascii_letters + jp_chars)) > 0.72:
        text = re.sub(r"[\u3000-\u30ff\u4e00-\u9fff\uff66-\uff9f]+", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def is_translatable_english(text: str) -> bool:
    if not text or len(text) < 2:
        return False
    ascii_words = re.findall(r"[A-Za-z]{2,}", text)
    if not ascii_words:
        return False
    ascii_count = sum(len(w) for w in ascii_words)
    jp_count = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", text))
    if jp_count > ascii_count:
        return False
    return True


def estimate_true_font_px(text: str, bbox_h: int) -> int:
    """
    Calculates the exact TrueType pixel size that matches the visual glyph height
    of the original English text.
    - If the English text contains descenders (g, j, p, q, y), bbox_h spans cap-to-descender (~0.95x em).
    - If the English text has no descenders, bbox_h spans cap-height only (~0.76x em), so we scale up
      slightly so Japanese glyphs match the English cap-height visually.
    """
    has_descender = bool(re.search(r"[gjpqy(),;Q]", text))
    if has_descender:
        return max(10, int(round(bbox_h * 1.02)))
    return max(10, int(round(bbox_h * 1.18)))


def merge_nearby_ocr_lines(lines: list[dict], merge_paragraphs: bool = False) -> list[dict]:
    """
    Cleans OCR lines and preserves `orig_line_h` and `orig_font_px` of the original single line
    so that even when lines are merged into a paragraph, the font size matches the original text!
    """
    cleaned = []
    for item in lines:
        txt = clean_ocr_english_text(item.get("text", ""))
        if not is_translatable_english(txt):
            continue
        bh = max(11, int(item["h"]))
        font_px = estimate_true_font_px(txt, bh)
        cleaned.append({
            "text": txt,
            "x": int(item["x"]),
            "y": int(item["y"]),
            "w": max(18, int(item["w"])),
            "h": bh,
            "orig_line_h": bh,
            "orig_font_px": font_px,
            "line_count": 1,
        })

    if not cleaned or not merge_paragraphs:
        return cleaned

    cleaned.sort(key=lambda r: (r["y"], r["x"]))
    merged = [cleaned[0].copy()]
    for cur in cleaned[1:]:
        prev = merged[-1]
        vertical_gap = cur["y"] - (prev["y"] + prev["h"])
        same_column = abs(cur["x"] - prev["x"]) < max(36, prev["orig_line_h"] * 1.8)
        similar_font_size = abs(cur["orig_font_px"] - prev["orig_font_px"]) <= 4
        not_sentence_end = not prev["text"].rstrip().endswith((".", "!", "?", ":"))
        if (
            0 <= vertical_gap <= max(10, int(prev["orig_line_h"] * 0.65))
            and same_column
            and similar_font_size
            and not_sentence_end
        ):
            prev["text"] = f"{prev['text']} {cur['text']}"
            right = max(prev["x"] + prev["w"], cur["x"] + cur["w"])
            bottom = max(prev["y"] + prev["h"], cur["y"] + cur["h"])
            prev["x"] = min(prev["x"], cur["x"])
            prev["y"] = min(prev["y"], cur["y"])
            prev["w"] = right - prev["x"]
            prev["h"] = bottom - prev["y"]
            prev["line_count"] += 1
        else:
            merged.append(cur.copy())
    return merged


WINRT_OCR_WORKER_PS1_SOURCE = r'''# YDK Overlay Translator - Persistent Windows.Media.Ocr Worker (v1.2.2)
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$langEn = New-Object Windows.Globalization.Language("en-US")
if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($langEn)) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langEn)
    $langUsed = "en-US"
} else {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    $langUsed = $engine.RecognizerLanguage.LanguageTag
}

Write-Output ("READY:" + $langUsed)

while ($true) {
    $lineIn = [Console]::In.ReadLine()
    if ($null -eq $lineIn -or $lineIn -eq "EXIT") {
        break
    }
    $lineIn = $lineIn.Trim()
    if ($lineIn.Length -eq 0) {
        Write-Output "[]"
        continue
    }

    $memStream = $null
    $rtStream = $null
    $bitmap = $null
    try {
        [byte[]]$bytes = $null
        if ($lineIn.StartsWith("B64:")) {
            $bytes = [System.Convert]::FromBase64String($lineIn.Substring(4))
        } else {
            if (-not (Test-Path -LiteralPath $lineIn)) {
                Write-Output "[]"
                continue
            }
            $bytes = [System.IO.File]::ReadAllBytes($lineIn)
        }

        $memStream = New-Object System.IO.MemoryStream(,$bytes)
        $rtStream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream([System.IO.Stream]$memStream)
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($rtStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

        $linesOut = @()
        foreach ($line in $result.Lines) {
            $words = @($line.Words)
            if ($words.Count -eq 0) { continue }
            $minX = 999999.0
            $minY = 999999.0
            $maxR = 0.0
            $maxB = 0.0
            $wordList = @()
            foreach ($w in $words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxR) { $maxR = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxB) { $maxB = $r.Y + $r.Height }
                $wordList += $w.Text
            }
            $linesOut += [PSCustomObject]@{
                text = ($wordList -join " ")
                x    = [int][Math]::Round($minX)
                y    = [int][Math]::Round($minY)
                w    = [int][Math]::Round($maxR - $minX)
                h    = [int][Math]::Round($maxB - $minY)
            }
        }
        if ($linesOut.Count -eq 0) {
            Write-Output "[]"
        } else {
            $json = ConvertTo-Json -InputObject @($linesOut) -Compress
            if (-not $json.StartsWith("[")) {
                $json = "[" + $json + "]"
            }
            Write-Output $json
        }
    } catch {
        Write-Output "[]"
    } finally {
        if ($null -ne $bitmap) {
            try { $bitmap.Dispose() } catch {}
        }
        if ($null -ne $rtStream) {
            try { $rtStream.Dispose() } catch {}
        }
        if ($null -ne $memStream) {
            try { $memStream.Dispose() } catch {}
        }
    }
}
'''


class PersistentWinRtOcr:
    """
    Manages a persistent background PowerShell WinRT OCR worker for ~20ms zero-token OCR.
    Streams PNG images directly in memory via Base64 ("B64:<data>") into a .NET MemoryStream
    so ZERO temporary files or WinRT StorageFile file locks are ever created (eliminates Errno 22).
    """

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.lang = "unknown"
        self._start_worker()

    def _ensure_ps1_script(self) -> pathlib.Path:
        local_ps1 = LOCAL_DATA_DIR / "winrt_ocr_worker.ps1"
        try:
            if not local_ps1.exists() or local_ps1.read_text(encoding="utf-8", errors="ignore") != WINRT_OCR_WORKER_PS1_SOURCE:
                local_ps1.write_text(WINRT_OCR_WORKER_PS1_SOURCE, encoding="utf-8")
            return local_ps1
        except Exception:
            return OCR_PS1_PATH

    def _start_worker(self):
        ps1_path = self._ensure_ps1_script()
        if not ps1_path.exists():
            return
        try:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            self.proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                startupinfo=startupinfo,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            ready_line = self.proc.stdout.readline().strip()
            if ready_line.startswith("READY:"):
                self.lang = ready_line.split(":", 1)[1]
        except Exception:
            self.proc = None

    def recognize_pil_image(self, img: Image.Image, upscale_small: bool = True) -> list[dict]:
        if img is None or img.width < 8 or img.height < 8:
            return []
        with self.lock:
            try:
                scale = 1.0
                work_img = img.convert("RGB")
                if upscale_small and (work_img.width < 1400 and work_img.height < 900):
                    scale = 2.0
                    work_img = work_img.resize(
                        (int(work_img.width * scale), int(work_img.height * scale)),
                        Image.Resampling.LANCZOS,
                    )

                # Encode PNG completely in memory (zero disk writes, zero file locks, zero Errno 22!)
                buf = io.BytesIO()
                work_img.save(buf, format="PNG", compress_level=1)
                b64_payload = "B64:" + base64.b64encode(buf.getvalue()).decode("ascii") + "\n"
            except Exception:
                return []

            for attempt in range(2):
                if self.proc is None or self.proc.poll() is not None:
                    self._start_worker()
                if self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
                    return []
                try:
                    self.proc.stdin.write(b64_payload)
                    self.proc.stdin.flush()
                    raw_json = self.proc.stdout.readline().strip()
                    if not raw_json:
                        if attempt == 0:
                            self._kill_proc_unlocked()
                            continue
                        return []
                    items = json.loads(raw_json)
                    if isinstance(items, dict):
                        items = [items]
                    results = []
                    for it in items:
                        results.append({
                            "text": it.get("text", ""),
                            "x": int(round(it.get("x", 0) / scale)),
                            "y": int(round(it.get("y", 0) / scale)),
                            "w": int(round(it.get("w", 20) / scale)),
                            "h": int(round(it.get("h", 16) / scale)),
                        })
                    return results
                except Exception:
                    self._kill_proc_unlocked()
                    if attempt == 1:
                        return []
            return []

    def _kill_proc_unlocked(self):
        if self.proc is not None:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None

    def close(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:
                    if self.proc.stdin:
                        self.proc.stdin.write("EXIT\n")
                        self.proc.stdin.flush()
                    self.proc.terminate()
                except Exception:
                    pass
            self.proc = None



# ---------------------------------------------------------------------------
# 3. Seamless In-Place Visual Inpainter & Native Typography Renderer
# ---------------------------------------------------------------------------
def sample_style_and_inpaint_patch(
    full_img: Image.Image,
    bx: int,
    by: int,
    bw: int,
    bh: int,
    orig_font_px: int,
    line_count: int,
    ja_text: str,
) -> tuple[Image.Image, int, int]:
    """
    Creates a seamless, native-looking image patch for `ja_text` that:
      1. Samples the exact background color (row-by-row to preserve vertical button/header gradients)
         and erases ONLY the original English text without any border or box artifact.
      2. Samples the exact foreground text color (`fg_rgb`) and font weight (`bold` vs `regular`)
         from the original English letter pixels.
      3. Matches the original English font size (`orig_font_px`), auto-wrapping or gently adjusting
         width so the translated Japanese looks 100% like native Japanese UI/document text.
    Returns (patch_pil_image, patch_x, patch_y).
    """
    img_w, img_h = full_img.size

    # Determine how much horizontal breathing room exists to the right on the same background
    pad_l, pad_t, pad_b = 3, 2, 2
    pad_r = 4

    x0 = max(0, bx - pad_l)
    y0 = max(0, by - pad_t)
    x1 = min(img_w, bx + bw + pad_r)
    y1 = min(img_h, by + bh + pad_b)

    orig_crop = full_img.crop((x0, y0, x1, y1)).convert("RGB")
    arr = np.asarray(orig_crop, dtype=np.float32)
    ph, pw, _ = arr.shape

    # 1. Sample background color from outer perimeter ring of the bounding box
    top_edge = arr[0:min(2, ph), :, :].reshape(-1, 3)
    bot_edge = arr[max(0, ph - 2):ph, :, :].reshape(-1, 3)
    left_edge = arr[:, 0:min(2, pw), :].reshape(-1, 3)
    right_edge = arr[:, max(0, pw - 2):pw, :].reshape(-1, 3)
    perimeter = np.vstack([top_edge, bot_edge, left_edge, right_edge])

    bg_median = np.median(perimeter, axis=0)  # (R, G, B)

    # Row-by-row background profile (preserves vertical gradients on buttons/headers!)
    row_bg = np.zeros((ph, 3), dtype=np.float32)
    for r in range(ph):
        row_border_pixels = np.vstack([
            arr[r, 0:min(3, pw), :],
            arr[r, max(0, pw - 3):pw, :],
        ])
        row_med = np.median(row_border_pixels, axis=0)
        # If row border is contaminated by text, blend with global perimeter median
        if np.linalg.norm(row_med - bg_median) > 38:
            row_bg[r] = bg_median
        else:
            row_bg[r] = 0.65 * row_med + 0.35 * bg_median

    # 2. Sample original foreground (English glyph ink) color & stroke density
    diff_map = np.linalg.norm(arr - row_bg[:, None, :], axis=2)  # (ph, pw)
    max_diff = float(np.max(diff_map)) if diff_map.size > 0 else 0.0

    if max_diff > 20.0:
        ink_threshold = max(18.0, np.percentile(diff_map, 86))
        ink_mask = diff_map >= ink_threshold
        ink_pixels = arr[ink_mask]
        fg_rgb_float = np.median(ink_pixels, axis=0)

        # Compensate for anti-aliasing washout so rendered text has 100% original crispness
        vec = fg_rgb_float - bg_median
        dist_fg = float(np.linalg.norm(vec))
        if 0 < dist_fg < 160:
            boosted = bg_median + vec * min(1.28, 175.0 / max(dist_fg, 1.0))
            fg_rgb_float = np.clip(boosted, 0, 255)
        fg_rgb = tuple(int(round(c)) for c in fg_rgb_float)

        # Estimate if original font was bold based on ink fill ratio
        strong_ink_ratio = float(np.mean(diff_map > (max_diff * 0.48)))
        is_bold = strong_ink_ratio > 0.23 or orig_font_px >= 21
    else:
        # Fallback high-contrast color based on background luminance
        lum = 0.299 * bg_median[0] + 0.587 * bg_median[1] + 0.114 * bg_median[2]
        fg_rgb = (24, 24, 27) if lum > 128 else (248, 250, 252)
        is_bold = False

    # 3. Calculate exact Japanese font size & check if slight right-side expansion is needed
    target_px = max(10, int(orig_font_px))
    font = get_ja_font(target_px, bold=is_bold)

    # Measure single-line vs wrapped layout
    available_w = bw
    # Check if there is uniform background to the right of `x1` in `full_img` (up to +35% width)
    extra_right_px = 0
    max_extra = min(img_w - x1, max(40, int(bw * 0.35)))
    if line_count == 1 and max_extra > 8:
        probe_strip = np.asarray(full_img.crop((x1, y0, x1 + max_extra, y1)).convert("RGB"), dtype=np.float32)
        col_diffs = np.max(np.linalg.norm(probe_strip - bg_median[None, None, :], axis=2), axis=0)
        for col_idx, cd in enumerate(col_diffs):
            if cd < 22.0:
                extra_right_px = col_idx + 1
            else:
                break

    usable_w = bw + extra_right_px

    if line_count == 1:
        # Single-line original text: keep it on a single line and match original height!
        tb = font.getbbox(ja_text)
        text_w = tb[2] - tb[0]
        # If Japanese translation is still slightly wider than usable_w, gently step down font size (down to 82% min)
        min_allowed_px = max(10, int(round(target_px * 0.82)))
        cur_px = target_px
        while text_w > usable_w and cur_px > min_allowed_px:
            cur_px -= 1
            font = get_ja_font(cur_px, bold=is_bold)
            tb = font.getbbox(ja_text)
            text_w = tb[2] - tb[0]

        # If we used extra right space, extend x1 cleanly
        needed_extra = max(0, min(extra_right_px, text_w - bw + 6))
        if needed_extra > 0:
            x1 = min(img_w, x1 + needed_extra)
            orig_crop = full_img.crop((x0, y0, x1, y1)).convert("RGB")
            arr = np.asarray(orig_crop, dtype=np.float32)
            ph, pw, _ = arr.shape
            diff_map = np.linalg.norm(arr - row_bg[:, None, :], axis=2)

        lines_to_draw = [ja_text]
    else:
        # Multi-line paragraph: wrap Japanese text cleanly to `usable_w` at `target_px`
        lines_to_draw = wrap_ja_text_to_width(ja_text, font, usable_w)
        # If wrapped line count exceeds original line_count + 1, slightly tighten font size by 1-2px
        if len(lines_to_draw) > line_count and target_px > 12:
            font = get_ja_font(max(11, target_px - 2), bold=is_bold)
            lines_to_draw = wrap_ja_text_to_width(ja_text, font, usable_w)

    # 4. Inpaint (Erase) original English glyphs smoothly using row-by-row background
    inpainted = arr.copy()
    # Replace all pixels inside the glyph area with smooth row_bg, keeping a 1px feathered outer edge
    for r in range(ph):
        inpainted[r, :, :] = row_bg[r]

    # Feather the 1px outer boundary with original pixels so there is zero rectangular seam
    if ph >= 4 and pw >= 4:
        inpainted[0, :, :] = 0.5 * arr[0, :, :] + 0.5 * row_bg[0]
        inpainted[-1, :, :] = 0.5 * arr[-1, :, :] + 0.5 * row_bg[-1]
        inpainted[:, 0, :] = 0.5 * arr[:, 0, :] + 0.5 * row_bg
        inpainted[:, -1, :] = 0.5 * arr[:, -1, :] + 0.5 * row_bg

    patch_img = Image.fromarray(np.clip(inpainted, 0, 255).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(patch_img)

    # 5. Draw anti-aliased Japanese text aligned with the original English vertical center/baseline
    if len(lines_to_draw) == 1:
        line_str = lines_to_draw[0]
        tb = font.getbbox(line_str)
        glyph_h = tb[3] - tb[1]
        # Vertically center the glyph inside the patch so cap-height & baseline match original text
        draw_y = ((ph - glyph_h) // 2) - tb[1]
        draw_x = pad_l
        draw.text((draw_x, draw_y), line_str, font=font, fill=fg_rgb)
    else:
        line_step = max(13, int(round(ph / max(1, len(lines_to_draw)))))
        cur_y = pad_t
        for line_str in lines_to_draw:
            tb = font.getbbox(line_str)
            draw.text((pad_l, cur_y - tb[1]), line_str, font=font, fill=fg_rgb)
            cur_y += line_step

    return patch_img, x0, y0


def wrap_ja_text_to_width(text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    """Wraps Japanese text cleanly by pixel width without breaking punctuation."""
    if not text:
        return []
    lines = []
    current = ""
    for ch in text:
        cand = current + ch
        tb = font.getbbox(cand)
        if (tb[2] - tb[0]) <= max_w or not current:
            current = cand
        else:
            # Keep closing punctuation attached to current line
            if ch in "。、．，）】」』！？":
                current = cand
                lines.append(current)
                current = ""
            else:
                lines.append(current)
                current = ch
    if current:
        lines.append(current)
    return lines


# ---------------------------------------------------------------------------
# 4. Token-Minimized Translation Pipeline (Cache + 3 Selectable Engines)
# ---------------------------------------------------------------------------
class TokenMinimizedTranslator:
    def __init__(self):
        self.cache: dict[str, str] = {}
        self.stats = {
            "cache_hits": 0,
            "api_batches": 0,
            "lines_translated": 0,
            "tokens_used": 0,
            "frames_skipped_by_diff": 0,
        }
        self._load_cache()

    def _load_cache(self):
        for p in (CACHE_PATH, LEGACY_CACHE_PATH):
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        self.cache.update(data)
                except Exception:
                    pass

    def save_cache(self):
        try:
            if len(self.cache) > 5000:
                keys = list(self.cache.keys())[-5000:]
                self.cache = {k: self.cache[k] for k in keys}
            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = CACHE_PATH.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, CACHE_PATH)
        except Exception:
            pass

    @staticmethod
    def _norm_key(text: str) -> str:
        norm = re.sub(r"\s+", " ", text.strip().lower())
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]

    def translate_lines(self, lines: list[dict], engine: str = "google_free") -> list[dict]:
        if not lines:
            return []

        uncached_texts: list[str] = []
        uncached_keys: list[str] = []
        key_to_text: dict[str, str] = {}

        for item in lines:
            k = self._norm_key(item["text"])
            item["_key"] = k
            if k in self.cache:
                item["ja"] = self.cache[k]
                self.stats["cache_hits"] += 1
            else:
                if k not in key_to_text:
                    key_to_text[k] = item["text"]
                    uncached_keys.append(k)
                    uncached_texts.append(item["text"])

        if uncached_texts:
            self.stats["api_batches"] += 1
            self.stats["lines_translated"] += len(uncached_texts)

            if engine == "pc2_ollama":
                translated_list, tokens = self._batch_translate_ollama(uncached_texts)
            elif engine == "gemini_min":
                translated_list, tokens = self._batch_translate_gemini_min_tokens(uncached_texts)
            else:
                translated_list, tokens = self._batch_translate_google_free(uncached_texts)

            self.stats["tokens_used"] += tokens
            for k, ja_txt in zip(uncached_keys, translated_list):
                if ja_txt:
                    self.cache[k] = ja_txt
            self.save_cache()

        for item in lines:
            item["ja"] = self.cache.get(item["_key"], item["text"])
        return lines

    def _batch_translate_google_free(self, texts: list[str]) -> tuple[list[str], int]:
        sep = "\n ||| \n"
        joined = sep.join(texts)
        url = (
            "https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=ja&dt=t&q="
            + urllib.parse.quote(joined)
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            full_ja = "".join(part[0] for part in data[0] if part and part[0])
            parts = [p.strip() for p in re.split(r"\s*\|\|\|\s*", full_ja)]
            if len(parts) == len(texts):
                return parts, 0
            out = []
            for t in texts:
                u = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=ja&dt=t&q=" + urllib.parse.quote(t)
                r = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                d = json.loads(urllib.request.urlopen(r, timeout=4).read().decode("utf-8"))
                out.append("".join(p[0] for p in d[0] if p and p[0]).strip())
            return out, 0
        except Exception:
            return texts, 0

    def _batch_translate_ollama(self, texts: list[str]) -> tuple[list[str], int]:
        prompt = (
            "Translate the following JSON array of English UI/document strings into concise, natural Japanese. "
            "Return ONLY a valid JSON array of strings of the exact same length.\n"
            + json.dumps(texts, ensure_ascii=False)
        )
        payload = json.dumps({
            "model": "qwen3.5:4b",
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.1},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(
                "http://192.168.1.9:11434/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            raw = res.get("response", "").strip()
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for v in parsed.values():
                    if isinstance(v, list) and len(v) == len(texts):
                        return [str(x) for x in v], 0
            if isinstance(parsed, list) and len(parsed) == len(texts):
                return [str(x) for x in parsed], 0
        except Exception:
            pass
        return self._batch_translate_google_free(texts)

    def _batch_translate_gemini_min_tokens(self, texts: list[str]) -> tuple[list[str], int]:
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            return self._batch_translate_google_free(texts)
        prompt = "EN to JA JSON array only:\n" + json.dumps(texts, ensure_ascii=False)
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            usage = data.get("usageMetadata", {}).get("totalTokenCount", 0)
            cand_text = data["candidates"][0]["content"]["parts"][0]["text"]
            arr = json.loads(cand_text)
            if isinstance(arr, list) and len(arr) == len(texts):
                return [str(x) for x in arr], int(usage)
        except Exception:
            pass
        return self._batch_translate_google_free(texts)


# ---------------------------------------------------------------------------
# 5. Perceptual Image Diff Gate & Global Scroll/Motion Detector (v1.2)
# ---------------------------------------------------------------------------
class GlobalScrollWheelWatcher:
    """
    Lightweight Win32 Low-Level Mouse Hook (WH_MOUSE_LL = 14) + Async Key state
    detector that spots mouse-wheel scrolling and keyboard scrolling in < 10ms
    with zero CPU overhead.
    """

    WH_MOUSE_LL = 14
    WM_MOUSEWHEEL = 0x020A
    WM_MOUSEHWHEEL = 0x020E
    WM_QUIT = 0x0012

    SCROLL_VKS = (
        0x21,  # VK_PRIOR (PageUp)
        0x22,  # VK_NEXT  (PageDown)
        0x23,  # VK_END
        0x24,  # VK_HOME
        0x26,  # VK_UP
        0x28,  # VK_DOWN
        0x20,  # VK_SPACE
    )

    def __init__(self):
        self.last_wheel_ts: float = 0.0
        self.wheel_seq: int = 0
        self._hook_id = None
        self._thread_id: int = 0
        self._running = True
        self._proc_ref = None
        self._thread = threading.Thread(target=self._hook_loop, daemon=True)
        self._thread.start()

    def _hook_loop(self):
        try:
            HOOKPROC = ctypes.WINFUNCTYPE(
                ctypes.c_int64, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            )
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD
            ]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [
                ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            ]
            user32.CallNextHookEx.restype = ctypes.c_int64
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL

            def _ll_mouse_cb(nCode, wParam, lParam):
                if nCode >= 0 and wParam in (self.WM_MOUSEWHEEL, self.WM_MOUSEHWHEEL):
                    self.last_wheel_ts = time.perf_counter()
                    self.wheel_seq += 1
                return user32.CallNextHookEx(self._hook_id, nCode, wParam, lParam)

            self._proc_ref = HOOKPROC(_ll_mouse_cb)
            self._thread_id = kernel32.GetCurrentThreadId()
            self._hook_id = user32.SetWindowsHookExW(
                self.WH_MOUSE_LL, self._proc_ref, None, 0
            )
            msg = wintypes.MSG()
            while self._running and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
        finally:
            if self._hook_id:
                try:
                    user32.UnhookWindowsHookEx(self._hook_id)
                except Exception:
                    pass
                self._hook_id = None

    def is_scroll_key_pressed(self) -> bool:
        try:
            for vk in self.SCROLL_VKS:
                if user32.GetAsyncKeyState(vk) & 0x8000:
                    return True
        except Exception:
            pass
        return False

    def close(self):
        self._running = False
        if self._thread_id:
            try:
                user32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0)
            except Exception:
                pass


class FrameDiffGate:
    """
    Multi-scale perceptual diff detector:
    - Computes both global 96x96 MAD and local 8x8 grid max-block MAD so even partial
      sub-pane scrolling or a few lines moving on a uniform background are detected.
    - Supports masked diffing over unpatched background regions so screen movement is
      detected even while an overlay is visible.
    """

    def __init__(self, threshold: float = 0.75, block_threshold: float = 1.85):
        self.threshold = threshold
        self.block_threshold = block_threshold
        self.last_thumb: np.ndarray | None = None

    def reset(self):
        self.last_thumb = None

    @staticmethod
    def _to_thumb(img: Image.Image, size: tuple[int, int] = (96, 96)) -> np.ndarray:
        gray = img.convert("L").resize(size, Image.Resampling.BILINEAR)
        return np.asarray(gray, dtype=np.float32)

    @classmethod
    def compute_multiscale_diff(cls, img_a: Image.Image | np.ndarray, img_b: Image.Image | np.ndarray) -> tuple[float, float]:
        arr_a = cls._to_thumb(img_a) if isinstance(img_a, Image.Image) else img_a
        arr_b = cls._to_thumb(img_b) if isinstance(img_b, Image.Image) else img_b
        diff = np.abs(arr_a - arr_b)
        global_mad = float(np.mean(diff))
        # Reshape 96x96 into 8x8 blocks of 12x12 pixels
        blocks = diff.reshape(8, 12, 8, 12).mean(axis=(1, 3))
        max_block_mad = float(np.max(blocks))
        return global_mad, max_block_mad

    def has_changed(self, img: Image.Image) -> tuple[bool, float]:
        arr = self._to_thumb(img)
        if self.last_thumb is None:
            self.last_thumb = arr
            return True, 999.0
        global_mad, max_block_mad = self.compute_multiscale_diff(self.last_thumb, arr)
        effective_score = max(global_mad, max_block_mad * 0.45)
        if global_mad >= self.threshold or max_block_mad >= self.block_threshold:
            self.last_thumb = arr
            return True, effective_score
        return False, effective_score

    @staticmethod
    def has_unpatched_region_scrolled(
        baseline_img: Image.Image,
        live_img: Image.Image,
        patch_rects: list[tuple[int, int, int, int]],
        global_thresh: float = 0.70,
        block_thresh: float = 1.90,
    ) -> tuple[bool, float]:
        """
        Compares `baseline_img` and `live_img` strictly outside `patch_rects` (and across
        an 8x8 grid of unpatched pixels) so that scrolling is accurately detected even
        if the overlay patches themselves are present or excluded.
        """
        if baseline_img.size != live_img.size:
            return True, 999.0
        w, h = baseline_img.size
        tw, th = 96, 96
        base_arr = np.asarray(baseline_img.convert("L").resize((tw, th), Image.Resampling.BILINEAR), dtype=np.float32)
        live_arr = np.asarray(live_img.convert("L").resize((tw, th), Image.Resampling.BILINEAR), dtype=np.float32)

        mask = np.ones((th, tw), dtype=bool)
        sx = tw / max(1.0, float(w))
        sy = th / max(1.0, float(h))
        for (px, py, pw, ph) in patch_rects:
            x1 = max(0, int(px * sx) - 1)
            y1 = max(0, int(py * sy) - 1)
            x2 = min(tw, int((px + pw) * sx) + 2)
            y2 = min(th, int((py + ph) * sy) + 2)
            mask[y1:y2, x1:x2] = False

        diff = np.abs(base_arr - live_arr)
        unpatched_pixels = diff[mask]
        if unpatched_pixels.size < 64:
            # Almost entire region was covered by patches; use full diff
            unpatched_pixels = diff.ravel()

        global_mad = float(np.mean(unpatched_pixels))

        # Local 8x8 block check on unpatched pixels
        max_block = 0.0
        for by in range(8):
            for bx in range(8):
                sub_m = mask[by * 12:(by + 1) * 12, bx * 12:(bx + 1) * 12]
                if np.count_nonzero(sub_m) >= 16:
                    sub_d = diff[by * 12:(by + 1) * 12, bx * 12:(bx + 1) * 12][sub_m]
                    bm = float(np.mean(sub_d))
                    if bm > max_block:
                        max_block = bm

        scrolled = (global_mad >= global_thresh) or (max_block >= block_thresh)
        return scrolled, max(global_mad, max_block)


# ---------------------------------------------------------------------------
# 6. Seamless Click-Through Overlay Window (Native In-Place Japanese Replacement)
# ---------------------------------------------------------------------------
class FloatingOverlayWindow:
    """
    Transparent, click-through, topmost overlay window that places seamless
    inpainted PIL image patches directly over each English text block so the
    screen looks as if it were originally rendered in Japanese.
    """

    TRANSPARENT_KEY = "#010203"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", self.TRANSPARENT_KEY)
        self.win.configure(bg=self.TRANSPARENT_KEY)

        self.canvas = tk.Canvas(
            self.win,
            bg=self.TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.hwnd = 0
        self.visible = False
        self.show_border = False  # Default False for 100% native look ("元から日本語だった様な見た目")
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self.last_patch_rects: list[tuple[int, int, int, int]] = []

    def setup_win32_flags(self):
        self.hwnd = set_window_click_through_and_exclude_capture(
            self.win, click_through=True, exclude_capture=True
        )

    def clear_and_hide(self):
        """
        Immediately erases all translated overlay patches and withdraws the window
        so old translations NEVER remain on screen during scrolling or screen capture.
        """
        try:
            self.canvas.delete("all")
        except Exception:
            pass
        self._photo_refs.clear()
        self.last_patch_rects.clear()
        if self.visible:
            self.win.withdraw()
            self.visible = False
            try:
                self.win.update_idletasks()
            except Exception:
                pass

    def hide(self):
        self.clear_and_hide()

    def render_seamless_translations(
        self,
        bbox: tuple[int, int, int, int],
        captured_img: Image.Image,
        items: list[dict],
    ):
        x1, y1, x2, y2 = bbox
        w = max(20, x2 - x1)
        h = max(20, y2 - y1)

        self.canvas.delete("all")
        self._photo_refs.clear()
        self.last_patch_rects.clear()

        if not items:
            self.clear_and_hide()
            return

        self.win.geometry(f"{w}x{h}+{x1}+{y1}")
        if not self.visible:
            self.win.deiconify()
            self.visible = True
            self.setup_win32_flags()
        else:
            self.win.attributes("-topmost", True)

        if self.show_border:
            self.canvas.create_rectangle(
                1, 1, w - 2, h - 2,
                outline="#10b981",
                width=1,
                dash=(4, 4),
            )

        for item in items:
            ja_text = item.get("ja", "").strip()
            if not ja_text:
                continue
            bx = max(0, int(item["x"]))
            by = max(0, int(item["y"]))
            bw = max(18, int(item["w"]))
            bh = max(11, int(item["h"]))
            orig_font_px = int(item.get("orig_font_px", estimate_true_font_px(item.get("text", ""), bh)))
            line_count = int(item.get("line_count", 1))

            patch_pil, px, py = sample_style_and_inpaint_patch(
                captured_img, bx, by, bw, bh, orig_font_px, line_count, ja_text
            )
            photo = ImageTk.PhotoImage(patch_pil)
            self._photo_refs.append(photo)
            self.canvas.create_image(px, py, image=photo, anchor="nw")
            self.last_patch_rects.append((px, py, patch_pil.width, patch_pil.height))

        try:
            self.win.update_idletasks()
        except Exception:
            pass


def compose_full_seamless_preview(captured_img: Image.Image, items: list[dict]) -> Image.Image:
    """
    Composites all inpainted Japanese patches directly onto a copy of `captured_img`
    (used for deterministic visual verification & self-test preview generation).
    """
    out = captured_img.convert("RGB").copy()
    for item in items:
        ja_text = item.get("ja", "").strip()
        if not ja_text:
            continue
        bx = max(0, int(item["x"]))
        by = max(0, int(item["y"]))
        bw = max(18, int(item["w"]))
        bh = max(11, int(item["h"]))
        orig_font_px = int(item.get("orig_font_px", estimate_true_font_px(item.get("text", ""), bh)))
        line_count = int(item.get("line_count", 1))
        patch_pil, px, py = sample_style_and_inpaint_patch(
            captured_img, bx, by, bw, bh, orig_font_px, line_count, ja_text
        )
        out.paste(patch_pil, (px, py))
    return out


# ---------------------------------------------------------------------------
# 7. Snipping-Tool Style Region Selector & Interactive Window Picker
# ---------------------------------------------------------------------------
class RegionSnipSelector:
    def __init__(self, root: tk.Tk, on_selected):
        self.root = root
        self.on_selected = on_selected
        vx, vy, vw, vh = get_virtual_screen_rect()
        self.vx, self.vy = vx, vy

        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.30)
        self.top.configure(bg="#020617", cursor="crosshair")
        self.top.geometry(f"{vw}x{vh}+{vx}+{vy}")

        self.canvas = tk.Canvas(self.top, bg="#020617", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.create_text(
            vw // 2, 60,
            text="🎯 翻訳したい範囲をドラッグして囲んでください（ESCキーでキャンセル）",
            fill="#38bdf8",
            font=("Meiryo UI", 16, "bold"),
        )

        self.start_x = 0
        self.start_y = 0
        self.rect_id = None
        self.label_id = None

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.top.bind("<Escape>", lambda e: self.top.destroy())
        self.top.focus_force()

    def _on_press(self, event):
        self.start_x = event.x
        self.start_y = event.y
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        if self.label_id:
            self.canvas.delete(self.label_id)
        self.rect_id = self.canvas.create_rectangle(
            self.start_x, self.start_y, self.start_x, self.start_y,
            outline="#10b981", width=2, fill="#0f172a"
        )

    def _on_drag(self, event):
        if not self.rect_id:
            return
        self.canvas.coords(self.rect_id, self.start_x, self.start_y, event.x, event.y)
        w = abs(event.x - self.start_x)
        h = abs(event.y - self.start_y)
        if self.label_id:
            self.canvas.delete(self.label_id)
        self.label_id = self.canvas.create_text(
            min(self.start_x, event.x) + 8,
            max(16, min(self.start_y, event.y) - 14),
            text=f"{w} × {h} px",
            anchor="w",
            fill="#10b981",
            font=("Consolas", 11, "bold"),
        )

    def _on_release(self, event):
        x1 = min(self.start_x, event.x) + self.vx
        y1 = min(self.start_y, event.y) + self.vy
        x2 = max(self.start_x, event.x) + self.vx
        y2 = max(self.start_y, event.y) + self.vy
        self.top.destroy()
        if (x2 - x1) >= 24 and (y2 - y1) >= 16:
            self.on_selected((x1, y1, x2, y2))


class WindowPickerSelector:
    def __init__(self, root: tk.Tk, control_hwnd: int, on_window_selected):
        self.root = root
        self.control_hwnd = control_hwnd
        self.on_window_selected = on_window_selected
        vx, vy, vw, vh = get_virtual_screen_rect()
        self.vx, self.vy = vx, vy

        self.top = tk.Toplevel(root)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.attributes("-alpha", 0.25)
        self.top.configure(bg="#020617", cursor="hand2")
        self.top.geometry(f"{vw}x{vh}+{vx}+{vy}")

        self.canvas = tk.Canvas(self.top, bg="#020617", highlightthickness=0, cursor="hand2")
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.create_text(
            vw // 2, 60,
            text="🪟 翻訳対象にするウィンドウの上でクリックしてください（ESCでキャンセル）",
            fill="#f59e0b",
            font=("Meiryo UI", 16, "bold"),
        )
        self.rect_id = None
        self.title_id = None
        self.current_target = None
        self.active = True

        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Button-1>", self._on_click)
        self.top.bind("<Escape>", self._cancel)
        self.top.focus_force()

    def _on_motion(self, event):
        if not self.active:
            return
        self.top.withdraw()
        hwnd, title, bbox = get_top_window_at_cursor()
        self.top.deiconify()
        if hwnd and hwnd != self.control_hwnd and (bbox[2] - bbox[0]) > 40:
            self.current_target = (hwnd, title, bbox)
            x1, y1, x2, y2 = bbox[0] - self.vx, bbox[1] - self.vy, bbox[2] - self.vx, bbox[3] - self.vy
            if self.rect_id:
                self.canvas.delete(self.rect_id)
            if self.title_id:
                self.canvas.delete(self.title_id)
            self.rect_id = self.canvas.create_rectangle(
                x1, y1, x2, y2, outline="#f59e0b", width=4
            )
            self.title_id = self.canvas.create_text(
                x1 + 12, max(24, y1 + 18),
                text=f"🪟 {title} ({bbox[2]-bbox[0]}x{bbox[3]-bbox[1]})",
                anchor="w",
                fill="#fef08a",
                font=("Meiryo UI", 12, "bold"),
            )

    def _on_click(self, event):
        self.active = False
        target = self.current_target
        self.top.destroy()
        if target:
            self.on_window_selected(*target)

    def _cancel(self, event=None):
        self.active = False
        self.top.destroy()


# ---------------------------------------------------------------------------
# 8. Main Control Bar HUD & Application Controller (v1.2 Instant Scroll-Clear)
# ---------------------------------------------------------------------------
class YdkOverlayTranslatorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("YDK Overlay Translator v1.2")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#0f172a")

        sw = user32.GetSystemMetrics(0)
        bar_w, bar_h = 940, 74
        self.root.geometry(f"{bar_w}x{bar_h}+{(sw - bar_w) // 2}+14")

        self.ocr = PersistentWinRtOcr()
        self.translator = TokenMinimizedTranslator()
        self.diff_gate = FrameDiffGate(threshold=0.75, block_threshold=1.85)
        self.scroll_watcher = GlobalScrollWheelWatcher()
        self.overlay = FloatingOverlayWindow(self.root)

        self.lock_mode: str = "none"
        self.locked_bbox: tuple[int, int, int, int] | None = None
        self.locked_hwnd: int = 0
        self.locked_title: str = ""

        self.auto_running: bool = True
        self.busy_processing: bool = False
        self.overlay_visible: bool = True
        self.merge_paragraphs_var = tk.BooleanVar(value=False)  # Default False for exact line-by-line native placement
        self.show_border_var = tk.BooleanVar(value=False)       # Default False so no artificial frame is visible
        self.engine_var = tk.StringVar(value="google_free")
        self.interval_var = tk.StringVar(value="1.2s")

        # Scroll & motion state tracking (v1.2)
        self.scroll_epoch: int = 0
        self.is_scrolling: bool = False
        self.last_motion_ts: float = 0.0
        self.rendered_wheel_seq: int = 0
        self.baseline_clean_img: Image.Image | None = None
        self.scroll_prev_thumb: np.ndarray | None = None
        self._last_visual_probe_ts: float = 0.0

        self._drag_x = 0
        self._drag_y = 0
        self._build_hud_ui()

        self.root.update_idletasks()
        self.control_hwnd = set_window_click_through_and_exclude_capture(
            self.root, click_through=False, exclude_capture=True
        )

        self.root.bind("<F8>", lambda e: self.trigger_manual_shot())
        self.root.bind("<Control-q>", lambda e: self.shutdown())
        self.root.after(75, self._scroll_watch_tick)
        self.root.after(400, self._auto_loop_tick)

    def _build_hud_ui(self):
        outer = tk.Frame(self.root, bg="#0f172a", highlightbackground="#38bdf8", highlightthickness=1)
        outer.pack(fill=tk.BOTH, expand=True)

        top_row = tk.Frame(outer, bg="#0f172a")
        top_row.pack(fill=tk.X, padx=8, pady=(5, 2))

        title_lbl = tk.Label(
            top_row,
            text="🌐 YDK Overlay Translator v1.2",
            bg="#0f172a",
            fg="#38bdf8",
            font=("Meiryo UI", 10, "bold"),
            cursor="fleur",
        )
        title_lbl.pack(side=tk.LEFT, padx=(2, 10))
        title_lbl.bind("<ButtonPress-1>", self._start_move)
        title_lbl.bind("<B1-Motion>", self._on_move)

        self.btn_region = tk.Button(
            top_row, text="🎯 範囲選択 (投げ縄)", bg="#0284c7", fg="white",
            activebackground="#0369a1", activeforeground="white",
            command=self.start_region_select, font=("Meiryo UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2"
        )
        self.btn_region.pack(side=tk.LEFT, padx=3)

        self.btn_window = tk.Button(
            top_row, text="🪟 ウィンドウ指定", bg="#d97706", fg="white",
            activebackground="#b45309", activeforeground="white",
            command=self.start_window_select, font=("Meiryo UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2"
        )
        self.btn_window.pack(side=tk.LEFT, padx=3)

        self.btn_shot = tk.Button(
            top_row, text="⚡ 手動翻訳 (F8)", bg="#10b981", fg="white",
            activebackground="#059669", activeforeground="white",
            command=self.trigger_manual_shot, font=("Meiryo UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2"
        )
        self.btn_shot.pack(side=tk.LEFT, padx=3)

        self.btn_auto = tk.Button(
            top_row, text="🔄 オート追従: ON", bg="#7c3aed", fg="white",
            activebackground="#6d28d9", activeforeground="white",
            command=self.toggle_auto_mode, font=("Meiryo UI", 9, "bold"), bd=0, padx=10, pady=3, cursor="hand2"
        )
        self.btn_auto.pack(side=tk.LEFT, padx=3)

        self.btn_toggle_ov = tk.Button(
            top_row, text="👁 原文比較(ON)", bg="#1e293b", fg="#93c5fd",
            command=self.toggle_overlay_visibility, font=("Meiryo UI", 9), bd=0, padx=8, pady=3, cursor="hand2"
        )
        self.btn_toggle_ov.pack(side=tk.LEFT, padx=3)

        self.btn_stop = tk.Button(
            top_row, text="⏹ 固定解除", bg="#475569", fg="white",
            command=self.stop_and_clear_lock, font=("Meiryo UI", 9), bd=0, padx=8, pady=3, cursor="hand2"
        )
        self.btn_stop.pack(side=tk.LEFT, padx=3)

        btn_exit = tk.Button(
            top_row, text="✕", bg="#dc2626", fg="white",
            command=self.shutdown, font=("Meiryo UI", 9, "bold"), bd=0, padx=8, pady=3, cursor="hand2"
        )
        btn_exit.pack(side=tk.RIGHT, padx=2)

        bot_row = tk.Frame(outer, bg="#0f172a")
        bot_row.pack(fill=tk.X, padx=10, pady=(2, 4))

        tk.Label(bot_row, text="エンジン:", bg="#0f172a", fg="#94a3b8", font=("Meiryo UI", 8)).pack(side=tk.LEFT)
        engine_menu = ttk.Combobox(
            bot_row,
            textvariable=self.engine_var,
            values=["google_free", "pc2_ollama", "gemini_min"],
            width=12,
            state="readonly",
        )
        engine_menu.pack(side=tk.LEFT, padx=(3, 8))

        tk.Label(bot_row, text="周期:", bg="#0f172a", fg="#94a3b8", font=("Meiryo UI", 8)).pack(side=tk.LEFT)
        interval_menu = ttk.Combobox(
            bot_row,
            textvariable=self.interval_var,
            values=["0.8s", "1.2s", "2.0s", "3.5s"],
            width=5,
            state="readonly",
        )
        interval_menu.pack(side=tk.LEFT, padx=(3, 8))

        chk_merge = tk.Checkbutton(
            bot_row,
            text="段落結合",
            variable=self.merge_paragraphs_var,
            command=lambda: self.trigger_manual_shot() if self.locked_bbox else None,
            bg="#0f172a",
            fg="#cbd5e1",
            selectcolor="#1e293b",
            activebackground="#0f172a",
            activeforeground="#cbd5e1",
            font=("Meiryo UI", 8),
        )
        chk_merge.pack(side=tk.LEFT, padx=(0, 6))

        chk_border = tk.Checkbutton(
            bot_row,
            text="範囲枠線",
            variable=self.show_border_var,
            command=self._on_toggle_border,
            bg="#0f172a",
            fg="#cbd5e1",
            selectcolor="#1e293b",
            activebackground="#0f172a",
            activeforeground="#cbd5e1",
            font=("Meiryo UI", 8),
        )
        chk_border.pack(side=tk.LEFT, padx=(0, 8))

        self.status_lbl = tk.Label(
            bot_row,
            text="待機中: [🎯範囲選択] または [🪟ウィンドウ指定] を押してください（スクロール即時消去＆自動追従モード）",
            bg="#0f172a",
            fg="#a7f3d0",
            font=("Meiryo UI", 8, "bold"),
            anchor="w",
        )
        self.status_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.stats_lbl = tk.Label(
            bot_row,
            text="Token:0 | Cache:0 | Skip:0",
            bg="#0f172a",
            fg="#38bdf8",
            font=("Consolas", 8, "bold"),
        )
        self.stats_lbl.pack(side=tk.RIGHT, padx=4)

    def _on_toggle_border(self):
        self.overlay.show_border = self.show_border_var.get()
        if self.locked_bbox:
            self.trigger_manual_shot()

    def _start_move(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_move(self, event):
        x = self.root.winfo_x() + (event.x - self._drag_x)
        y = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{x}+{y}")

    def _enable_auto_follow_ui(self):
        self.auto_running = True
        self.btn_auto.config(text="🔄 オート追従: ON", bg="#7c3aed", fg="white")

    def start_region_select(self):
        self.scroll_epoch += 1
        self.overlay.clear_and_hide()
        RegionSnipSelector(self.root, self._on_region_locked)

    def _on_region_locked(self, bbox: tuple[int, int, int, int]):
        self.lock_mode = "region"
        self.locked_bbox = bbox
        self.locked_hwnd = 0
        self.locked_title = f"範囲 ({bbox[2]-bbox[0]}x{bbox[3]-bbox[1]})"
        self.diff_gate.reset()
        self.baseline_clean_img = None
        self.is_scrolling = False
        self._enable_auto_follow_ui()
        self.status_lbl.config(text=f"🎯 {self.locked_title} をロック — 背景同化オーバーレイ生成中...")
        self.trigger_manual_shot()

    def start_window_select(self):
        self.scroll_epoch += 1
        self.overlay.clear_and_hide()
        WindowPickerSelector(self.root, self.control_hwnd, self._on_window_locked)

    def _on_window_locked(self, hwnd: int, title: str, bbox: tuple[int, int, int, int]):
        self.lock_mode = "window"
        self.locked_hwnd = hwnd
        self.locked_title = title[:24]
        self.locked_bbox = bbox
        self.diff_gate.reset()
        self.baseline_clean_img = None
        self.is_scrolling = False
        self._enable_auto_follow_ui()
        self.status_lbl.config(text=f"🪟 [{self.locked_title}] をロック — 背景同化オーバーレイ生成中...")
        self.trigger_manual_shot()

    def stop_and_clear_lock(self):
        self.scroll_epoch += 1
        self.is_scrolling = False
        self.baseline_clean_img = None
        self.scroll_prev_thumb = None
        self.auto_running = False
        self.btn_auto.config(text="🔄 オート追従: OFF", bg="#334155", fg="#e2e8f0")
        self.lock_mode = "none"
        self.locked_bbox = None
        self.locked_hwnd = 0
        self.diff_gate.reset()
        self.overlay.clear_and_hide()
        self.status_lbl.config(text="⏹ 範囲ロックを解除しました")

    def toggle_overlay_visibility(self):
        self.overlay_visible = not self.overlay_visible
        if self.overlay_visible:
            self.btn_toggle_ov.config(text="👁 原文比較(ON)", fg="#93c5fd")
            if self.locked_bbox:
                self.trigger_manual_shot()
        else:
            self.scroll_epoch += 1
            self.btn_toggle_ov.config(text="👁 原文表示中(OFF)", fg="#64748b")
            self.overlay.clear_and_hide()

    def toggle_auto_mode(self):
        if self.lock_mode == "none":
            self.status_lbl.config(text="⚠️ 先に [🎯範囲選択] または [🪟ウィンドウ指定] を行ってください")
            return
        self.auto_running = not self.auto_running
        if self.auto_running:
            self.btn_auto.config(text="🔄 オート追従: ON", bg="#7c3aed", fg="white")
            self.diff_gate.reset()
            self.trigger_manual_shot()
        else:
            self.btn_auto.config(text="🔄 オート追従: OFF", bg="#334155", fg="#e2e8f0")
            self.status_lbl.config(text=f"⏸ オート追従OFF (スクロール時は旧表示を自動消去 / F8で再翻訳)")

    def _resolve_current_bbox(self) -> tuple[int, int, int, int] | None:
        if self.lock_mode == "region" and self.locked_bbox:
            return self.locked_bbox
        if self.lock_mode == "window" and self.locked_hwnd:
            wb = get_window_bbox(self.locked_hwnd)
            if wb:
                self.locked_bbox = wb
                return wb
        return None

    def _notify_scroll_or_motion_detected(self, now: float, reason: str = "scroll"):
        """
        Immediately hides any existing overlay so stale translations NEVER remain on
        screen while scrolling, and enters the debounced scroll-settle state.
        """
        self.scroll_epoch += 1
        self.last_motion_ts = now
        self.rendered_wheel_seq = self.scroll_watcher.wheel_seq
        if self.overlay.visible:
            self.overlay.clear_and_hide()
        if not self.is_scrolling:
            self.is_scrolling = True
            if self.auto_running:
                self.status_lbl.config(
                    text=f"🌊 スクロール検知({reason}): 旧オーバーレイを即時消去 — 停止後に自動再翻訳します..."
                )
            else:
                self.status_lbl.config(
                    text=f"🌊 スクロール検知({reason}): 旧オーバーレイを即時消去しました (F8キーで再翻訳)"
                )

    def _scroll_watch_tick(self):
        """
        High-frequency (75ms) watcher that:
        1. Immediately clears the old overlay when mouse-wheel, scroll keys, window move,
           or unpatched background pixel shift is detected (< 75ms latency).
        2. Waits until scrolling stops (280ms settle) before firing a single clean
           re-translation (0 wasted tokens during scroll).
        """
        try:
            if self.lock_mode == "none" or not self.overlay_visible:
                return

            now = time.perf_counter()
            prev_bbox = self.locked_bbox
            bbox = self._resolve_current_bbox()
            if not bbox:
                return

            # 1. Check if locked window moved or resized
            if prev_bbox and bbox != prev_bbox:
                self._notify_scroll_or_motion_detected(now, "ウィンドウ移動")
                return

            # 2. Check hardware mouse wheel hook or scroll keys
            wheel_moved = (
                self.scroll_watcher.wheel_seq != self.rendered_wheel_seq
                or (now - self.scroll_watcher.last_wheel_ts) < 0.16
            )
            key_scrolled = self.scroll_watcher.is_scroll_key_pressed()

            if wheel_moved or key_scrolled:
                self._notify_scroll_or_motion_detected(
                    now, "ホイール" if wheel_moved else "キー操作"
                )
                return

            # 3. If currently scrolling, check whether screen motion has settled
            if self.is_scrolling:
                try:
                    probe_img = safe_grab_bbox(bbox)
                    if probe_img is not None:
                        cur_thumb = FrameDiffGate._to_thumb(probe_img)
                        if self.scroll_prev_thumb is not None:
                            g_mad, b_mad = FrameDiffGate.compute_multiscale_diff(
                                self.scroll_prev_thumb, cur_thumb
                            )
                            if g_mad >= 0.40 or b_mad >= 1.35:
                                self.last_motion_ts = now
                        self.scroll_prev_thumb = cur_thumb
                except Exception:
                    pass

                # Has motion settled for >= 260ms?
                if (now - self.last_motion_ts) >= 0.26 and not self.busy_processing:
                    self.is_scrolling = False
                    self.scroll_prev_thumb = None
                    if self.auto_running:
                        self._run_capture_and_translate(bbox, force=True)
                return

            # 4. Visual unpatched-region probe (every 150ms while overlay is visible)
            #    Catches scrollbar dragging, touch-pad inertia, or auto-scrolling pages
            if (
                self.overlay.visible
                and self.baseline_clean_img is not None
                and not self.busy_processing
                and (now - self._last_visual_probe_ts) >= 0.15
            ):
                self._last_visual_probe_ts = now
                try:
                    live_probe = safe_grab_bbox(bbox)
                    if live_probe is not None:
                        scrolled, _ = FrameDiffGate.has_unpatched_region_scrolled(
                            self.baseline_clean_img,
                            live_probe,
                            self.overlay.last_patch_rects,
                        )
                        if scrolled:
                            self.scroll_prev_thumb = FrameDiffGate._to_thumb(live_probe)
                            self._notify_scroll_or_motion_detected(now, "画面スクロール")
                except Exception:
                    pass
        finally:
            self.root.after(75, self._scroll_watch_tick)

    def trigger_manual_shot(self):
        bbox = self._resolve_current_bbox()
        if not bbox:
            self.status_lbl.config(text="⚠️ 翻訳範囲が未指定です。[🎯範囲選択] を押してください")
            return
        if self.busy_processing:
            return
        self.is_scrolling = False
        self._run_capture_and_translate(bbox, force=True)

    def _auto_loop_tick(self):
        try:
            if (
                self.auto_running
                and not self.busy_processing
                and not self.is_scrolling
                and self.overlay_visible
            ):
                bbox = self._resolve_current_bbox()
                if bbox:
                    self._run_capture_and_translate(bbox, force=False)
        finally:
            sec_str = self.interval_var.get().replace("s", "")
            try:
                ms = int(float(sec_str) * 1000)
            except Exception:
                ms = 1200
            self.root.after(max(400, ms), self._auto_loop_tick)

    def _run_capture_and_translate(self, bbox: tuple[int, int, int, int], force: bool = False):
        if self.busy_processing:
            return
        self.busy_processing = True
        capture_epoch = self.scroll_epoch

        # If forcing a fresh shot or if the overlay is currently visible and we want a
        # 100% clean underlying screenshot (even on GPUs where WDA_EXCLUDEFROMCAPTURE
        # is ignored), withdraw the overlay before grabbing when force=True.
        was_visible = self.overlay.visible
        if force and was_visible:
            self.overlay.clear_and_hide()
            try:
                dwmapi.DwmFlush()
            except Exception:
                pass

        def worker():
            try:
                t0 = time.perf_counter()
                if force and was_visible:
                    time.sleep(0.025)

                if capture_epoch != self.scroll_epoch:
                    return

                img = safe_grab_bbox(bbox)
                if img is None:
                    return

                if not force:
                    if self.overlay.visible and self.baseline_clean_img is not None:
                        changed, _ = FrameDiffGate.has_unpatched_region_scrolled(
                            self.baseline_clean_img,
                            img,
                            self.overlay.last_patch_rects,
                        )
                    else:
                        changed, _ = self.diff_gate.has_changed(img)

                    if not changed:
                        self.translator.stats["frames_skipped_by_diff"] += 1
                        self.root.after(0, self._update_stats_ui)
                        return

                    # Screen changed during periodic auto tick! Hide old overlay and grab clean frame
                    if self.overlay.visible:
                        self.root.after(0, self.overlay.clear_and_hide)
                        time.sleep(0.035)
                        if capture_epoch != self.scroll_epoch:
                            return
                        img = safe_grab_bbox(bbox)
                        if img is None:
                            return

                self.diff_gate.has_changed(img)

                raw_lines = self.ocr.recognize_pil_image(img, upscale_small=True)
                if capture_epoch != self.scroll_epoch:
                    return

                lines = merge_nearby_ocr_lines(raw_lines, merge_paragraphs=self.merge_paragraphs_var.get())

                if not lines:
                    self.root.after(
                        0,
                        lambda: self._apply_overlay_results(bbox, img, [], 0.0, capture_epoch),
                    )
                    return

                engine = self.engine_var.get()
                translated_lines = self.translator.translate_lines(lines, engine=engine)
                if capture_epoch != self.scroll_epoch:
                    return

                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.root.after(
                    0,
                    lambda: self._apply_overlay_results(bbox, img, translated_lines, elapsed_ms, capture_epoch),
                )
            except Exception as e:
                self.root.after(0, lambda msg=str(e): self.status_lbl.config(text=f"⚠️ エラー: {msg}"))
            finally:
                self.busy_processing = False

        threading.Thread(target=worker, daemon=True).start()

    def _apply_overlay_results(
        self,
        bbox: tuple[int, int, int, int],
        captured_img: Image.Image,
        items: list[dict],
        elapsed_ms: float,
        capture_epoch: int,
    ):
        # Discard stale worker results if the user scrolled while OCR/translation was running
        if capture_epoch != self.scroll_epoch or self.is_scrolling:
            return
        if self.overlay_visible and self.lock_mode != "none":
            self.baseline_clean_img = captured_img
            self.rendered_wheel_seq = self.scroll_watcher.wheel_seq
            self.overlay.render_seamless_translations(bbox, captured_img, items)
            self.status_lbl.config(
                text=f"✨ 原文同化オーバーレイ表示中: {len(items)}箇所 ({elapsed_ms:.0f}ms) [スクロール即時消去・追従ON] - {self.locked_title}"
            )
        self._update_stats_ui()

    def _update_stats_ui(self):
        st = self.translator.stats
        self.stats_lbl.config(
            text=f"Token:{st['tokens_used']} | Cache:{st['cache_hits']} | Skip:{st['frames_skipped_by_diff']}"
        )

    def shutdown(self):
        self.auto_running = False
        self.scroll_watcher.close()
        self.ocr.close()
        self.translator.save_cache()
        self.root.destroy()
        sys.exit(0)


# ---------------------------------------------------------------------------
# 9. Deterministic Self-Test & Visual Before/After Verification (--self-test)
# ---------------------------------------------------------------------------
def run_self_test(save_preview_path: str | None = None) -> int:
    print("====================================================================")
    print("  [YDK Overlay Translator v1.2.1] In-Memory OCR & Scroll-Clear Test")
    print("====================================================================")

    # Create a realistic multi-style English UI mockup (Dark Header + Light Card + Blue Button)
    W, H = 820, 320
    img = Image.new("RGB", (W, H), (248, 250, 252))  # Light slate page background
    draw = ImageDraw.Draw(img)

    # 1. Dark Navy Header Bar (height 76px) with 26px Bold White Title
    draw.rectangle((0, 0, W, 76), fill=(15, 23, 42))
    f_header = ImageFont.truetype("arialbd.ttf", 26)
    draw.text((28, 24), "Account Security Settings", font=f_header, fill=(248, 250, 252))

    # 2. White Content Card with 20px Dark Heading & 16px Muted Gray Description
    draw.rectangle((24, 96, W - 24, 236), fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    f_title = ImageFont.truetype("arialbd.ttf", 21)
    f_body = ImageFont.truetype("arial.ttf", 17)
    draw.text((48, 116), "Two-factor authentication is currently enabled.", font=f_title, fill=(30, 41, 59))
    draw.text((48, 158), "Protect your account by requiring an extra verification step.", font=f_body, fill=(100, 116, 139))
    draw.text((48, 192), "Last updated on October 16 by system administrator.", font=f_body, fill=(37, 99, 235))

    # 3. Blue Action Button with 18px White Text
    draw.rectangle((28, 256, 310, 300), fill=(2, 132, 199))
    f_btn = ImageFont.truetype("arialbd.ttf", 18)
    draw.text((52, 268), "Save Changes Now", font=f_btn, fill=(255, 255, 255))

    ocr = PersistentWinRtOcr()
    translator = TokenMinimizedTranslator()

    try:
        # Stress-test 10 rapid back-to-back OCR calls to verify zero [Errno 22] Invalid argument
        raw_lines = []
        t_stress0 = time.perf_counter()
        for i in range(10):
            raw_lines = ocr.recognize_pil_image(img, upscale_small=True)
            assert len(raw_lines) >= 4, f"Iteration {i} returned empty OCR lines!"
        stress_ms = (time.perf_counter() - t_stress0) * 1000.0
        print(f"  [Errno 22 Stress Test] 10 consecutive rapid OCR calls succeeded in {stress_ms:.0f}ms (0 file locks!)")

        cleaned = merge_nearby_ocr_lines(raw_lines, merge_paragraphs=False)
        translated = translator.translate_lines(cleaned, engine="google_free")

        patch_rects = []
        for idx, c in enumerate(translated, 1):
            print(
                f"  Line {idx}: orig_h={c['orig_line_h']}px -> font_px={c['orig_font_px']}px | "
                f"EN='{c['text']}' -> JA='{c['ja']}'"
            )
            patch_rects.append((int(c["x"]), int(c["y"]), int(c["w"]), int(c["h"])))

        after_img = compose_full_seamless_preview(img, translated)

        # Verify v1.2 Unpatched-Region Scroll Detector
        # Case A: Static screen with overlay patches -> should NOT false-trigger scroll
        same_scrolled, same_score = FrameDiffGate.has_unpatched_region_scrolled(
            img, after_img, patch_rects
        )
        print(f"  [Scroll Detector] Static screen with overlay patches: scrolled={same_scrolled} (score={same_score:.2f})")
        assert not same_scrolled, "Static screen with overlay patches should not false-trigger scroll!"

        # Case B: Scrolled screen (shifted vertically by 28px) -> MUST trigger instant scroll-clear
        scrolled_img = Image.new("RGB", (W, H), (248, 250, 252))
        scrolled_img.paste(img.crop((0, 28, W, H)), (0, 0))
        did_scroll, scroll_score = FrameDiffGate.has_unpatched_region_scrolled(
            img, scrolled_img, patch_rects
        )
        print(f"  [Scroll Detector] Scrolled 28px vertically: scrolled={did_scroll} (score={scroll_score:.2f})")
        assert did_scroll, "Scrolled screen must trigger scroll detection!"

        if save_preview_path:
            comp = Image.new("RGB", (W, H * 2 + 12), (15, 23, 42))
            comp.paste(img, (0, 0))
            comp.paste(after_img, (0, H + 12))
            comp.save(save_preview_path)
            print(f"  [OK] Saved Before/After visual comparison to: {save_preview_path}")

        print("====================================================================")
        print("  [SUCCESS] v1.2.1 Zero-Errno22 In-Memory OCR & Scroll-Clear Verified!")
        print("====================================================================")
        return 0
    finally:
        ocr.close()


def main():
    parser = argparse.ArgumentParser(description="YDK Overlay Translator v1.2.1 for Windows")
    parser.add_argument("--self-test", action="store_true", help="Run automated pipeline self-test and exit")
    parser.add_argument("--save-preview", default=None, help="Save Before/After comparison image path during --self-test")
    args = parser.parse_args()

    if args.self_test:
        sys.exit(run_self_test(args.save_preview))

    root = tk.Tk()
    app = YdkOverlayTranslatorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
