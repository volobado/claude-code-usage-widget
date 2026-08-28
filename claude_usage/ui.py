"""
The widget: a compact always-on-top Tkinter window for Claude Code's limits.

The numbers are fetched on a worker thread so the window never freezes, and the
whole interface is drawn with Tk primitives — no images, no dependencies.

Two deliberate differences from its Antigravity sibling. Meters fill as the
limit is *spent* rather than draining, because that is how Anthropic reports it
and how the `/usage` command reads; and the accent is warm rather than cyan, so
the two widgets are told apart at a glance on the same desktop.
"""

from __future__ import annotations

import contextlib
import queue
import random
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone

from . import api, chrome, config, history, screens, tokens
from . import tray as tray_module
from .i18n import limit_label, t
from .i18n import month as month_name

# ─── palette ────────────────────────────────────────────────────────────────
#
# Warm all the way down, not just in the accents: the ground, the card, the
# track behind every meter. Its Antigravity sibling is a cold blue-black, and
# the difference has to survive being seen out of the corner of an eye.
VOID = "#0b0705"
BG = "#100a07"
CARD = "#17100c"
CARD_ACTIVE = "#211610"
BORDER = "#33231a"
GRID = "#3a2618"
TRACK = "#1d130d"

TEXT = "#f2e7dd"
MUTED = "#ab9384"
DIM = "#6d5a4e"

# Claude's own colours, top to bottom of the scale. Its sibling for Antigravity
# is green and cyan; this one is clay and ember, because two widgets sharing a
# layout on one desk have to be told apart by colour alone — at a glance, from
# across the room, without reading a word.
FLAME = "#ffb26b"         # healthy
EMBER = "#ff8038"         # the accent: active card, warnings
SAND = "#ffd08a"          # secondary readings — received tokens, context
CLAY = "#c96442"          # the muted brand tone, for quiet edges
RED = "#ff4d5e"

# Named by role, so the drawing code reads by meaning rather than by hue.
GOOD = FLAME
WARN = EMBER
ACCENT = EMBER
SECOND = SAND
STAR = "#4a3a34"

F_BRAND = ("Consolas", 10, "bold")
F_TITLE = ("Segoe UI Semibold", 9)
F_MAIN = ("Segoe UI", 9)
F_SMALL = ("Segoe UI", 8)
F_TINY = ("Segoe UI", 7)
F_BIG = ("Consolas", 15, "bold")
F_HUGE = ("Consolas", 20, "bold")
F_MONO = ("Consolas", 8)

SINGLETON_PORT = 52720

MIN_WIDTH = 330
COMPACT_WIDTH = 268
COMPACT_HEIGHT = 214
COMPACT_MIN = (232, 92)
GRIP = 6
CORNER_RADIUS = 14

# Steps a Claude Code context window comes in. The transcript never names the
# limit, so the smallest step the conversation still fits in is the one shown.
CONTEXT_STEPS = (200_000, 500_000, 1_000_000)


def _rgb(colour: str) -> tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def mix(first: str, second: str, amount: float) -> str:
    amount = max(0.0, min(1.0, amount))
    channels = (round(x + (y - x) * amount)
                for x, y in zip(_rgb(first), _rgb(second), strict=True))
    return "#" + "".join(f"{value:02x}" for value in channels)


def spent_color(used: float) -> str:
    """Flame below the warn threshold, ember up to danger, red past it."""
    warn = float(config.get("warn_percent")) / 100
    danger = float(config.get("danger_percent")) / 100
    if used >= danger:
        return RED
    if used >= warn:
        return WARN
    return GOOD


def effects_on() -> bool:
    return bool(config.get("effects"))


