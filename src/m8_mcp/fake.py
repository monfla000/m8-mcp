"""A small in-memory M8 simulator for tests and offline development.

Implements SONG / CHAIN / PHRASE / INSTRUMENT views, cursor movement, EDIT semantics
(insert, small/large steps, clear, double-tap new), SHIFT view navigation, and renders
the screen with the real serial draw protocol. It is NOT a faithful M8 - just close
enough to exercise the closed-loop UI code."""
from __future__ import annotations

import queue
import threading
import time

from .protocol import KEYS, slip_encode

BG, FG, CUR = (0, 0, 0), (248, 248, 248), (40, 200, 208)
CW, CH = 8, 10
from .ui import KNOWN_FX
# fw 6.6.2 (MACROSYN track): instrument + modulator commands form a second group.
# EDIT+LEFT/RIGHT cycle within a command's group; EDIT+DOWN on an empty cell inserts ARP.
INST_FX = ("VOL PIT FIN OSC TBR COL DEG RED FIL CUT RES AMP LIM PAN DRY SMX SDL SRV "
           "EA1 AT1 HO1 DE1 ET1 EA2 AT2 HO2 DE2 ET2 LA3 LO3 LS3 LF3 LT3 LA4 LO4 LS4 LF4 LT4").split()
FX = list(KNOWN_FX) + INST_FX
FX_GROUPS = [range(0, len(KNOWN_FX)), range(len(KNOWN_FX), len(FX))]
_SEQ = KNOWN_FX[:KNOWN_FX.index("MTT") + 1]
_MIX = KNOWN_FX[KNOWN_FX.index("MTT") + 1:]
_INST = INST_FX[:INST_FX.index("EA1")]
_MODS = INST_FX[INST_FX.index("EA1"):]


def _rows(names, n):
    return [names[i:i + n] for i in range(0, len(names), n)]


# Effect Help view (fw 6.6.4 layout): four sections, only the current one is open
HELP = [("SEQUENCER FX", _rows(_SEQ, 8)), ("CURRENT INSTRUMENT", _rows(_INST, 8)),
        ("INSTRUMENT MODS", _rows(_MODS, 5)), ("MIXER/EFFECTS", _rows(_MIX, 8))]
# on-screen keyboard (hold EDIT on a NAME character), fw 6.6.4 ABC layout
KBD = ["1234567890", "ABCDEFGHIJ", "KLMNOPQRST", "UVWXYZ _-+", "!@#$%^&=()"]
NOTE_OFF = -1
# PROJECT page rows below the NAME: label and the items the cursor can be on (fw 6.6.4)
PROJECT_ITEMS = [("PROJECT", ["LOAD", "SAVE", "NEW"]), ("EXPORT/SHARE", ["RENDER", "BUNDLE"]),
                 ("CLEAR UNUSED", ["PHRASES", "INST/TBL"]), ("SYSTEM", ["SETTINGS", "USB-DRIVE"])]
STATIC = ("MIXER", "PAGE", "MODS", "TABLE", "POOL")     # pages the simulator doesn't edit
# pages an item opens: title and lines (the first line has the cursor)
OPENS = {"LOAD": ["LOAD PROJECT", "/..", "/SONGS"],
         "SAVE": ["SELECT SAVE DIRECTORY", "SAVE TO /SONGS", "/.."],
         "SETTINGS": ["SYSTEM SETTINGS", "FONT 01", "DEFAULTS LOAD"], "RENDER": ["RENDER", "START 00"]}
NOTES = ["C-", "C#", "D-", "D#", "E-", "F-", "F#", "G-", "G#", "A-", "A#", "B-"]


def note_str(n):
    if n == NOTE_OFF:
        return "OFF"
    return "---" if n is None else f"{NOTES[n % 12]}{n // 12}"


