"""M8 serial protocol: SLIP framing, screen model, device connection.

Protocol as used by m8c (github.com/laamaa/m8c):
  host -> M8: 'E' enable display, 'R' redraw, 'D' disconnect,
              'C' <mask> controller state, 'K' <note> <vel> keyjazz ('K' 0xFF = off)
  M8 -> host: SLIP frames; 0xFE rect, 0xFD char, 0xFC scope, 0xFB joypad, 0xFF sysinfo
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field

KEYS = {
    "LEFT": 1 << 7, "UP": 1 << 6, "DOWN": 1 << 5, "SHIFT": 1 << 4,
    "PLAY": 1 << 3, "RIGHT": 1 << 2, "OPTION": 1 << 1, "EDIT": 1,
}
ALIASES = {"SELECT": "SHIFT", "START": "PLAY", "OPT": "OPTION",
           "E": "EDIT", "S": "SHIFT", "P": "PLAY", "O": "OPTION",
           "L": "LEFT", "R": "RIGHT", "U": "UP", "D": "DOWN"}
MODIFIERS = KEYS["SHIFT"] | KEYS["OPTION"] | KEYS["EDIT"] | KEYS["PLAY"]
M8_USB_IDS = {(0x16C0, 0x048A), (0x16C0, 0x048B)}
HW = {0: "Headless", 1: "Beta M8", 2: "Production M8", 3: "Production M8 Model:02"}

SLIP_END, SLIP_ESC, SLIP_ESC_END, SLIP_ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def slip_encode(payload: bytes) -> bytes:
    body = payload.replace(bytes([SLIP_ESC]), bytes([SLIP_ESC, SLIP_ESC_ESC]))
    body = body.replace(bytes([SLIP_END]), bytes([SLIP_ESC, SLIP_ESC_END]))
    return bytes([SLIP_END]) + body + bytes([SLIP_END])


class Slip:
    def __init__(self):
        self.buf = bytearray()
        self.esc = False

    def feed(self, data: bytes):
        for b in data:
            if self.esc:
                self.esc = False
                self.buf.append({SLIP_ESC_END: SLIP_END, SLIP_ESC_ESC: SLIP_ESC}.get(b, b))
            elif b == SLIP_ESC:
                self.esc = True
            elif b == SLIP_END:
                if self.buf:
                    yield bytes(self.buf)
                self.buf = bytearray()
            else:
                self.buf.append(b)


def u16(d: bytes, i: int) -> int:
    return d[i] | (d[i + 1] << 8)


def parse_combo(combo: str) -> int:
    m = 0
    for k in combo.upper().replace(" ", "").split("+"):
        k = ALIASES.get(k, k)
        if k not in KEYS:
            raise ValueError(f"unknown key '{k}' in '{combo}'")
        m |= KEYS[k]
    return m


# ----------------------------------------------------------------- screen --

@dataclass
class Cell:
    ch: str
    fg: tuple
    bg: tuple


@dataclass
class Screen:
    chars: dict = field(default_factory=dict)      # (x, y) -> Cell
    bg: tuple = (0, 0, 0)
    last_color: tuple = (0, 0, 0)
    info: str = "unknown"
    font_mode: int = 0
    updated: float = 0.0
    frames: int = 0
    content_updated: float = 0.0          # last change to text/layout (not meters/scope)
    cursor_moved: float = 0.0
    cursor_box: tuple | None = None       # (x0, y0, x1, y1) from the bracket corners
    _bset: list = field(default_factory=list)
    _bcolor: tuple = (0, 0, 0)

    MAIN_W = 272          # right of this is the sidebar (tempo, note monitor, view map)

    def handle(self, f: bytes):
        if not f:
            return
        cmd = f[0]
        if cmd == 0xFD and len(f) == 12:
            x, y = u16(f, 2), u16(f, 4)
            fg, bg = tuple(f[6:9]), tuple(f[9:12])
            if bg == fg:
                bg = self.bg          # M8: equal colors = transparent background
            old = self.chars.get((x, y))
            if f[1] in (0x20, 0):
                changed = self.chars.pop((x, y), None) is not None
            else:
                ch = chr(f[1])
                changed = old is None or old.ch != ch
                self.chars[(x, y)] = Cell(ch, fg, bg)
            # The M8 redraws unchanged text constantly (the '<' row marker, '>' playheads);
            # only a real change of character counts, and markers never do.
            if changed and x < self.MAIN_W and chr(f[1]) not in "<>" and \
                    not (old is not None and old.ch in "<>" and f[1] in (0x20, 0)):
                self.content_updated = time.time()
        elif cmd == 0xFE and len(f) in (5, 8, 9, 12):
            x, y = u16(f, 1), u16(f, 3)
            w = h = 1
            if len(f) in (9, 12):
                w, h = u16(f, 5), u16(f, 7)
            if len(f) == 8:
                self.last_color = tuple(f[5:8])
            elif len(f) == 12:
                self.last_color = tuple(f[9:12])
            if x == 0 and y <= 0 and w >= 320 and h >= 200:
                self.bg = self.last_color
                self.chars.clear()
                self.cursor_box = None
                self._bset = []
                self.content_updated = time.time()
            elif (w <= 3 and h <= 3 and (w == 1 or h == 1)) and 35 < y < 230 and x < self.MAIN_W:
                self._bracket(x, y, w, h, len(f) in (8, 12))
            elif w >= 6 and h >= 6:
                # clear any glyph (~6x9 px drawn inside its 8x10 cell) the rect overlaps
                hit = [k for k in self.chars
                       if k[0] < x + w and x < k[0] + 6 and k[1] < y + h and y < k[1] + 9]
                for k in hit:
                    del self.chars[k]
                if hit:
                    self.content_updated = time.time()
        elif cmd == 0xFF and len(f) == 6:
            self.info = f"{HW.get(f[1], 'Unknown')} fw {f[2]}.{f[3]}.{f[4]}"
            self.font_mode = f[5]
        self.updated = time.time()
        self.frames += 1

    def _bracket(self, x, y, w, h, starts_set):
        """Cursor = 8 small corner rects; a colored set marks the cursor, a black set erases it."""
        if starts_set or not self._bset:
            self._bset = []
            self._bcolor = self.last_color
        self._bset.append((x, y, x + w, y + h))
        if len(self._bset) < 4:
            return
        box = (min(r[0] for r in self._bset), min(r[1] for r in self._bset),
               max(r[2] for r in self._bset), max(r[3] for r in self._bset))
        if self._bcolor == self.bg or self._bcolor == (0, 0, 0):
            cb = self.cursor_box
            if cb and abs(cb[0] - box[0]) <= 2 and abs(cb[1] - box[1]) <= 2:
                self.cursor_box = None
        else:
            if box != self.cursor_box:
                self.cursor_moved = time.time()
                self.content_updated = self.cursor_moved   # param pages: only the cursor moves
            self.cursor_box = box

    def sidebar(self) -> dict:
        """Tempo, per-track note monitor and the highlighted view-map letter."""
        side = {(x, y): c for (x, y), c in self.chars.items() if x >= self.MAIN_W}
        lines: dict[int, list] = {}
        for (x, y), c in sorted(side.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            lines.setdefault(y, []).append((x, c))
        out = {"tempo": None, "notes": {}, "map": None}
        texts = {y: "".join(c.ch for _, c in v) for y, v in lines.items()}
        for y, t in texts.items():
            m = re.search(r"T>?(\d+(?:\.\d+)?)", t)
            if m and out["tempo"] is None:
                out["tempo"] = float(m.group(1))
            m = re.fullmatch(r"([1-8])\s*(\S{3})", t.replace(" ", " ").strip()) or \
                re.fullmatch(r"([1-8])(\S{3})", t.replace(" ", ""))
            if m:
                out["notes"][int(m.group(1))] = m.group(2)
        # view map: the longest all-letters line near the bottom; highlighted letter has a
        # different (brighter) color than its neighbours
        cands = [(y, v) for y, v in lines.items() if y >= 150 and len(v) >= 3
                 and all(c.ch.isalpha() for _, c in v)]
        if cands:
            y, v = max(cands, key=lambda kv: len(kv[1]))
            colors = [c.fg for _, c in v]
            odd = [c.ch for _, c in v if colors.count(c.fg) == 1]
            out["map"] = odd[0] if odd else None
        return out

    def grid(self):
        """Return (rows, highlights) for the main area (sidebar cropped).
        highlights = set[(row, col)] of cells inside the bracket cursor."""
        main = {k: c for k, c in self.chars.items() if k[0] < self.MAIN_W}
        if not main:
            return [], set()
        xs = sorted({k[0] for k in main})
        ys = sorted({k[1] for k in main})
        px = min((b - a for a, b in zip(xs, xs[1:]) if b - a > 2), default=8)
        py = min((b - a for a, b in zip(ys, ys[1:]) if b - a > 4), default=10)
        x0, y0 = 0, ys[0]
        px = 8 if px >= 6 else px
        cells: dict[int, dict[int, str]] = {}
        hl = set()
        cb = self.cursor_box
        for (x, y), c in main.items():
            col, row = round((x - x0) / px), round((y - y0) / py)
            cells.setdefault(row, {})[col] = c.ch
            if cb:
                cx, cy = x + 4, y + 4
                if cb[0] <= cx <= cb[2] and cb[1] <= cy <= cb[3]:
                    hl.add((row, col))
            elif c.bg != self.bg:
                hl.add((row, col))
        rows = []
        for r in range(max(cells) + 1):
            line = cells.get(r, {})
            rows.append("".join(line.get(c, " ") for c in range(max(line, default=-1) + 1)))
        return rows, hl

    def render(self) -> str:
        rows, hl = self.grid()
        if not rows:
            return "(screen empty - try m8_redraw)"
        out = "\n".join(r.rstrip() for r in rows)
        if hl:
            byrow: dict[int, list[int]] = {}
            for r, c in hl:
                byrow.setdefault(r, []).append(c)
            out += "\n\n[highlighted/cursor: " + ", ".join(
                f"row {r} cols {min(cs)}-{max(cs)}" for r, cs in sorted(byrow.items())) + "]"
        return out


# -------------------------------------------------------------- transport --

PORT_BUSY = ("Another program is using the M8 (Claude Code, the Claude desktop app or m8c). "
             "Close it there first.")


def _port_busy(e: Exception) -> bool:
    """Is this the error for a port that another program holds? Windows reports that as
    "access denied"; elsewhere that means missing permissions, and busy is EBUSY."""
    text = str(e)
    if sys.platform == "win32":
        return "PermissionError(13" in text
    return getattr(e, "errno", None) == 16 or "Errno 16" in text


class SerialTransport:
    def __init__(self, port: str | None = None):
        import serial
        import serial.tools.list_ports
        if not port:
            for p in serial.tools.list_ports.comports():
                if (p.vid, p.pid) in M8_USB_IDS:
                    port = p.device
                    break
        if not port:
            raise RuntimeError("No M8 found on USB (16C0:048A/048B). Plugged in? m8c closed?")
        self.name = port
        # write_timeout: if the M8 stops reading, a write fails instead of hanging the
        # whole server forever (seen once: every tool call blocked, CPU idle)
        try:
            self.ser = serial.Serial(port, 115200, timeout=0.05, write_timeout=2.0)
        except serial.SerialException as e:
            if _port_busy(e):
                raise RuntimeError(PORT_BUSY) from e
            raise
        self.ser.reset_input_buffer()

    def read(self) -> bytes:
        return self.ser.read(4096)

    def write(self, b: bytes):
        self.ser.write(b)

    def close(self):
        self.ser.close()


class M8:
    """Connection + screen model. Transport must provide read()/write()/close()."""

    def __init__(self, transport=None, capture_dir: str | None = None):
        self.t = transport
        self.screen = Screen()
        self.lock = threading.Lock()
        self._stop = False
        self.reader = None
        self.no_edit = False        # True while a read-only tool runs: EDIT raises
        self.edits = 0              # controller messages with EDIT down so far
        self.capture = None
        self.gap = float(os.environ.get("M8_KEY_GAP", "0.03"))
        capture_dir = capture_dir or os.environ.get("M8_CAPTURE_DIR")
        if capture_dir:
            os.makedirs(capture_dir, exist_ok=True)
            self.capture = open(os.path.join(capture_dir, f"m8-{int(time.time())}.cap"), "ab")

    # capture format: 1 byte dir ('<' rx, '>' tx, 'T' timestamp), 4 byte len LE, payload.
    # A 'T' record (8-byte float seconds) precedes every tx record.
    def _cap(self, d: bytes, data: bytes):
        if self.capture and data:
            if d == b">":
                import struct
                ts = struct.pack("<d", time.time())
                self.capture.write(b"T" + len(ts).to_bytes(4, "little") + ts)
            self.capture.write(d + len(data).to_bytes(4, "little") + data)
            self.capture.flush()

    @property
    def connected(self):
        return self.t is not None

    def connect(self, transport=None):
        if self.t is None:
            self.t = transport or SerialTransport()
        self._stop = False
        self.reader = threading.Thread(target=self._loop, daemon=True)
        self.reader.start()
        for b in (b"D", b"E", b"R"):
            self.write(b)
            time.sleep(0.05)
        self.wait_quiet(max_wait=1.5)

    def _loop(self):
        slip = Slip()
        while not self._stop:
            try:
                data = self.t.read()
            except Exception as e:
                self.reader_error = repr(e)
                break
            if data:
                self._cap(b"<", data)
                with self.lock:
                    for fr in slip.feed(data):
                        self.screen.handle(fr)
            else:
                time.sleep(0.002)

    def write(self, b: bytes):
        if self.t is None:
            raise RuntimeError("not connected - call m8_connect")
        self._cap(b">", b)
        if self.reader is not None and not self.reader.is_alive() and not self._stop \
                and not getattr(self, "_reconnecting", False):
            # the screen reader died (port error): without it the screen never updates
            if not self._reopen():
                raise RuntimeError(f"M8 screen reader stopped ({getattr(self, 'reader_error', '?')}); "
                                   f"call m8_connect")
        try:
            self.t.write(b)
        except Exception as e:
            # the M8 was unplugged, switched off or restarted: the old port handle is
            # dead. Find the M8 again, reopen it and resend once.
            if getattr(self, "_reconnecting", False) or not self._reopen():
                raise RuntimeError(f"M8 connection lost ({e}). Check it's on and plugged "
                                   f"in, then call m8_connect.") from None
            self.t.write(b)

    def _reopen(self) -> bool:
        if not isinstance(self.t, SerialTransport):
            return False
        self._reconnecting = True
        try:
            self._stop = True
            if self.reader is not None:
                self.reader.join(timeout=0.5)
            try:
                self.t.close()
            except Exception:
                pass
            self.t = None
            for _ in range(3):
                try:
                    new = SerialTransport()
                    break
                except Exception:
                    time.sleep(0.5)
            else:
                return False
            with self.lock:
                self.screen.chars.clear()        # drop the stale screen
                self.screen.cursor_box = None
            self.connect(new)
            return True
        except Exception:
            self.t = None
            return False
        finally:
            self._reconnecting = False

    def alive(self) -> bool:
        """True if a screen redraw request can be written to the M8."""
        try:
            self.write(b"R")
            return True
        except Exception:
            return False

    def controller(self, mask: int):
        if mask & KEYS["EDIT"]:
            if self.no_edit:
                self.write(b"C\x00")
                raise RuntimeError("EDIT blocked: a read-only tool is running")
            self.edits += 1
        self.write(bytes([ord("C"), mask & 0xFF]))

    def press(self, combo: str, hold: float | None = None, gap: float | None = None,
              release_mods_first=False):
        hold = self.gap if hold is None else hold
        gap = self.gap if gap is None else gap
        m = parse_combo(combo)
        mods, rest = m & MODIFIERS, m & ~MODIFIERS
        if not mods or not rest:
            # pure modifier chords (e.g. OPTION+PLAY): press in listed order
            order = [parse_combo(k) for k in combo.upper().replace(" ", "").split("+")]
            acc = 0
            for k in order:
                acc |= k
                self.controller(acc)
                time.sleep(gap)
            time.sleep(hold)
            if release_mods_first and len(order) > 1:
                self.controller(order[-1])     # release the held ones, keep the last
                time.sleep(gap)
            self.controller(0)
            time.sleep(gap)
            return
        self.controller(mods)
        time.sleep(gap)
        self.controller(m)
        time.sleep(hold)
        self.controller(mods)
        time.sleep(gap)
        self.controller(0)
        time.sleep(gap)

    def hold(self, held: str, taps: list[str], peek=None, check=None):
        """Hold the `held` key(s), tap each of `taps` while they stay down, call peek()
        (e.g. to read the screen) before letting go, then release everything.
        The M8 manual uses this for the Effect Help view: hold EDIT, tap DOWN to open it,
        move with the arrows, release EDIT to insert the highlighted command.
        check(combo, held) runs before the held chord and before each tap; if it raises,
        nothing more is pressed and the keys are released."""
        m = 0
        out = None
        try:
            if check is not None:
                check(held, "")
            for k in held.upper().replace(" ", "").split("+"):   # press in the order given
                m |= parse_combo(k)
                self.controller(m)
                time.sleep(self.gap)
            for t in taps:
                k = parse_combo(t)
                if check is not None:
                    check(t, held)
                self.controller(m | k)
                time.sleep(self.gap)
                self.controller(m)
                time.sleep(self.gap)
            if peek is not None:
                out = peek()
        finally:
            self.controller(0)
            time.sleep(self.gap)
        return out

    def keyjazz(self, note: int, vel: int):
        self.write(bytes([ord("K"), note & 0x7F, max(0, min(vel, 127))]))

    def keyjazz_off(self):
        self.write(bytes([ord("K"), 0xFF]))

    def redraw(self):
        with self.lock:
            self.screen.chars.clear()
        self.write(b"R")
        time.sleep(0.2)
        self.wait_quiet()

    def wait_quiet(self, settle: float | None = None, max_wait: float = 1.5):
        """Wait until the text/layout stops changing. Meters, scope and the cursor
        animation keep streaming during playback, so they don't count."""
        settle = max(0.04, self.gap * 2.5) if settle is None else settle
        end = time.time() + max_wait
        while time.time() < end:
            if time.time() - self.screen.content_updated > settle:
                return
            time.sleep(0.01)

    def grid(self):
        self.wait_quiet()
        with self.lock:
            return self.screen.grid()

    def text(self) -> str:
        self.wait_quiet()
        with self.lock:
            return f"[{self.screen.info}]\n{self.screen.render()}"

    def close(self):
        self._stop = True
        if self.t:
            try:
                self.write(b"D")
            except Exception:
                pass
            self.t.close()
        self.t = None