def human_age(seconds: int) -> str:
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    if hours >= 24:
        return t("days_short", days=hours // 24, hours=hours % 24)
    if hours:
        return t("hours_short", hours=hours, minutes=minutes)
    return t("minutes_short", minutes=minutes)


def human_left(reset: datetime | None) -> str:
    if not reset:
        return ""
    seconds = (reset - datetime.now(timezone.utc)).total_seconds()
    if seconds <= 0:
        return t("refreshing_now")
    return human_age(int(seconds))


def reset_day(reset: datetime) -> str:
    local = reset.astimezone()
    delta = (local.date() - datetime.now().astimezone().date()).days
    if delta == 0:
        return t("today")
    if delta == 1:
        return t("tomorrow")
    return t("date_short", month=month_name(local.month), day=local.day)


def reset_stamp(reset: datetime | None, with_day: bool = True) -> str:
    if not reset:
        return ""
    local = reset.astimezone()
    clock = f"{local.hour:02d}:{local.minute:02d}"
    return f"{clock} · {reset_day(reset)}" if with_day else clock


def reset_brief(reset: datetime | None) -> str:
    """The half that is not already obvious: today's time, or a later date."""
    if not reset:
        return ""
    local = reset.astimezone()
    if local.date() == datetime.now().astimezone().date():
        return f"{local.hour:02d}:{local.minute:02d}"
    return t("date_short", month=month_name(local.month), day=local.day)


def context_limit(used: int) -> int:
    for step in CONTEXT_STEPS:
        if used <= step:
            return step
    return CONTEXT_STEPS[-1]


class Singleton:
    """A lock held on a loopback port, so a second launch raises the first."""

    def __init__(self, on_raise=None):
        self.on_raise = on_raise
        self._sock: socket.socket | None = None

    def acquire(self) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", SINGLETON_PORT))
        except OSError:
            sock.close()
            return False
        sock.listen(4)
        self._sock = sock
        threading.Thread(target=self._serve, daemon=True).start()
        return True

    def _serve(self):
        while True:
            try:
                conn, _ = self._sock.accept()
                conn.close()
                if self.on_raise:
                    self.on_raise()
            except OSError:
                return

    @staticmethod
    def poke() -> None:
        with contextlib.suppress(OSError), socket.create_connection(
                ("127.0.0.1", SINGLETON_PORT), timeout=2):
            pass


class Tooltip:
    """Hover label for the title-bar glyphs, which have no room for words."""

    def __init__(self, widget, text: str):
        self.widget, self.text = widget, text
        self.window: tk.Toplevel | None = None
        self.timer: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Button-1>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self.timer = self.widget.after(450, self._show)

    def _cancel(self):
        if self.timer:
            with contextlib.suppress(tk.TclError):
                self.widget.after_cancel(self.timer)
            self.timer = None

    def _show(self):
        if self.window or not self.widget.winfo_viewable():
            return
        self.window = tk.Toplevel(self.widget)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        tk.Label(self.window, text=self.text, bg=CARD_ACTIVE, fg=TEXT, font=F_TINY,
                 padx=6, pady=3, highlightbackground=ACCENT, highlightthickness=1).pack()
        x = self.widget.winfo_rootx() + self.widget.winfo_width() // 2
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.window.update_idletasks()
        self.window.geometry(f"+{x - self.window.winfo_reqwidth() // 2}+{y}")

    def _hide(self, _event=None):
        self._cancel()
        if self.window:
            with contextlib.suppress(tk.TclError):
                self.window.destroy()
            self.window = None


class Starfield(tk.Canvas):
    """The title bar's backdrop: a slow star field crossed by a scan line."""

    STARS = 26
    BREATH_MS = 1500
    SWEEP_EVERY_MS = 12000
    SWEEP_STEP_MS = 40

    def __init__(self, master, height: int = 32, title: str = "",
                 subtitle: tuple[str, ...] = ()):
        # width=1: an empty Tk canvas asks for 378 pixels, which would set the
        # floor for the whole window and make compact mode anything but.
        super().__init__(master, bg=VOID, width=1, height=height,
                         highlightthickness=0, bd=0)
        self._title = title
        self._subtitle = subtitle
        self._stars: list[tuple[int, float]] = []
        self._sweep: list[int] = []
        self._timers: list[str] = []
        self.bind("<Configure>", lambda _e: self._paint())
        if effects_on():
            self._later(self.BREATH_MS, self._breathe)
            self._later(self.SWEEP_EVERY_MS, self._sweep_once)

    def _later(self, delay: int, call):
        with contextlib.suppress(tk.TclError):
            self._timers.append(self.after(delay, call))

    def _paint(self):
        with contextlib.suppress(tk.TclError):
            self.delete("star")
            self.delete("brand")
            width = max(self.winfo_width(), 1)
            height = max(self.winfo_height(), 1)
            self._stars.clear()
            rng = random.Random(0x0C1A)  # same sky every launch — no twitching
            for _ in range(self.STARS):
                x = rng.randrange(2, max(3, width - 2))
                y = rng.randrange(2, max(3, height - 2))
                weight = rng.random()
                size = 1 if weight < 0.75 else 2
                item = self.create_oval(x, y, x + size, y + size, outline="",
                                        fill=mix(VOID, STAR, 0.35 + weight * 0.65),
                                        tags="star")
                self._stars.append((item, weight))

            if not self._title:
                return
            middle = height // 2
            self.create_text(13, middle + 1, text=self._title, anchor="w",
                             fill=mix(VOID, ACCENT, 0.7), font=F_BRAND, tags="brand")
            mark = self.create_text(12, middle, text=self._title, anchor="w",
                                    fill=TEXT, font=F_BRAND, tags="brand")
            start = self.bbox(mark)[2] + 9
            for text in self._subtitle:
                item = self.create_text(start, middle + 1, text=text, anchor="w",
                                        fill=mix(VOID, MUTED, 0.85), font=F_TINY,
                                        tags="brand")
                if self.bbox(item)[2] <= width - 6:
                    break
                self.delete(item)

    def _breathe(self):
        if not self.winfo_exists():
            return
        rng = random.Random()
        for item, weight in rng.sample(self._stars, min(6, len(self._stars))):
            shade = 0.3 + weight * 0.7 * rng.uniform(0.5, 1.15)
            with contextlib.suppress(tk.TclError):
                self.itemconfigure(item, fill=mix(VOID, STAR, min(shade, 1.0)))
        self._later(self.BREATH_MS, self._breathe)

    def _sweep_once(self, x: int | None = None):
        if not self.winfo_exists():
            return
        width = max(self.winfo_width(), 1)
        height = max(self.winfo_height(), 1)
        if x is None:
            x = -30
            for item in self._sweep:
                with contextlib.suppress(tk.TclError):
                    self.delete(item)
            self._sweep = [
                self.create_line(0, 0, 0, height, width=6,
                                 fill=mix(VOID, ACCENT, 0.05 + 0.10 * i))
                for i in range(4)]
        if x > width + 30:
            for item in self._sweep:
                with contextlib.suppress(tk.TclError):
                    self.delete(item)
            self._sweep = []
            self._later(self.SWEEP_EVERY_MS, self._sweep_once)
            return
        for index, item in enumerate(self._sweep):
            position = x - index * 6
            with contextlib.suppress(tk.TclError):
                self.coords(item, position, 0, position, height)
        self._later(self.SWEEP_STEP_MS, lambda: self._sweep_once(x + 9))

    def stop(self):
        for timer in self._timers:
            with contextlib.suppress(tk.TclError):
                self.after_cancel(timer)
        self._timers.clear()


class Horizon(tk.Canvas):
    """The hairline under the title bar; flashes when fresh figures land."""

    def __init__(self, master, height: int = 2):
        super().__init__(master, bg=VOID, width=1, height=height,
                         highlightthickness=0, bd=0)
        self._timer: str | None = None
        self.bind("<Configure>", lambda _e: self._paint())

    def _paint(self, boost: float = 0.0):
        with contextlib.suppress(tk.TclError):
            self.delete("all")
            width = max(self.winfo_width(), 1)
            height = max(self.winfo_height(), 1)
            steps = max(width // 4, 8)
            for index in range(steps):
                position = index / (steps - 1 or 1)
                hue = (mix(GOOD, ACCENT, position * 2) if position < 0.5
                       else mix(ACCENT, SECOND, (position - 0.5) * 2))
                x0 = round(index / steps * width)
                x1 = round((index + 1) / steps * width) + 1
                self.create_rectangle(x0, 0, x1, height, outline="",
                                      fill=mix(VOID, hue, 0.42 + boost))

    def flash(self):
        if not effects_on() or not self.winfo_exists():
            return
        self._paint(boost=0.5)
        if self._timer:
            with contextlib.suppress(tk.TclError):
                self.after_cancel(self._timer)
        self._timer = self.after(650, self._paint)


class Bar(tk.Canvas):
    """A meter that fills as the limit is spent, over a ticked track."""

    def __init__(self, master, width=118, height=8, bg=CARD):
        super().__init__(master, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0)
        self._width, self._height = width, height
        self._fraction: float | None = None
        self.bind("<Configure>", lambda _e: self._paint())
        self._paint()

    def _paint(self):
        with contextlib.suppress(tk.TclError):
            self.delete("all")
            height = self.winfo_height() if self.winfo_height() > 1 else self._height
            width = self.winfo_width() if self.winfo_width() > 1 else self._width
            self.create_rectangle(0, 0, width, height, fill=TRACK, outline="")
            for x in range(0, width, 11):
                self.create_line(x, 1, x, height - 1, fill=GRID)

            fraction = self._fraction
            if fraction is None:
                return
            filled = round(width * max(0.0, min(1.0, fraction)))
            if filled < 2:
                return
            base = spent_color(fraction)
            tip = mix(base, "#ffffff", 0.45)
            steps = max(filled // 3, 6)
            for index in range(steps):
                x0 = round(index / steps * filled)
                x1 = round((index + 1) / steps * filled) + 1
                self.create_rectangle(x0, 0, x1, height, outline="",
                                      fill=mix(base, tip, index / (steps - 1 or 1)))
            self.create_rectangle(max(filled - 2, 0), 0, filled, height, outline="",
                                  fill=mix(tip, "#ffffff", 0.35))

    def set(self, fraction: float | None):
        self._fraction = None if fraction is None or fraction <= 0.012 else fraction
        self._paint()


class Spark(tk.Canvas):
    """
    The last few hours of a limit, as one line.

    A percentage says where you are; this says how you got here — a wall means
    the last hour was expensive, a flat line means the window is drifting.
    """

    def __init__(self, master, width=118, height=18, bg=CARD):
        super().__init__(master, width=width, height=height, bg=bg,
                         highlightthickness=0, bd=0)
        self._width, self._height = width, height
        self._points: list[tuple[int, float]] = []
        self.bind("<Configure>", lambda _e: self._paint())

    def set(self, points: list[tuple[int, float]]):
        self._points = points or []
        self._paint()

    # Two readings a minute apart say nothing anyone can use; the trail earns
    # its space once it covers a stretch of time worth looking at.
    MIN_POINTS = 3
    MIN_SPAN_SECONDS = 600

    def worth_drawing(self) -> bool:
        return (len(self._points) >= self.MIN_POINTS
                and self._points[-1][0] - self._points[0][0] >= self.MIN_SPAN_SECONDS)

    def _paint(self):
        with contextlib.suppress(tk.TclError):
            self.delete("all")
            width = self.winfo_width() if self.winfo_width() > 1 else self._width
            height = self.winfo_height() if self.winfo_height() > 1 else self._height
            for y in (height // 3, 2 * height // 3):
                self.create_line(0, y, width, y, fill=GRID)
            if not self.worth_drawing():
                return

            first_ts = self._points[0][0]
            span = max(self._points[-1][0] - first_ts, 1)
            # Scaled to the readings themselves, not to 0–100 %: over an hour in
            # which a limit went from 31 % to 36 %, a chart pinned to the full
            # range is a flat line, and the five points that matter are the
            # shape of that climb.
            values = [used for _ts, used in self._points]
            low, high = min(values), max(values)
            if high - low < 0.02:
                low, high = low - 0.01, high + 0.01
            reach = high - low

            coords = []
            for ts, used in self._points:
                x = (ts - first_ts) / span * (width - 2) + 1
                y = height - 2 - (used - low) / reach * (height - 4)
                coords.extend((x, y))

            self.create_polygon(*coords, coords[-2], height, coords[0], height,
                                fill=mix(BG, ACCENT, 0.14), outline="")
            self.create_line(*coords, fill=mix(ACCENT, "#ffffff", 0.2), width=2,
                             smooth=True)
            self.create_oval(coords[-2] - 2, coords[-1] - 2, coords[-2] + 2,
                             coords[-1] + 2, fill=TEXT, outline="")


class Widget:
    def __init__(self):
        self.ui_state = config.read_json(config.UI_FILE, {}) or {}
        self.results: queue.Queue = queue.Queue()
        self.commands: queue.Queue = queue.Queue()
        self.state: dict | None = None
        self.last_good: dict | None = None
        self.busy_text: str | None = t("loading")
        self.countdowns: list[tuple[tk.Label, datetime]] = []
        self.refresh_seconds = max(30, int(config.get("refresh_seconds")))
        self.seconds_left = self.refresh_seconds
        self.compact = bool(self.ui_state.get("compact", False))
        self.compact_size = self._saved_compact_size()
        self.hidden = False
        self._width = MIN_WIDTH
        self._shape = (0, 0)
        self._scrollable = False
        self._restored = False
        self._resize_axis = ""
        self._resize_from = (0, 0)
        self._resize_size = (0, 0)
        self._stop = threading.Event()
        self._timers: dict[str, str] = {}
        # Watchdog bookkeeping: the generation a worker was started with, when
        # it last finished an attempt, and how often it has had to be replaced.
        self._generation = 0
        self._last_attempt = time.time()
        self._last_success: float | None = None
        self._restarts = 0
        self._worker_thread: threading.Thread | None = None

        self.tray = self._start_tray()
        self._build()
        self._start_worker()
        self.commands.put(("refresh", None))
        self.root.after(150, self._drain)
        self.root.after(1000, self._tick)
        self.root.after(15000, self._watchdog)

    # ── window ──────────────────────────────────────────────────────────────
    def _build(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(t("product"))
        self.root.configure(bg=VOID)
        self.root.overrideredirect(True)
        self.root.geometry(self.ui_state.get("geometry") or "+60+60")
        self.root.attributes("-topmost", bool(self.ui_state.get("pinned", True)))

        outer = tk.Frame(self.root, bg=BORDER, padx=1, pady=1)
        outer.pack(fill="both", expand=True)
        shell = tk.Frame(outer, bg=BG)
        shell.pack(fill="both", expand=True)

        titlebar = tk.Frame(shell, bg=VOID, height=32)
        titlebar.pack(fill="x")
        titlebar.pack_propagate(False)

        self.sky = Starfield(titlebar, height=32, title=t("title"),
                             subtitle=(t("subtitle"), t("subtitle_short")))
        self.sky.pack(side="left", fill="both", expand=True)

        buttons = [("✕", self._close, "close", t("tip_close"), RED)]
        if self.tray:
            buttons.append(("▁", self._hide_to_tray, "tray", t("tip_tray"), ACCENT))
        buttons.append(("▭", self._toggle_compact, "compact", t("tip_compact"), ACCENT))
        buttons.append(("📌", self._toggle_pin, "pin", t("tip_pin"), GOOD))

        for text, command, name, tip, hot in buttons:
            button = tk.Label(titlebar, text=text, bg=VOID, fg=MUTED, font=F_MAIN,
                              cursor="hand2", padx=8)
            button.pack(side="right", fill="y")
            button.bind("<Button-1>", lambda _e, c=command: c())
            button.bind("<Enter>", lambda e, c=hot: e.widget.configure(fg=c))
            button.bind("<Leave>", lambda e, n=name: self._cool_button(e.widget, n))
            hint = Tooltip(button, tip)
            if name == "pin":
                self.pin_button = button
            elif name == "compact":
                self.compact_button, self.compact_tip = button, hint

        for widget in (titlebar, self.sky):
            widget.bind("<Button-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)

        self.horizon = Horizon(shell)
        self.horizon.pack(fill="x")

        self.body = tk.Frame(shell, bg=BG)
        self.body.pack(fill="both", expand=True)
        self.viewport = tk.Canvas(self.body, bg=BG, highlightthickness=0, bd=0,
                                  width=1, height=1)
        self.viewport.pack(fill="both", expand=True, padx=8, pady=(4, 0))
        self.content = tk.Frame(self.viewport, bg=BG)
        self._content_id = self.viewport.create_window((0, 0), window=self.content,
                                                       anchor="nw")
        self.viewport.bind(
            "<Configure>",
            lambda e: self.viewport.itemconfigure(self._content_id, width=e.width))
        self.root.bind("<MouseWheel>", self._on_wheel)

        self.footer = tk.Frame(self.body, bg=BG, height=30)
        self.footer.pack(fill="x", padx=8, pady=(4, 8))
        self.status = tk.Label(self.footer, text="", bg=BG, fg=DIM, font=F_TINY)
        self.status.pack(side="right", padx=(0, 4))
        refresh = tk.Label(self.footer, text="⟳", bg=BG, fg=MUTED, font=F_MAIN,
                           cursor="hand2", padx=6)
        refresh.pack(side="right")
        refresh.bind("<Button-1>", lambda _e: self._request("refresh"))
        refresh.bind("<Enter>", lambda e: e.widget.configure(fg=ACCENT))
        refresh.bind("<Leave>", lambda e: e.widget.configure(fg=MUTED))
        Tooltip(refresh, t("tip_refresh"))
        self.plan_label = tk.Label(self.footer, text="", bg=BG, fg=DIM, font=F_TINY)
        self.plan_label.pack(side="left")

        self._build_grips()
        self._sync_pin()
        self._sync_compact()
        self.root.minsize(COMPACT_MIN[0], 32)
        self.root.deiconify()
        self.root.update_idletasks()
        chrome.prefer_round_corners(self.root.winfo_id())
        self._pull_on_screen()

    # ── resizing ────────────────────────────────────────────────────────────
    def _build_grips(self):
        self.grips = []
        for axis, options in (
            ("x", {"relx": 1.0, "rely": 0.0, "y": 34, "anchor": "ne", "width": GRIP,
                   "relheight": 1.0, "height": -34}),
            ("y", {"relx": 0.0, "rely": 1.0, "anchor": "sw", "height": GRIP,
                   "relwidth": 1.0}),
            ("xy", {"relx": 1.0, "rely": 1.0, "anchor": "se", "width": 13,
                    "height": 13}),
        ):
            cursor = {"x": "sb_h_double_arrow", "y": "sb_v_double_arrow",
                      "xy": "sizing"}[axis]
            if axis == "xy":
                grip = tk.Canvas(self.root, bg=BG, cursor=cursor, width=13, height=13,
                                 highlightthickness=0, bd=0)
                for offset in (2, 6, 10):
                    grip.create_line(12 - offset, 12, 12, 12 - offset,
                                     fill=mix(BG, ACCENT, 0.45))
            else:
                grip = tk.Frame(self.root, bg=VOID, cursor=cursor)
            grip.bind("<Button-1>", lambda e, a=axis: self._resize_start(e, a))
            grip.bind("<B1-Motion>", self._resize_move)
            grip.bind("<ButtonRelease-1>", lambda _e: self._resize_end())
            self.grips.append((grip, options))

    def _sync_grips(self):
        for grip, options in self.grips:
            if self.compact:
                grip.place(**options)
                tk.Misc.lift(grip)
            else:
                grip.place_forget()

    def _resize_start(self, event, axis: str):
        self._resize_axis = axis
        self._resize_from = (event.x_root, event.y_root)
        self._resize_size = (self.root.winfo_width(), self.root.winfo_height())

    def _resize_move(self, event):
        if not self.compact:
            return
        width, height = self._resize_size
        if "x" in self._resize_axis:
            width += event.x_root - self._resize_from[0]
        if "y" in self._resize_axis:
            height += event.y_root - self._resize_from[1]
        try:
            left, top, right, bottom = screens.work_area(
                self.root.winfo_x(), self.root.winfo_y(), width, height)
            ceiling = (right - left, bottom - top)
        except OSError:
            ceiling = (2000, 2000)
        width = max(COMPACT_MIN[0], min(width, ceiling[0]))
        height = max(COMPACT_MIN[1], min(height, ceiling[1]))

        before = self._compact_layout()
        self.compact_size = (width, height)
        self.root.geometry(f"{width}x{height}+{self.root.winfo_x()}+{self.root.winfo_y()}")
        if self._compact_layout() != before:
            self._render()
        else:
            self._shape = (width, height)
            chrome.round_window(self.root.winfo_id(), width, height, CORNER_RADIUS)

    def _resize_end(self):
        if not self.compact or not self.compact_size:
            return
        self.ui_state["compact_size"] = "{}x{}".format(*self.compact_size)
        self._save_ui()
        self._render()

    def _cool_button(self, widget, name: str):
        if name == "pin":
            self._sync_pin()
        elif name == "compact":
            widget.configure(fg=ACCENT if self.compact else MUTED)
        else:
            widget.configure(fg=MUTED)

    def _button(self, master, text, command, primary=False, small=False):
        background = ACCENT if primary else CARD
        fg = "#1a0d05" if primary else TEXT
        button = tk.Label(master, text=text, bg=background, fg=fg,
                          font=F_SMALL if small else F_MAIN,
                          padx=8 if small else 12, pady=3 if small else 5,
                          cursor="hand2")
        hover = mix(background, "#ffffff", 0.25)
        button.bind("<Button-1>", lambda _e: command())
        button.bind("<Enter>", lambda e: e.widget.configure(bg=hover))
        button.bind("<Leave>", lambda e: e.widget.configure(bg=background))
        return button

    def _drag_start(self, event):
        self._drag_from = (event.x_root, event.y_root)
        self._win_from = (self.root.winfo_x(), self.root.winfo_y())

    def _drag_move(self, event):
        self.root.geometry(
            f"+{self._win_from[0] + event.x_root - self._drag_from[0]}"
            f"+{self._win_from[1] + event.y_root - self._drag_from[1]}")

    def _toggle_pin(self):
        pinned = not bool(self.root.attributes("-topmost"))
        self.root.attributes("-topmost", pinned)
        self.ui_state["pinned"] = pinned
        self._sync_pin()
        self._save_ui()

    def _sync_pin(self):
        pinned = bool(self.root.attributes("-topmost"))
        self.pin_button.configure(fg=GOOD if pinned else DIM)
        if self.tray:
            self.tray.set_pinned(pinned)

    def _saved_compact_size(self) -> tuple[int, int] | None:
        raw = str(self.ui_state.get("compact_size") or "")
        try:
            width, height = (int(part) for part in raw.split("x", 1))
        except ValueError:
            return None
        return max(width, COMPACT_MIN[0]), max(height, COMPACT_MIN[1])

    def _toggle_compact(self):
        self._remember_position()
        self.compact = not self.compact
        self.ui_state["compact"] = self.compact
        self._sync_compact()
        remembered = self.ui_state.get(self._position_key())
        if remembered:
            self.root.geometry(remembered)
            self._restored = True
        self._save_ui()
        self._render()

    def _sync_compact(self):
        self.compact_button.configure(text="▤" if self.compact else "▭",
                                      fg=ACCENT if self.compact else MUTED)
        self.compact_tip.text = t("tip_expand") if self.compact else t("tip_compact")
        if self.compact:
            self.footer.pack_forget()
            self._width = MIN_WIDTH
        else:
            self.footer.pack(fill="x", padx=8, pady=(4, 8))
        self._sync_grips()

    def _position_key(self) -> str:
        return "geometry_compact" if self.compact else "geometry_full"

    def _remember_position(self):
        position = f"+{self.root.winfo_x()}+{self.root.winfo_y()}"
        self.ui_state[self._position_key()] = position
        self.ui_state["geometry"] = position

    def _save_ui(self):
        self._remember_position()
        with contextlib.suppress(OSError):
            config.write_json(config.UI_FILE, self.ui_state)

    def _pull_on_screen(self):
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        width = self.root.winfo_width() or MIN_WIDTH
        height = self.root.winfo_height() or 120
        moved_x, moved_y = screens.on_screen(x, y, width, height)
        if (moved_x, moved_y) != (x, y):
            self.root.geometry(f"+{moved_x}+{moved_y}")
            self.ui_state["geometry"] = f"+{moved_x}+{moved_y}"

    # ── tray ────────────────────────────────────────────────────────────────
    def _start_tray(self):
        labels = {"show": t("tray_show"), "pin": t("tray_pin"),
                  "refresh": t("tray_refresh"), "restart": t("tray_restart"),
                  "quit": t("tray_quit")}
        icon = tray_module.Tray(lambda name: self.results.put(("tray", name)), labels)
        icon.set_pinned(bool(self.ui_state.get("pinned", True)))
        return icon if icon.start() else None

    def _hide_to_tray(self):
        if not self.tray:
            return
        first_time = not self.ui_state.get("tray_hint_shown")
        self.ui_state["tray_hint_shown"] = True
        self._save_ui()
        self.hidden = True
        self.root.withdraw()
        if first_time:
            self.tray.notify(t("product"), t("tray_hint"))

    def _on_tray(self, name: str):
        if name == "show":
            self._show_window()
        elif name == "pin":
            self._toggle_pin()
        elif name == "refresh":
            self._request("refresh")
        elif name == "restart":
            self._restart_process()
        elif name == "quit":
            self._close()

    def _sync_tray(self):
        """The icon is a gauge of the limit closest to being spent."""
        if not self.tray:
            return
        state = self.state or {}
        limits = state.get("limits") or []
        if not limits:
            self.tray.update(0.0, MUTED, t("tray_tip_signed_out")[:127])
            return
        worst = max(limit["used"] for limit in limits)
        lines = [f"{limit_label(limit['label'])}: {limit['used'] * 100:.0f}% "
                 f"· {reset_stamp(limit['reset'])}".strip(" ·")
                 for limit in limits]
        spent = (state.get("tokens") or {}).get("session")
        if spent and spent.get("turns"):
            lines.append(f"5h: ↑{tokens.human(self._sent(spent))} "
                         f"↓{tokens.human(spent['received'])}")
        self.tray.update(worst, spent_color(worst), "\n".join(lines)[:127])

    def _show_window(self):
        def show():
            self.hidden = False
            self.root.deiconify()
            self.root.update_idletasks()
            self.root.geometry(self.ui_state.get("geometry")
                               or f"+{self.root.winfo_x()}+{self.root.winfo_y()}")
            self._pull_on_screen()
            self.root.lift()
            self.root.attributes("-topmost", True)
            with contextlib.suppress(tk.TclError):
                self.root.focus_force()
            if not self.ui_state.get("pinned", True):
                self.root.after(4000, lambda: self.root.attributes("-topmost", False))
        self.root.after(0, show)

    def raise_window(self):
        self.results.put(("tray", "show"))

    def _close(self):
        self._save_ui()
        self._stop.set()
        for timer in self._timers.values():
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(timer)
        self._timers.clear()
        with contextlib.suppress(tk.TclError, AttributeError):
            self.sky.stop()
        if self.tray:
            self.tray.stop()
        if self._worker_thread.is_alive():
            self._worker_thread.join(1.0)
        self.root.destroy()

    # ── background work ─────────────────────────────────────────────────────
    def _request(self, action, payload=None):
        self.busy_text = t("refreshing") if action == "refresh" else None
        self._render()
        self.commands.put((action, payload))

    def _worker(self, generation: int):
        """
        The polling loop. One per generation, so a stuck one can be replaced.

        The widget this replaces would go quiet without saying so — its process
        alive, its poller stopped, its numbers hours old and looking current.
        That is the failure being designed against here: the loop marks the time
        of every finished attempt, and the watchdog on the Tk side starts a new
        generation when those marks stop coming. An abandoned thread cannot
        speak, because the generation it was born with no longer matches.
        """
        while not self._stop.is_set() and generation == self._generation:
            try:
                action, _payload = self.commands.get(timeout=0.5)
            except queue.Empty:
                continue
            if action != "refresh":
                continue
            try:
                state = api.collect_state()
            except Exception as exc:  # a blip must not kill the widget
                state = {"limits": [], "spend": None, "error": str(exc)[:140],
                         "account": None, "fetched_at": datetime.now(timezone.utc)}
            self._last_attempt = time.time()
            if generation == self._generation:
                self.results.put(("state", state))

    def _start_worker(self):
        self._generation += 1
        self._last_attempt = time.time()
        generation = self._generation
        self._worker_thread = threading.Thread(
            target=self._worker, args=(generation,), daemon=True,
            name=f"claude-usage-worker-{generation}")
        self._worker_thread.start()

    def _watchdog(self):
        """
        Notice a poller that has stopped polling, and replace it.

        A refresh that has neither finished nor failed for several intervals is
        not slow, it is gone — a socket wedged past its timeout, a thread lost to
        something upstream. Rather than leaving stale figures on screen looking
        live, the loop is restarted and the card says how old the numbers are.
        """
        if self._stop.is_set():
            return
        stall = time.time() - self._last_attempt
        if stall > max(self.refresh_seconds * 3, 300):
            self._restarts += 1
            self._start_worker()
            self.commands.put(("refresh", None))
            self._render()
        self._timers["watchdog"] = self.root.after(15000, self._watchdog)

    def _restart_process(self):
        """
        Relaunch the widget from scratch — the last resort, from the tray.

        Frozen, that is the executable itself; from source, the interpreter with
        the same arguments. Either way the new process takes the singleton port
        the moment this one lets it go, so the two never overlap.
        """
        if getattr(sys, "frozen", False):
            command = [sys.executable]
        else:
            command = [sys.executable, "-m", "claude_usage", "widget"]
        try:
            subprocess.Popen(command, close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        except OSError:
            return
        self._close()

    def _drain(self):
        try:
            while True:
                kind, payload = self.results.get_nowait()
                if kind == "state":
                    self.state = payload
                    if payload.get("limits") and not payload.get("error"):
                        self.last_good = payload
                        self._last_success = time.time()
                    self.busy_text = None
                    self.seconds_left = self.refresh_seconds
                    self._sync_tray()
                    self.horizon.flash()
                elif kind == "tray":
                    self._on_tray(payload)
                    continue
                self._render()
        except queue.Empty:
            pass
        if not self._stop.is_set():
            self._timers["drain"] = self.root.after(150, self._drain)

    def _tick(self):
        if self._stop.is_set():
            return
        self.seconds_left -= 1
        if self.seconds_left <= 0 and not self.busy_text:
            self.seconds_left = self.refresh_seconds
            self.commands.put(("refresh", None))
        for label, reset in self.countdowns:
            with contextlib.suppress(tk.TclError):
                label.configure(text=human_left(reset))
        if not self.busy_text:
            self.status.configure(text=t("next_refresh", seconds=self.seconds_left))
        if not self.hidden:
            self._pull_on_screen()
        self._timers["tick"] = self.root.after(1000, self._tick)

    def _on_wheel(self, event):
        if not self._scrollable:
            return
        with contextlib.suppress(tk.TclError):
            self.viewport.yview_scroll(-1 if event.delta > 0 else 1, "units")
            self._draw_thumb()

    def _draw_thumb(self):
        with contextlib.suppress(tk.TclError):
            self.viewport.delete("thumb")
            if not self._scrollable:
                return
            first, last = self.viewport.yview()
            height = self.viewport.winfo_height()
            width = self.viewport.winfo_width()
            self.viewport.create_rectangle(width - 3, round(first * height) + 1,
                                           width - 1, round(last * height) - 1,
                                           fill=mix(BG, ACCENT, 0.45), outline="",
                                           tags="thumb")

    # ── rendering ───────────────────────────────────────────────────────────
    @staticmethod
    def _sent(figures: dict) -> int:
        """
        What actually went up the wire this window.

        Claude Code sends almost everything as cache writes, so counting only
        `input_tokens` would report a few hundred tokens for an afternoon's
        work. Cache reads stay separate — they are what the window is reusing,
        not what it sent.
        """
        return int(figures.get("sent", 0)) + int(figures.get("cache_new", 0))

    def _render(self):
        for child in self.content.winfo_children():
            child.destroy()
        self.countdowns.clear()

        state = self.state
        if state is None:
            tk.Label(self.content, text=self.busy_text or "…", bg=BG, fg=MUTED,
                     font=F_MAIN, pady=18).pack()
            self._fit()
            return

        error = state.get("error")
        if error in ("signed_out", "expired"):
            self._render_message(t(error))
            self._fit()
            return

        limits = state.get("limits") or []
        if not limits and self.last_good:
            state = self.last_good
            limits = state.get("limits") or []

        if error == "offline":
            self._render_note(t("offline"))
        elif error:
            self._render_note(error)

        # Figures older than a couple of intervals are labelled as old. The
        # widget this replaces showed hours-stale numbers in the same font as
        # fresh ones, which is the whole reason it needed a repair button.
        stale = self._staleness()
        if stale is not None:
            self._render_note(t("last_good", age=human_age(stale)))

        if self.compact:
            self._render_compact_view(state)
        else:
            for limit in limits:
                self._render_limit(limit, state)
            self._render_spend(state)
            self._render_context(state)

        account = state.get("account") or {}
        if account.get("plan"):
            self.plan_label.configure(text=t("plan", plan=account["plan"],
                                             tier=account.get("tier", "")))
        if self.busy_text:
            self.status.configure(text=self.busy_text)
        self._fit()

    def _fit(self):
        self.root.update_idletasks()
        x, y = self.root.winfo_x(), self.root.winfo_y()
        wanted = self.content.winfo_reqwidth() + 16
        chosen = self.compact_size if self.compact else None
        if chosen:
            width = chosen[0]
        elif self.compact:
            width = max(self.root.winfo_reqwidth(), wanted, COMPACT_WIDTH)
        else:
            width = max(self.root.winfo_reqwidth(), wanted, MIN_WIDTH, self._width)
            self._width = width

        self.viewport.configure(height=1)
        self.root.update_idletasks()
        furniture = self.root.winfo_reqheight() - 1
        listing = self.content.winfo_reqheight()
        try:
            _left, top, _right, bottom = screens.work_area(x, y, width,
                                                           listing + furniture)
            room = bottom - top - 16
        except OSError:
            room = listing + furniture

        visible = (max(chosen[1] - furniture, 40) if chosen
                   else max(min(listing, room - furniture), 60))
        self._scrollable = visible < listing
        self.viewport.configure(height=visible, scrollregion=(0, 0, width, listing))
        if not self._scrollable:
            self.viewport.yview_moveto(0)
        self.root.update_idletasks()
        self._draw_thumb()
        height = furniture + visible

        resized = (width, height) != self._shape
        if resized:
            if self._shape != (0, 0) and not self._restored:
                x, y = screens.anchored(x, y, *self._shape, width, height)
            x, y = screens.fit(x, y, width, height)
            self._restored = False
            self.ui_state[self._position_key()] = f"+{x}+{y}"
            self.ui_state["geometry"] = f"+{x}+{y}"

        self.root.geometry(f"{width}x{height}+{x}+{y}")
        if resized:
            self._shape = (width, height)
            self.root.update_idletasks()
            chrome.round_window(self.root.winfo_id(), width, height, CORNER_RADIUS)

    def _card(self, master, bg: str, border: str, accent: str | None = None):
        frame = tk.Frame(master, bg=bg, highlightbackground=border, highlightthickness=1)
        if accent:
            tk.Frame(frame, bg=accent, width=2).pack(side="left", fill="y")
        inner = tk.Frame(frame, bg=bg)
        inner.pack(side="left", fill="both", expand=True)
        return frame, inner

    def _render_message(self, text: str):
        outer, box = self._card(self.content, CARD, BORDER, WARN)
        outer.pack(fill="x", pady=6)
        tk.Label(box, text=text, bg=CARD, fg=MUTED, font=F_MAIN, justify="left",
                 wraplength=280, padx=12, pady=14).pack(anchor="w")

    def _staleness(self) -> int | None:
        """Seconds since the last good answer, once that is worth saying."""
        if self._last_success is None:
            return None
        age = time.time() - self._last_success
        return int(age) if age > max(self.refresh_seconds * 2.5, 240) else None

    def _render_note(self, text: str):
        tk.Label(self.content, text=text, bg=BG, fg=WARN, font=F_TINY,
                 wraplength=280, justify="left").pack(anchor="w", pady=(0, 3))

    def _render_limit(self, limit: dict, state: dict):
        """One card per limit: the number, the meter, the trail and the tokens."""
        active = limit.get("active")
        bg = CARD_ACTIVE if active else CARD
        outer, card = self._card(self.content, bg,
                                 mix(BORDER, ACCENT, 0.5) if active else BORDER,
                                 ACCENT if active else None)
        outer.pack(fill="x", pady=3)

        used = limit["used"]
        header = tk.Frame(card, bg=bg)
        header.pack(fill="x", padx=10, pady=(7, 2))
        tk.Label(header, text=limit_label(limit["label"]), bg=bg,
                 fg=TEXT if active else MUTED, font=F_TITLE).pack(side="left")
        tk.Label(header, text=f"{used * 100:.0f}%", bg=bg, fg=spent_color(used),
                 font=F_BIG).pack(side="right")

        bar = Bar(card, bg=bg)
        bar.pack(fill="x", padx=10, pady=(1, 2))
        bar.set(used)

        row = tk.Frame(card, bg=bg)
        row.pack(fill="x", padx=10)
        tk.Label(row, text=t("resets_at"), bg=bg, fg=MUTED, font=F_SMALL).pack(side="left")
        countdown = tk.Label(row, text=human_left(limit["reset"]), bg=bg,
                             fg=mix(MUTED, ACCENT, 0.4), font=F_SMALL)
        countdown.pack(side="left", padx=(6, 0))
        if limit["reset"]:
            self.countdowns.append((countdown, limit["reset"]))
        tk.Label(row, text=reset_stamp(limit["reset"]), bg=bg, fg=TEXT,
                 font=F_MONO).pack(side="right")

        trail = (state.get("history") or {}).get(limit["kind"]) or []
        spark = Spark(card, bg=bg)
        spark.set(trail)
        if spark.worth_drawing():
            spark.pack(fill="x", padx=10, pady=(3, 0))
            rate = history.rate(limit["kind"])
            if rate is not None and rate > 0.05:
                note = t("burn", rate=f"{rate:.1f}")
                spent_by = history.eta(limit["kind"], used)
                if spent_by and (not limit["reset"] or spent_by < limit["reset"]):
                    note += " · " + t("eta", when=reset_stamp(spent_by, with_day=False))
                tk.Label(card, text=note, bg=bg, fg=DIM, font=F_TINY,
                         anchor="e").pack(fill="x", padx=10)
        else:
            spark.destroy()

        figures = (state.get("tokens") or {}).get(limit["kind"])
        if figures and figures.get("turns"):
            row = tk.Frame(card, bg=bg)
            row.pack(fill="x", padx=10, pady=(3, 0))
            tk.Label(row, text=t("tokens"), bg=bg, fg=MUTED, font=F_SMALL,
                     width=8, anchor="w").pack(side="left")
            tk.Label(row, text=f"↑ {tokens.human(self._sent(figures))}", bg=bg,
                     fg=GOOD, font=F_MONO, width=9, anchor="w").pack(side="left")
            tk.Label(row, text=f"↓ {tokens.human(figures['received'])}", bg=bg,
                     fg=ACCENT, font=F_MONO, width=9, anchor="w").pack(side="left")
            tk.Label(row, text=f"{figures['turns']}×", bg=bg, fg=DIM,
                     font=F_TINY).pack(side="right")

        tk.Frame(card, bg=bg, height=7).pack()

    def _render_spend(self, state: dict):
        spend = state.get("spend")
        if not spend:
            return
        outer, card = self._card(self.content, CARD, BORDER, SECOND)
        outer.pack(fill="x", pady=3)
        header = tk.Frame(card, bg=CARD)
        header.pack(fill="x", padx=10, pady=(7, 2))
        tk.Label(header, text=t("spend"), bg=CARD, fg=MUTED,
                 font=F_TITLE).pack(side="left")
        tk.Label(header, text=f"{spend['used']:.2f} / {spend['limit']:.0f} "
                             f"{spend['currency']}", bg=CARD, fg=TEXT,
                 font=F_MONO).pack(side="right")
        bar = Bar(card, bg=CARD)
        bar.pack(fill="x", padx=10, pady=(1, 8))
        bar.set(spend["fraction"])

    def _render_context(self, state: dict):
        context = tokens.context_depth()
        if not context:
            return
        used = context["used"]
        limit = context_limit(used)
        outer, card = self._card(self.content, CARD, BORDER, SECOND)
        outer.pack(fill="x", pady=3)
        row = tk.Frame(card, bg=CARD)
        row.pack(fill="x", padx=10, pady=(7, 1))
        tk.Label(row, text=t("context"), bg=CARD, fg=MUTED, font=F_TITLE,
                 width=8, anchor="w").pack(side="left")
        tk.Label(row, text=f"{tokens.human(used)} / {tokens.human(limit)}", bg=CARD,
                 fg=spent_color(used / limit), font=F_MONO).pack(side="right")
        bar = Bar(card, bg=CARD)
        bar.pack(fill="x", padx=10, pady=(1, 2))
        bar.set(used / limit)

        note = context.get("model") or ""
        age = int(context.get("age", 0))
        if age > 900:
            note = f"{note} · {t('context_idle', age=human_age(age))}".strip(" ·")
        tk.Label(card, text=note, bg=CARD, fg=DIM, font=F_TINY,
                 anchor="w").pack(fill="x", padx=10, pady=(0, 7))

    # ── compact ─────────────────────────────────────────────────────────────
    def _compact_layout(self) -> str:
        width, height = self.compact_size or (COMPACT_WIDTH, COMPACT_HEIGHT)
        return "row" if height < 128 and width > 300 else "column"

    def _render_compact_view(self, state: dict):
        limits = state.get("limits") or []
        if not limits:
            self._render_message(t("signed_out"))
            return
        outer, box = self._card(self.content, CARD_ACTIVE, mix(BORDER, ACCENT, 0.5), ACCENT)
        outer.pack(fill="both", expand=True, pady=(2, 2))
        if self._compact_layout() == "row":
            self._compact_row(box, state, limits)
        else:
            self._compact_column(box, state, limits)
        for widget in (outer, box):
            widget.bind("<Button-1>", lambda _e: self._toggle_compact())

    @staticmethod
    def _leading(limits: list[dict]) -> dict:
        """The limit worth the big number: the one closest to being spent."""
        return max(limits, key=lambda limit: limit["used"])

    @staticmethod
    def _others(limits: list[dict], _lead: dict) -> list[dict]:
        """
        Every limit gets a meter, the leading one included.

        Dropping it saved a line and cost the reading: a bare percentage over a
        row of bars makes the session look like the one limit with no meter,
        and the two are compared by their bars, not by their numbers.
        """
        return limits

    def _compact_column(self, box, state: dict, limits: list[dict]):
        # No headline number: every limit below carries its own percentage
        # beside its own meter, and the leading one repeated in a larger font
        # said the same thing twice at the cost of the tallest line here.
        lead = self._leading(limits)
        row = tk.Frame(box, bg=CARD_ACTIVE)
        row.pack(fill="x", padx=10, pady=(7, 3))
        tk.Label(row, text=t("resets_at"), bg=CARD_ACTIVE, fg=MUTED,
                 font=F_SMALL).pack(side="left")
        countdown = tk.Label(row, text=human_left(lead["reset"]), bg=CARD_ACTIVE,
                             fg=mix(MUTED, ACCENT, 0.4), font=F_SMALL)
        countdown.pack(side="left", padx=(6, 0))
        if lead["reset"]:
            self.countdowns.append((countdown, lead["reset"]))
        tk.Label(row, text=reset_stamp(lead["reset"]), bg=CARD_ACTIVE, fg=TEXT,
                 font=F_MONO).pack(side="right")

        # The leading limit is already the big number above; repeating it here
        # would spend a line saying nothing new.
        for limit in self._others(limits, lead):
            line = tk.Frame(box, bg=CARD_ACTIVE)
            line.pack(fill="x", padx=10, pady=1)
            tk.Label(line, text=limit_label(limit["label"]), bg=CARD_ACTIVE, fg=MUTED,
                     font=F_SMALL, width=12, anchor="w").pack(side="left")
            tk.Label(line, text=f"{limit['used'] * 100:.0f}%", bg=CARD_ACTIVE,
                     fg=spent_color(limit["used"]), font=F_TITLE, width=5,
                     anchor="e").pack(side="right")
            bar = Bar(line, width=60, bg=CARD_ACTIVE)
            bar.pack(side="left", fill="x", expand=True, padx=(0, 7))
            bar.set(limit["used"])

        figures = (state.get("tokens") or {}).get("session")
        if figures and figures.get("turns"):
            line = tk.Frame(box, bg=CARD_ACTIVE)
            line.pack(fill="x", padx=10, pady=(3, 0))
            tk.Label(line, text=t("tokens"), bg=CARD_ACTIVE, fg=MUTED, font=F_SMALL,
                     width=12, anchor="w").pack(side="left")
            tk.Label(line, text=f"↑ {tokens.human(self._sent(figures))}",
                     bg=CARD_ACTIVE, fg=GOOD, font=F_MONO).pack(side="left")
            tk.Label(line, text=f"↓ {tokens.human(figures['received'])}",
                     bg=CARD_ACTIVE, fg=ACCENT, font=F_MONO).pack(side="left", padx=(8, 0))

        tk.Frame(box, bg=CARD_ACTIVE, height=5).pack()
        self._compact_footer()

    def _compact_row(self, box, state: dict, limits: list[dict]):
        strip = tk.Frame(box, bg=CARD_ACTIVE)
        strip.pack(fill="both", expand=True, padx=2, pady=4)

        back = tk.Label(strip, text="▤", bg=CARD_ACTIVE, fg=MUTED, font=F_MAIN,
                        cursor="hand2", padx=4)
        back.pack(side="right", fill="y")
        back.bind("<Button-1>", lambda _e: self._toggle_compact())
        back.bind("<Enter>", lambda e: e.widget.configure(fg=ACCENT))
        back.bind("<Leave>", lambda e: e.widget.configure(fg=MUTED))
        Tooltip(back, t("tip_expand"))

        lead = self._leading(limits)
        middle = tk.Frame(strip, bg=CARD_ACTIVE)
        middle.pack(side="left", fill="both", expand=True, padx=(6, 0))
        for limit in self._others(limits, lead):
            line = tk.Frame(middle, bg=CARD_ACTIVE)
            line.pack(fill="x", pady=1)
            tk.Label(line, text=limit_label(limit["label"])[:9], bg=CARD_ACTIVE,
                     fg=MUTED, font=F_TINY, width=8, anchor="w").pack(side="left")
            tk.Label(line, text=f"{limit['used'] * 100:.0f}%", bg=CARD_ACTIVE,
                     fg=spent_color(limit["used"]), font=F_TITLE, width=5,
                     anchor="e").pack(side="right")
            bar = Bar(line, width=50, bg=CARD_ACTIVE)
            bar.pack(side="left", fill="x", expand=True, padx=(0, 6))
            bar.set(limit["used"])

        right = tk.Frame(strip, bg=CARD_ACTIVE)
        right.pack(side="left", fill="y", padx=(8, 4))
        countdown = tk.Label(right, text=human_left(lead["reset"]), bg=CARD_ACTIVE,
                             fg=mix(MUTED, ACCENT, 0.4), font=F_SMALL, anchor="e")
        countdown.pack(anchor="e")
        if lead["reset"]:
            self.countdowns.append((countdown, lead["reset"]))
        tk.Label(right, text=reset_stamp(lead["reset"]), bg=CARD_ACTIVE, fg=TEXT,
                 font=F_MONO, anchor="e").pack(anchor="e")

        if (self.compact_size or (0, 0))[1] < 108:
            return
        figures = (state.get("tokens") or {}).get("session")
        if figures and figures.get("turns"):
            tk.Label(right, text=f"↑ {tokens.human(self._sent(figures))}  "
                                 f"↓ {tokens.human(figures['received'])}",
                     bg=CARD_ACTIVE, fg=MUTED, font=F_MONO, anchor="e").pack(anchor="e")

    def _compact_footer(self):
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x", pady=(3, 5))
        self._button(row, t("expand_all"), self._toggle_compact,
                     small=True).pack(side="left")
        if self.tray:
            hide = tk.Label(row, text="▁", bg=BG, fg=MUTED, font=F_MAIN,
                            cursor="hand2", padx=6)
            hide.pack(side="right")
            hide.bind("<Button-1>", lambda _e: self._hide_to_tray())
            hide.bind("<Enter>", lambda e: e.widget.configure(fg=ACCENT))
            hide.bind("<Leave>", lambda e: e.widget.configure(fg=MUTED))
            Tooltip(hide, t("tip_tray"))

    def run(self):
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.mainloop()


def main() -> int:
    lock = Singleton()
    if not lock.acquire():
        Singleton.poke()  # already running — surface that window instead
        return 0
    widget = Widget()
    lock.on_raise = widget.raise_window
    widget.run()
    return 0