class FakeM8:
    def __init__(self, marker_noise: bool = False):
        self.out = queue.Queue()
        self.song = [[None] * 8 for _ in range(256)]
        self.chains = {}       # id -> 16 x [phrase, tsp]
        self.phrases = {}      # id -> 16 x [note, vel, ins, fx1, v1, fx2, v2, fx3, v3]
        self.inst = {"TYPE": "WAVSYNTH", "VOLUME": 0xC0, "PITCH": 0x00, "CUTOFF": 0xFF, "RES": 0x00,
                     "TEMPO": 124.0}
        self.view = "SONG"
        self.cur = {"SONG": [0, 0], "CHAIN": [0, 0], "PHRASE": [0, 0], "INSTRUMENT": [0, 1],
                    "PROJECT": [1, 0],          # [row, character of NAME or item]
                    "MIXER": [0, 0], "PAGE": [0, 0], "MODS": [0, 0], "TABLE": [0, 0],
                    "POOL": [0, 0]}
        self.pool = {0: "WAVSYNTH"}     # INSTRUMENT POOL: number -> name
        self.pool_top = 0
        self.page = None       # open sub-page (browser, prompt...): its lines
        self.message = None    # message at the bottom of the screen
        self.live = False      # LIVE mode of the song view
        self.playing = {}      # track -> song row
        self.dark = False      # a play marker blinks in LIVE mode: now in its dark phase
        self.actions = []      # items confirmed with EDIT, snapshot take/recall
        self.name = [None] * 12
        self.kbd = None        # open on-screen keyboard: [row, col]
        self.kbd_last = [0, 0]
        self.top = 0
        self.chain_id = 0
        self.phrase_id = 0
        self.prev = 0
        self.used_dir = False
        self.last_edit_tap = (0.0, None)
        self.last = {"note": 48, "hex": 0, "fx": 0, "chain": 0, "phrase": 0}
        self.mutes = set()
        self.solo = None
        self.help = None       # open Effect Help view: [section, row, col]
        self.lock = threading.Lock()
        self._render()
        if marker_noise:      # the real M8 redraws its '<' / '>' markers constantly
            def spam():
                f = slip_encode(bytes([0xFD, ord("<"), 0, 0, 60, 0, *FG, *FG]))
                while True:
                    self.out.put(f * 4)
                    time.sleep(0.005)
            threading.Thread(target=spam, daemon=True).start()

    # ---- transport interface
    def read(self):
        try:
            return self.out.get(timeout=0.01)
        except queue.Empty:
            return b""

    def write(self, b: bytes):
        i = 0
        while i < len(b):
            c = chr(b[i])
            if c == "C" and i + 1 < len(b):
                self._controller(b[i + 1])
                i += 2
            elif c == "K":
                if i + 2 < len(b) and b[i + 1] != 0xFF and self.view == "PHRASE" \
                        and self.cur["PHRASE"][1] == 0:       # the M8 records it (omm8, cocopon)
                    self._put(self.cur["PHRASE"][0], 0, b[i + 1])
                    self._render()
                i += 2 if i + 1 < len(b) and b[i + 1] == 0xFF else 3
            else:
                if c == "R":
                    self._render()
                i += 1

    def close(self):
        pass

    # ---- model helpers
    def _phrase(self, pid):
        return self.phrases.setdefault(pid, [[None] * 9 for _ in range(16)])

    def _chain(self, cid):
        return self.chains.setdefault(cid, [[None, None] for _ in range(16)])

    def _grid_dims(self):
        return {"SONG": (256, 8), "CHAIN": (16, 2), "PHRASE": (16, 9),
                "INSTRUMENT": (len(self.inst), 1)}[self.view]

    def _kind(self, col):
        if self.view == "PHRASE":
            return ["note", "hex", "hex", "fx", "hex", "fx", "hex", "fx", "hex"][col]
        if self.view == "SONG":
            return "chain"
        if self.view == "CHAIN":
            return "phrase" if col == 0 else "hex"
        return "param"

    def _get(self, r, c):
        if self.view == "SONG":
            return self.song[r][c]
        if self.view == "CHAIN":
            return self._chain(self.chain_id)[r][c]
        if self.view == "PHRASE":
            return self._phrase(self.phrase_id)[r][c]
        return list(self.inst.values())[r]

    def _put(self, r, c, v):
        if self.view == "SONG":
            self.song[r][c] = v
        elif self.view == "CHAIN":
            self._chain(self.chain_id)[r][c] = v
        elif self.view == "PHRASE":
            self._phrase(self.phrase_id)[r][c] = v
        else:
            self.inst[list(self.inst)[r]] = v

    # ---- input
    def _controller(self, mask):
        with self.lock:
            pressed = mask & ~self.prev
            released = self.prev & ~mask
            held = self.prev
            dirs = {k: KEYS[k] for k in ("UP", "DOWN", "LEFT", "RIGHT")}
            for name, bit in dirs.items():
                if pressed & bit:
                    self.used_dir = True
                    if self.help is not None and held & KEYS["EDIT"]:
                        self._help_move(name)
                    elif self.kbd is not None and held & KEYS["EDIT"]:
                        r, c = self.kbd
                        dr = {"UP": -1, "DOWN": 1}.get(name, 0)
                        dc = {"LEFT": -1, "RIGHT": 1}.get(name, 0)
                        self.kbd = [(r + dr) % len(KBD), (c + dc) % 10]
                    elif self.view == "PROJECT" and not held:
                        r, c = self.cur["PROJECT"]
                        if name in ("UP", "DOWN"):
                            r = max(0, min(1 + len(PROJECT_ITEMS), r + (1 if name == "DOWN" else -1)))
                            c = 0
                        n = 1 if r == 0 else len(self.name) if r == 1 else len(PROJECT_ITEMS[r - 2][1])
                        c += {"LEFT": -1, "RIGHT": 1}.get(name, 0)
                        self.cur["PROJECT"] = [r, max(0, min(n - 1, c))]
                    elif self.view == "POOL" and not held:
                        r = self.cur["POOL"][0] + {"UP": -1, "DOWN": 1}.get(name, 0)
                        r = self.cur["POOL"][0] = max(0, min(127, r))
                        self.pool_top = max(min(self.pool_top, r), r - 15)
                    elif self.view in STATIC and not held & KEYS["SHIFT"]:
                        pass
                    elif held & KEYS["SHIFT"]:
                        self._shift(name)
                    elif held & KEYS["EDIT"]:
                        self._edit_dir(name)
                    elif held & KEYS["OPTION"]:
                        if self.view == "PHRASE" and name in ("UP", "DOWN"):
                            # previous / next phrase of the chain
                            r = self.cur["CHAIN"][0] + (1 if name == "DOWN" else -1)
                            if 0 <= r < 16 and self._chain(self.chain_id)[r][0] is not None:
                                self.cur["CHAIN"][0] = r
                                self.phrase_id = self._chain(self.chain_id)[r][0]
                    else:
                        self._move(name)
            if pressed & KEYS["OPTION"] and held & KEYS["EDIT"]:
                r, c = self.cur[self.view]
                if self.view not in ("INSTRUMENT", "PROJECT", *STATIC):
                    self._put(r, c, None)
                self.used_dir = True
            if pressed & KEYS["PLAY"] and not held & (KEYS["OPTION"] | KEYS["EDIT"]):
                self._play(bool(held & KEYS["SHIFT"]))
                self.used_dir = True
            if pressed & KEYS["PLAY"] and held & KEYS["OPTION"]:
                self.solo = self.cur["SONG"][1]
                self.used_dir = True
            on_name = self.view == "PROJECT" and self.cur["PROJECT"][0] == 1
            if pressed & KEYS["OPTION"] and not held and self.view == "PAGE":
                self.view, self.page = "PROJECT", None          # back
            if self.view == "MIXER" and held & KEYS["SHIFT"] and pressed & (KEYS["EDIT"] | KEYS["OPTION"]):
                take = pressed & KEYS["OPTION"]
                self.actions.append("TAKE" if take else "RECALL")
                self.message = f"{'STORED' if take else 'RECALLED'} SONG SNAPSHOT"
                self.used_dir = True
            elif pressed & KEYS["EDIT"] and held & KEYS["OPTION"] and on_name:
                p = self.cur["PROJECT"][1]          # delete: the others stay in place
                self.name[p] = None
                self.used_dir = True
            elif pressed & KEYS["EDIT"] and on_name and not held:
                ch = self.name[self.cur["PROJECT"][1]]
                self.kbd = next(([r, row.index(ch)] for r, row in enumerate(KBD)
                                 if ch is not None and ch in row), list(self.kbd_last))
                self.used_dir = True
            elif pressed & KEYS["EDIT"] and held & KEYS["OPTION"]:
                r, c = self.cur[self.view]
                if self.view == "PHRASE" and c == 0 and self._get(r, c) is None:
                    self._put(r, c, NOTE_OFF)      # OPTION+EDIT: note-off
                self.used_dir = True
            if released & KEYS["EDIT"] and self.kbd is not None:
                r, c = self.kbd
                p = self.cur["PROJECT"][1]
                self.name[p] = KBD[r][c]
                self.cur["PROJECT"][1] = min(len(self.name) - 1, p + 1)     # moves on
                self.kbd_last, self.kbd = self.kbd, None
            elif released & KEYS["EDIT"] and self.help is not None:
                sec, hr, hc = self.help
                v = FX.index(HELP[sec][1][hr][hc])
                r, c = self.cur[self.view]
                self._put(r, c, v)
                self.last["fx"] = v
                self.help = None
            elif released & KEYS["EDIT"] and not self.used_dir and not (held & KEYS["SHIFT"]):
                self._edit_tap()
            if mask == 0:
                self.used_dir = False
            self.prev = mask
            self._render()

    def _move(self, d):
        rows, cols = self._grid_dims()
        r, c = self.cur[self.view]
        if d == "UP":
            r = max(0, r - 1)
        elif d == "DOWN":
            r = min(rows - 1, r + 1)
        elif d == "LEFT":
            c = max(0, c - 1) if self.view != "INSTRUMENT" else max(1, c - 1)
        elif d == "RIGHT":
            # INSTRUMENT: LOAD and SAVE stand right of the TYPE value
            c = min(cols - 1, c + 1) if self.view != "INSTRUMENT" else min(3, c + 1) if r == 0 else 1
        if self.view == "INSTRUMENT" and r:
            c = 1
        self.cur[self.view] = [r, c]
        if self.view == "SONG":
            if r < self.top:
                self.top = r
            elif r >= self.top + 16:
                self.top = r - 15

    def _shift(self, d):
        r, c = self.cur[self.view]
        if (self.view, d) == ("SONG", "LEFT"):
            self.live = not self.live
        elif (self.view, d) == ("SONG", "UP"):
            self.view = "PROJECT"
        elif (self.view, d) == ("PROJECT", "DOWN"):
            self.view = "SONG"
        elif self.view in ("PROJECT", "PAGE"):
            pass
        elif d == "DOWN" and self.view in ("SONG", "CHAIN", "PHRASE"):
            self.view, self.message = "MIXER", None
        elif self.view in ("MIXER", "MODS", "TABLE", "POOL") or (self.view, d) in (
                ("INSTRUMENT", "UP"), ("INSTRUMENT", "RIGHT")):
            self.view = {("MIXER", "LEFT"): "SONG", ("INSTRUMENT", "UP"): "MODS",
                         ("INSTRUMENT", "RIGHT"): "TABLE", ("MODS", "UP"): "POOL",
                         ("POOL", "DOWN"): "MODS", ("MODS", "RIGHT"): "TABLE",
                         ("TABLE", "LEFT"): "INSTRUMENT"}.get((self.view, d), self.view)
        elif d == "RIGHT":
            if self.view == "SONG" and self.song[r][c] is not None:
                self.chain_id = self.song[r][c]
                self.view = "CHAIN"
            elif self.view == "CHAIN" and self._chain(self.chain_id)[r][0] is not None:
                self.phrase_id = self._chain(self.chain_id)[r][0]
                self.view = "PHRASE"
            elif self.view == "PHRASE":
                self.view = "INSTRUMENT"
        elif d == "LEFT":
            self.view = {"CHAIN": "SONG", "PHRASE": "CHAIN", "INSTRUMENT": "PHRASE"}.get(self.view, self.view)

    def _help_move(self, d):
        sec, r, c = self.help
        rows = HELP[sec][1]
        if d == "LEFT":
            c = max(0, c - 1)
        elif d == "RIGHT":
            c = min(len(rows[r]) - 1, c + 1)
        elif d == "DOWN":
            if r + 1 < len(rows):
                r += 1
            elif sec + 1 < len(HELP):
                sec, r = sec + 1, 0
        elif d == "UP":
            if r > 0:
                r -= 1
            elif sec > 0:
                sec, r = sec - 1, len(HELP[sec - 1][1]) - 1
        rows = HELP[sec][1]
        self.help = [sec, r, min(c, len(rows[r]) - 1)]

    def _play(self, shift):
        r, c = self.cur["SONG"]
        if self.view == "SONG" and self.live:       # per track: cue it, SHIFT stops it
            if shift:
                self.playing.pop(c, None)
            elif self.song[r][c] is not None:
                self.playing[c] = r
        elif self.live and self.view == "MIXER":    # fw 6.6.4: doesn't stop the tracks
            self.playing.update({t: r for t in range(8) if self.song[r][t] is not None})
        elif self.playing:
            self.playing = {}
        else:
            self.playing = {t: r for t in range(8) if self.song[r][t] is not None}

    def _action(self, item):
        self.actions.append(item)
        if item in OPENS:
            self.view, self.page = "PAGE", OPENS[item]

    def _edit_tap(self):
        r, c = self.cur[self.view]
        if self.view in STATIC:
            if self.view == "PAGE":
                self.actions.append(self.page[1])
            return
        if self.view == "PROJECT":
            if r > 1:
                self._action(PROJECT_ITEMS[r - 2][1][c])
            return
        if self.view == "INSTRUMENT" and c > 1:
            self.actions.append(("", "", "LOAD", "SAVE")[c])
            return
        k = self._kind(c)
        v = self._get(r, c)
        now = time.time()
        double = now - self.last_edit_tap[0] < 0.6 and self.last_edit_tap[1] == (self.view, r, c)
        self.last_edit_tap = (now, (self.view, r, c))
        if k in ("chain", "phrase"):
            pool = self.chains if k == "chain" else self.phrases
            make = self._chain if k == "chain" else self._phrase
            if v is None:
                self._put(r, c, self.last[k])
                make(self.last[k])
            elif double:
                new = next(i for i in range(256) if i not in pool)
                self._put(r, c, new)
                make(new)
                self.last[k] = new
            return
        if v is None and k in ("note", "hex", "fx"):
            self._put(r, c, self.last[k])

    def _edit_dir(self, d):
        r, c = self.cur[self.view]
        if self.view in ("PROJECT", *STATIC) or (self.view == "INSTRUMENT" and c > 1):
            return
        k = self._kind(c)
        v = self._get(r, c)
        if self.view == "INSTRUMENT":
            if isinstance(v, float):            # decimal field: UP/DOWN 10, LEFT/RIGHT 1
                step = 10.0 if d in ("UP", "DOWN") else 1.0
                self._put(r, c, max(40.0, min(300.0, v + (step if d in ("UP", "RIGHT") else -step))))
                return
            if isinstance(v, int):
                step = 16 if d in ("UP", "DOWN") else 1
                v = max(0, min(255, v + (step if d in ("UP", "RIGHT") else -step)))
                self._put(r, c, v)
            return
        if k == "fx":
            if d in ("UP", "DOWN"):
                # opens the Effect Help view on the current command (empty cell: DOWN
                # starts on ARP, UP on the last-used one); releasing EDIT inserts
                start = FX[v if v is not None else (0 if d == "DOWN" else self.last["fx"])]
                self.help = next([s, i, row.index(start)] for s, (_, rows) in enumerate(HELP)
                                 for i, row in enumerate(rows) if start in row)
                return
            if v is None:
                return
            g = next(g for g in FX_GROUPS if v in g)
            v = g.start + (v - g.start + (1 if d == "RIGHT" else -1)) % len(g)
            self._put(r, c, v)
            self.last["fx"] = v
            return
        if v is None:
            return
        if k == "note":
            step = 12 if d in ("UP", "DOWN") else 1
            v = max(0, min(127, v + (step if d in ("UP", "RIGHT") else -step)))
        else:
            step = 16 if d in ("UP", "DOWN") else 1
            v = max(0, min(255, v + (step if d in ("UP", "RIGHT") else -step)))
        self._put(r, c, v)
        self.last[k if k in self.last else "hex"] = v

    # ---- output
    def _fmt(self, k, v):
        if k == "note":
            return note_str(v)
        if k == "fx":
            return "---" if v is None else FX[v]
        return "--" if v is None else f"{v:02X}"

    def _lines(self):
        """-> list of (text, highlight_span or None)"""
        r0, c0 = self.cur[self.view]
        out = []
        if self.kbd is not None:
            kr, kc = self.kbd
            out.append(("", None))
            for i, row in enumerate(KBD):
                text = " " * 8 + " ".join(row)
                out.append((text, (8 + 2 * kc, 9 + 2 * kc) if i == kr else None))
            out.append(("", None))
            out.append((" " * 8 + "RANDOM         ABC>", None))
            return out
        if self.view == "PROJECT":
            used = max((i + 1 for i, ch in enumerate(self.name) if ch is not None), default=0)
            name = "".join(ch or " " for ch in self.name[:used]).ljust(len(self.name), "-")
            out.append(("PROJECT", None))
            out.append(("", None))
            out.append((f"TEMPO        {self.inst['TEMPO']:06.2f}", (13, 19) if r0 == 0 else None))
            out.append((f"NAME         {name}", (max(13, 12 + c0), 14 + c0) if r0 == 1 else None))
            for i, (label, items) in enumerate(PROJECT_ITEMS):
                x = 13 + sum(len(t) + 1 for t in items[:c0])
                out.append((f"{label:<13}{' '.join(items)}",
                            (x, x + len(items[c0])) if r0 == i + 2 else None))
            return out
        if self.view == "PAGE":
            out.append((self.page[0], None))
            out.append(("", None))
            return out + [(t, (0, len(t)) if i == 0 else None) for i, t in enumerate(self.page[1:])]
        if self.view in ("MODS", "TABLE"):
            return [("INST. MODS 00" if self.view == "MODS" else "TABLE 00", None), ("", None),
                    ("MOD1    00AHD", (8, 13))]
        if self.view == "POOL":
            out += [("INSTRUMENT POOL", None), ("   INST.       DRY MX DE RV EQ", None)]
            for r in range(self.pool_top, self.pool_top + 16):
                out.append((f"{r:02X} {self.pool.get(r, ''):-<12} C0 00 00 00 --",
                            (3, 15) if r == r0 else None))
            return out
        if self.view == "MIXER":
            out += [("MIXER", None), ("", None), ("SPEAKER VOL DF", (12, 14)),
                    (" ".join(["E0"] * 8), None), (self.message or "", None)]
            return out
        if self.help is not None:
            sec, hr, hc = self.help
            out.append((f"{HELP[sec][1][hr][hc]}:HELP TEXT", None))
            out.append(("", None))
            for s, (title, rows) in enumerate(HELP):
                out.append((">" + title, None))
                if s == sec:
                    out.append(("", None))
                    for i, row in enumerate(rows):
                        out.append((" ".join(row), (4 * hc, 4 * hc + 3) if i == hr else None))
                    out.append(("", None))
            return out
        if self.view == "SONG":
            out.append(("LIVE (SHIFT+LEFT TO EXIT)" if self.live else "SONG", None))
            out.append(("   1  2  3  4  5  6  7  8", None))
            for r in range(self.top, self.top + 16):
                cells = [self._fmt("hex", self.song[r][c]) for c in range(8)]
                text = f"{r:02X}" + "".join((">" if self.playing.get(c) == r and not self.dark
                                             else " ") + v for c, v in enumerate(cells))
                hl = (3 + 3 * c0, 5 + 3 * c0) if r == r0 else None
                out.append((text, hl))
        elif self.view == "CHAIN":
            out.append((f"CHAIN {self.chain_id:02X}", None))
            out.append(("  PH TSP", None))
            for r, (ph, tsp) in enumerate(self._chain(self.chain_id)):
                text = f"{r:X} {self._fmt('hex', ph)} {self._fmt('hex', tsp)}"
                hl = ((2, 4) if c0 == 0 else (5, 7)) if r == r0 else None
                out.append((text, hl))
        elif self.view == "PHRASE":
            out.append((f"PHRASE {self.phrase_id:02X}", None))
            out.append(("  N   V  I  FX1   FX2   FX3", None))
            kinds = ["note", "hex", "hex", "fx", "hex", "fx", "hex", "fx", "hex"]
            for r, row in enumerate(self._phrase(self.phrase_id)):
                toks = [self._fmt(k, v) for k, v in zip(kinds, row)]
                text = f"{r:X}"
                spans = []
                for i, t in enumerate(toks):
                    if i < 4 or i in (5, 7):
                        text += " "          # FX value is drawn fused to its command
                    spans.append((len(text), len(text) + len(t)))
                    text += t
                out.append((text, spans[c0] if r == r0 else None))
        else:
            out.append(("INST. 00", None))
            for i, (k, v) in enumerate(self.inst.items()):
                val = v if isinstance(v, str) else (f"{v:06.2f}" if isinstance(v, float) else f"{v:02X}")
                text = f"{k:<8}{val}" + (" LOAD SAVE" if i == 0 else "")
                x, w = (8, len(val)) if c0 < 2 else (9 + len(val) + 5 * (c0 - 2), 4)
                out.append((text, (x, x + w) if i == r0 else None))
        return out

    def _render(self):
        """Draw like the real M8: title at y=30, lines from y=50 every 10 px, text from
        x=8, transparent backgrounds (bg == fg), sidebar at x>=272, bracket cursor."""
        frames = [slip_encode(bytes([0xFF, 2, 6, 0, 0, 0])),
                  slip_encode(bytes([0xFE, 0, 0, 0, 0, 64, 1, 240, 0, *BG]))]

        def ch(c, x, y, fg=FG):
            frames.append(slip_encode(bytes([0xFD, ord(c), x & 255, x >> 8, y & 255, y >> 8, *fg, *fg])))

        def rect(x, y, w, h, color=None):
            head = [0xFE, x & 255, x >> 8, y & 255, y >> 8, w, 0, h, 0]
            frames.append(slip_encode(bytes(head + (list(color) if color else []))))

        box = None
        for i, (text, hl) in enumerate(self._lines()):
            y = 30 if i == 0 else 40 + 10 * i
            for col, c in enumerate(text):
                if c != " ":
                    ch(c, 8 + col * 8, y)
            if hl:
                box = (8 + hl[0] * 8 - 3, y + 1, 8 + hl[1] * 8, y + 12)
        for i, c in enumerate("T>124"):
            ch(c, 272 + i * 8, 50)
        for t in range(8):
            for i, c in enumerate(f"{t + 1} ---"):
                ch(c, 272 + i * 8, 70 + 10 * t)
        cur_letter = {"SONG": "S", "CHAIN": "C", "PHRASE": "P", "INSTRUMENT": "I"}.get(self.view)
        for i, c in enumerate("SCPIT"):
            ch(c, 272 + i * 8, 200, CUR if c == cur_letter else (96, 96, 136))
        if box:
            x0, y0, x1, y1 = box
            rect(x0, y0, 3, 1, CUR)
            for (x, y, w, h) in ((x1 - 3, y0, 3, 1), (x0, y1 - 1, 3, 1), (x1 - 3, y1 - 1, 3, 1),
                                 (x0, y0 + 1, 1, 2), (x0, y1 - 3, 1, 2),
                                 (x1 - 1, y0 + 1, 1, 2), (x1 - 1, y1 - 3, 1, 2)):
                rect(x, y, w, h)
        self.out.put(b"".join(frames))
