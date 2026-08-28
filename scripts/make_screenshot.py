"""
Render the widget with fabricated figures and capture the docs screenshots.

Documentation must never carry somebody's real usage, and a screenshot taken
from a live install would. This also lets the picture show a state worth
documenting — a session well into its window, a weekly limit still fresh — which
a real install rarely has at the moment somebody runs this.

    python scripts/make_screenshot.py             docs/screenshot.png
    python scripts/make_screenshot.py --compact   docs/screenshot-compact.png
    python scripts/make_screenshot.py --row       docs/screenshot-row.png
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import time
import zlib
from ctypes import wintypes
from datetime import datetime, timedelta, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

OUTPUT = os.path.join(REPO, "docs", "screenshot.png")
COMPACT_OUTPUT = os.path.join(REPO, "docs", "screenshot-compact.png")
ROW_OUTPUT = os.path.join(REPO, "docs", "screenshot-row.png")
ROW_SIZE = "430x112"
WINDOW_X, WINDOW_Y = 120, 120

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
PW_RENDERFULLCONTENT = 2


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _png(width: int, height: int, rows: list[bytes], path: str) -> None:
    raw = b"".join(b"\x00" + row for row in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n"
                 + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(raw, 9))
                 + chunk(b"IEND", b""))


def capture(hwnd: int, path: str) -> tuple[int, int]:
    """
    PrintWindow into a DIB, written out as a PNG by hand.

    Not a screen grab: the window asks itself to paint, so the picture is right
    whatever is on top of it, and the coordinates come from the same process as
    the window — which is what keeps the frame correct above 100 % scaling.
    """
    rect = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width < 100 or height < 60:
        raise RuntimeError(f"window not ready: {width}x{height}")

    info = _BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height  # top-down
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32

    screen = _user32.GetDC(hwnd)
    memory = _gdi32.CreateCompatibleDC(screen)
    bits = ctypes.c_void_p()
    bitmap = _gdi32.CreateDIBSection(screen, ctypes.byref(info), 0,
                                     ctypes.byref(bits), None, 0)
    _gdi32.SelectObject(memory, bitmap)
    if not _user32.PrintWindow(hwnd, memory, PW_RENDERFULLCONTENT):
        raise RuntimeError("PrintWindow failed")

    buffer = (ctypes.c_char * (width * height * 4)).from_address(bits.value)
    rows = []
    for y in range(height):
        line = buffer[y * width * 4:(y + 1) * width * 4]
        rows.append(bytes(b for x in range(width)
                          for b in (line[x * 4 + 2], line[x * 4 + 1], line[x * 4])))
    _png(width, height, rows, path)

    _gdi32.DeleteObject(bitmap)
    _gdi32.DeleteDC(memory)
    _user32.ReleaseDC(hwnd, screen)
    return width, height


def _limit(kind: str, label: str, used: float, reset: datetime | None,
           active: bool = False) -> dict:
    return {"kind": kind, "label": label, "used": used, "remaining": 1 - used,
            "reset": reset, "active": active, "severity": "normal"}


def _figures(sent, received, thinking, cache_read, cache_new, turns) -> dict:
    return {"sent": sent, "received": received, "thinking": thinking,
            "cache_read": cache_read, "cache_new": cache_new, "turns": turns}


def _trail(hours: float, start: float, end: float, points: int = 14):
    """A plausible climb, so the sparkline in the picture has a shape."""
    now = int(time.time())
    span = int(hours * 3600)
    return [(now - span + round(span * i / (points - 1)),
             start + (end - start) * (i / (points - 1)) ** 1.4)
            for i in range(points)]


NOW = datetime.now(timezone.utc)
STATE = {
    "limits": [
        _limit("session", "session", 0.62, NOW + timedelta(hours=2, minutes=41),
               active=True),
        _limit("weekly_all", "weekly", 0.28, NOW + timedelta(days=4, hours=6)),
    ],
    "spend": None,
    "error": None,
    "account": {"plan": "max", "tier": "example_tier", "expires": None},
    "fetched_at": NOW,
    "history": {"session": _trail(4, 0.21, 0.62),
                "weekly_all": _trail(5, 0.24, 0.28)},
    "tokens": {"session": _figures(41_000, 318_000, 96_000, 74_000_000, 512_000, 214),
               "weekly_all": _figures(180_000, 1_240_000, 402_000, 261_000_000,
                                      2_100_000, 918)},
}


def main(argv: list[str] | None = None) -> int:
    from claude_usage import api, config, tokens, ui

    argv = argv if argv is not None else sys.argv[1:]
    row = "--row" in argv
    compact = row or "--compact" in argv
    output = ROW_OUTPUT if row else (COMPACT_OUTPUT if compact else OUTPUT)

    # Isolated from a real install: no network, no shared singleton port, no
    # writing the fabricated layout into the user's ui.json, and a context
    # reading that belongs to nobody.
    ui.SINGLETON_PORT = 52799
    # The worker starts polling the moment the widget opens, and its answer —
    # somebody's real usage — would land on top of the fabricated one a fraction
    # of a second before the capture. So the poll itself is what gets replaced.
    api.collect_state = lambda: STATE
    config.write_json = lambda *args, **kwargs: None
    real_read_json = config.read_json
    config.read_json = lambda path, fallback: (
        {"geometry": f"+{WINDOW_X}+{WINDOW_Y}", "pinned": True, "compact": compact,
         "compact_size": ROW_SIZE if row else None, "tray_hint_shown": True}
        if path == config.UI_FILE else real_read_json(path, fallback))
    tokens.context_depth = lambda: {"used": 148_000, "model": "claude-opus-4-6",
                                    "age": 120, "session": "example"}

    widget = ui.Widget()
    widget.state = STATE
    widget.last_good = STATE
    widget.busy_text = None
    widget.seconds_left = 47
    widget._render()
    widget.status.configure(text="next refresh in 47s")
    for _ in range(5):
        widget.root.update()
        time.sleep(0.15)

    os.makedirs(os.path.dirname(output), exist_ok=True)
    try:
        size = capture(int(widget.root.winfo_id()), output)
    except (RuntimeError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        widget._close()  # takes the temporary tray icon down with it

    print(f"saved {output} ({size[0]}x{size[1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
