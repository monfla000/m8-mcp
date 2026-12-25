"""High-level M8 UI control: parse the screen into structured state, navigate,
and set values with closed-loop verification. Claude thinks in cells and notes;
this module turns that into button presses and checks every result."""
from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field

NOTE_RE = re.compile(r"^([A-G])([-#])(\d)$")
HEX_RE = re.compile(r"^[0-9A-F]{2}$")
FX_RE = re.compile(r"^[A-Z0-9]{3}$")
EMPTY = {"--", "---", "----"}
FUSED_FX = re.compile(r"^([A-Z0-9-]{3})([0-9A-F-]{2})$")
DEC_RE = re.compile(r"^(\d{1,3}\.\d{1,2})$")
# two hex digits, then the end or a name: "01LOWPASS", "07CUTOFF", "00CLIP", "00A>B>C>D"
# (the rest must hold a non-hex character, so "100" and "120.00" aren't matched)
HEX_PREFIX = re.compile(r"^([0-9A-F]{2})(?=$|[0-9A-F]*[G-Z>%\-_ /]|[A-F]+$)")
ROW_LABEL = re.compile(r"^[\s<]*([0-9A-F]{1,2})(?=[\s>])")
NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# column kinds per view when they can't be inferred from content
DEFAULT_KINDS = {
    "PHRASE": ["note", "hex", "hex", "fx", "hex", "fx", "hex", "fx", "hex"],
    "CHAIN": ["hex", "hex"],
    "SONG": ["hex"] * 8,
    "TABLE": ["hex", "hex", "fx", "hex", "fx", "hex", "fx", "hex"],
}
GRID_VIEWS = {"SONG", "CHAIN", "PHRASE", "TABLE", "POOL"}
# pages whose title has two meaningful words, and pages reached with EDIT (fw 6.6.4)
TITLE_VIEWS = {"MIX EQ": "MIXEQ", "MIX SCOPE": "SCOPE", "LIMITER SCOPE": "SCOPE",
               "MIDI SETTINGS": "MIDISETTINGS", "MIDI MAPPING": "MIDIMAPPING",
               "MIDI MAPPINGS": "MIDIMAPPING", "TIME STATS": "TIMESTATS",
               "SYSTEM SETTINGS": "SYSTEM", "RENDER": "RENDER", "EFFECT SETTINGS": "EFFECTS"}
# view -> (parent view, words of the item to put the cursor on, line hint) + EDIT to open,
# OPTION to go back. The line hint picks the line when the word appears more than once.
SUBPAGES = {"MIXEQ": ("MIXER", "EQ", None), "SCOPE": ("MIXER", "MIX>", None),
            "MIDISETTINGS": ("PROJECT", "SETTINGS", "MIDI"),
            "MIDIMAPPING": ("PROJECT", "MAPPINGS", "MIDI"),
            "TIMESTATS": ("PROJECT", "VIEW", "TIME STATS"),
            "SYSTEM": ("PROJECT", "SETTINGS", "SYSTEM")}
# settings that only appear while the cursor is on another one (MIX SCOPE page)
CONTEXT_PARAMS = {"ATK": "LIM", "REL": "LIM", "TYPE": "DJF", "RES": "DJF",
                  "TIME": "OTT", "COLOR": "OTT", "SOFT CLIP": "MIX"}
NUM_RE = re.compile(r"^[-+]?\d+(?:\.\d+)?$")
PHRASE_FIELDS = {"note": 0, "vel": 1, "instr": 2, "fx1": 3, "fx1v": 4,
                 "fx2": 5, "fx2v": 6, "fx3": 7, "fx3v": 8}
VIEW_WORDS = {"SONG": "SONG", "CHAIN": "CHAIN", "PHRASE": "PHRASE", "INST": "INSTRUMENT",
              "INSTR": "INSTRUMENT", "INSTRUMENT": "INSTRUMENT", "TABLE": "TABLE",
              "MIXER": "MIXER", "GROOVE": "GROOVE", "PROJECT": "PROJECT", "SCALE": "SCALE",
              "EFFECT": "EFFECTS", "EFFECTS": "EFFECTS", "MODS": "MODS", "MIDI": "MIDI",
              "THEME": "THEME", "LIVE": "SONG"}


class M8UIError(RuntimeError):
    pass


# FX command cycle order as shown by EDIT+RIGHT on a phrase FX cell (fw 6.6.2).
# fw 6.x picks commands through the Effect Help view instead (see _help_pick).
KNOWN_FX = ("ARP ARC CHA DEL GRV HOP RND RNL RET REP RTO NTH PSL PBN PVB PVX SCA SCG SED SNG "
            "TBL THO TIC TBX TPO TSP GGR RMX INS NXT KIL OFF MTT VMV VMX VDE VRE VIN USB EQI EQM "
            "VT1 VT2 VT3 VT4 VT5 VT6 VT7 VT8 XMT XMM XMF XMW XMR XDT XDF XDW XDR XRS XRD XRM XRF "
            "XRW XRH XRZ IMX IDE IRE VI2 IM2 ID2 IR2 DJC DJR DJT OTT OTC OTI").split()
# Instrument and modulator commands seen in the Effect Help view (fw 6.6.x, WAVSYNTH and
# MACROSYN). Other instrument types have more; the help view on the device is the truth.
INSTRUMENT_FX = ("VOL PIT FIN OSC SIZ MUL WRP SCN TBR COL DEG RED FIL CUT RES AMP LIM PAN "
                 "SNC ERR DRY SMX SDL SRV EA1 AT1 HO1 DE1 ET1 EA2 AT2 HO2 DE2 ET2 "
                 "LA3 LO3 LS3 LF3 LT3 LA4 LO4 LS4 LF4 LT4").split()
FX_NAME = re.compile(r"^[A-Z0-9]{3}$")
HELP_ROW = re.compile(r"^\s*[A-Z0-9]{3}(?: [A-Z0-9]{3})*\s*$")


def parse_help(rows: list[str], hl: set):
    """Read the Effect Help view (hold EDIT + UP/DOWN on an FX command cell):
    a description line, '>SECTION' headers, and the open section's commands in rows.
    -> None if not on that view, else {"rows": [[(name, row, col0), ...]], "cur": (i, j)
    or None, "name": highlighted command, "headers": [...]}."""
    headers = [i for i, r in enumerate(rows) if r.strip().startswith(">")]
    if not headers or not any("SEQUENCER FX" in rows[i] for i in headers):
        return None
    cmd_rows = []
    for i, r in enumerate(rows):
        if i > headers[0] and not r.strip().startswith(">") and HELP_ROW.match(r):
            cmd_rows.append([(m.group(0), i, m.start()) for m in re.finditer(r"[A-Z0-9]{3}", r)])
    cur, name = None, None
    for a, toks in enumerate(cmd_rows):
        for b, (t, ri, c0) in enumerate(toks):
            if any((ri, c) in hl for c in range(c0, c0 + 3)):
                cur, name = (a, b), t
    return {"rows": cmd_rows, "cur": cur, "name": name,
            "headers": [rows[i].strip().lstrip(">").strip() for i in headers]}


KBD_TOP = "1 2 3 4 5 6 7 8 9 0"
# The keyboard in ABC mode (fw 6.6.4), for checking names before typing; the screen is
# read live while typing, so another layout (QWERTY) works too.
KBD_CHARS = set("1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ _-+!@#$%^&=()")
NAME_EMPTY = "-"


def parse_keyboard(rows: list[str], hl: set):
    """Read the on-screen keyboard (hold EDIT on a character of a NAME field): rows of
    10 characters two columns apart, the top row 1..0, then a RANDOM line.
    -> None if not on that view, else {"grid": [[ch]*10, ...], "cur": (row, col) or None,
    "char": highlighted character}. A blank cell is the space character."""
    top = next((i for i, r in enumerate(rows) if KBD_TOP in r), None)
    if top is None:
        return None
    c0 = rows[top].index(KBD_TOP)
    grid = []
    for i in range(top, len(rows)):
        seg = rows[i][c0:c0 + 19].ljust(19)
        if not seg.strip() or any(seg[2 * j + 1] != " " for j in range(9)):
            break                       # the RANDOM / ABC> line, or the end
        grid.append([seg[2 * j] for j in range(10)])
    cur = None
    for a in range(len(grid)):
        for b in range(10):
            if (top + a, c0 + 2 * b) in hl:
                cur = (a, b)
    blanks = [(a, b) for a in range(len(grid)) for b in range(10) if grid[a][b] == " "]
    if cur is None and len(blanks) == 1 and not any(top <= r < top + len(grid) for r, _ in hl):
        cur = blanks[0]     # the space key: nothing drawn under its highlight
    return {"grid": grid, "cur": cur, "char": grid[cur[0]][cur[1]] if cur else None}


# ------------------------------------------------------------------ values --

def note_to_int(s: str) -> int | None:
    m = NOTE_RE.match(s)
    if not m:
        return None
    name = m.group(1) + ("#" if m.group(2) == "#" else "")
    return int(m.group(3)) * 12 + NOTES.index(name)


def int_to_note(n: int) -> str:
    name = NOTES[n % 12]
    return (name if len(name) == 2 else name + "-") + str(n // 12)


def normalize_note(v) -> str:
    """Accept 'C4', 'C-4', 'C#4', 'Db4', MIDI number (C4=60 -> M8 C-4 assumed)."""
    if isinstance(v, int):
        return int_to_note(v - 12)          # MIDI 60 = C4 -> M8 shows C-4
    s = str(v).strip().upper()
    if s in EMPTY or s == "":
        return "---"
    if s in ("OFF", "NOTE OFF", "NOTEOFF"):
        return "OFF"            # note-off: ends the note / starts an ADSR release
    m = re.fullmatch(r"([A-G])([#B-]?)(\d)", s)
    if not m:
        raise M8UIError(f"bad note '{v}'")
    base = NOTES.index(m.group(1))
    acc = m.group(2)
    base += 1 if acc == "#" else (-1 if acc == "B" else 0)
    return int_to_note(int(m.group(3)) * 12 + base)


def normalize(kind: str, v) -> str:
    if v is None:
        return "--" if kind == "hex" else "---"
    if kind == "note":
        return normalize_note(v)
    s = str(v).strip().upper()
    if kind == "hex":
        if s in EMPTY or s == "":
            return "--"
        if isinstance(v, int):
            return f"{v:02X}"
        if re.fullmatch(r"[0-9A-F]{1,2}", s):
            return s.zfill(2)
        raise M8UIError(f"bad hex value '{v}' (use 00-FF)")
    if kind == "fx":
        return "---" if s in EMPTY or s == "" else s
    return s


def value_int(kind: str, s: str):
    if kind == "dec":
        m = DEC_RE.match(s or "")
        return float(m.group(1)) if m else None
    if kind == "note":
        return note_to_int(s)
    if kind == "hex":
        m = HEX_PREFIX.match(s)        # "01LOWPASS", "00CLIP": the editable part is the hex
        if m:
            return int(m.group(1), 16)
    return None


# ------------------------------------------------------------------- state --

@dataclass
class Token:
    text: str
    start: int
    end: int          # exclusive


@dataclass
class GridRow:
    label: str | None
    screen_row: int
    tokens: list


@dataclass
class State:
    view: str
    title: str
    header_id: str | None
    rows: list                      # GridRow, grid rows only if any else all lines
    is_grid: bool
    cursor: tuple | None            # (row_index_in_rows, token_index)
    lines: list = field(default_factory=list)

    def cursor_label(self):
        if self.cursor is None:
            return None
        return self.rows[self.cursor[0]].label

    def cell(self, ri, ci):
        r = self.rows[ri]
        return r.tokens[ci].text if ci < len(r.tokens) else None

    def find_row(self, label: str):
        lab = label.upper().lstrip("0") or "0"
        for i, r in enumerate(self.rows):
            if r.label is not None and (r.label.lstrip("0") or "0") == lab:
                return i
        return None

    def to_dict(self):
        d = {"view": self.view, "title": self.title, "id": self.header_id}
        if self.cursor:
            ri, ci = self.cursor
            d["cursor"] = {"row": self.rows[ri].label if self.is_grid else ri,
                           "col": ci, "value": self.cell(ri, ci)}
        if self.is_grid:
            d["grid"] = {r.label: [t.text for t in r.tokens] for r in self.rows}
        else:
            d["lines"] = [" ".join(t.text for t in r.tokens) for r in self.rows]
        return d


def tokenize(line: str, offset: int = 0, markers: bool = True):
    # '>' marks the playhead next to a cell (e.g. "00>0D>0B"); treat it as a separator
    return [Token(m.group(0), m.start() + offset, m.end() + offset)
            for m in re.finditer(r"[^\s<>]+" if markers else r"\S+", line[offset:])]


def parse_state(rows: list[str], hl: set) -> State:
    lines = list(rows)
    nonempty = [(i, l) for i, l in enumerate(lines) if l.strip()]
    title = nonempty[0][1].strip() if nonempty else ""
    words = [w for w in re.split(r"[\s.:*]+", title.upper()) if w]
    first = words[0] if words else ""
    second = words[1] if len(words) > 1 else ""
    two = f"{first} {second}"
    if first.startswith("INST") and second in ("POOL", "MODS"):
        view = "POOL" if second == "POOL" else "MODS"
    elif two in TITLE_VIEWS:
        view = TITLE_VIEWS[two]
    elif first in TITLE_VIEWS:
        view = TITLE_VIEWS[first]
    else:
        view = VIEW_WORDS.get(first, first or "UNKNOWN")
    m = re.search(r"\b([0-9A-F]{2})\b", title)
    header_id = m.group(1) if m else None

    cand = []
    for i, l in enumerate(lines):
        if nonempty and i == nonempty[0][0]:
            continue
        mm = ROW_LABEL.match(l)
        if mm:
            toks = tokenize(l, mm.end())
            if toks:
                cand.append((mm.start(1), GridRow(mm.group(1), i, toks)))
    # row labels all start in the same column; headers that happen to start with a hex
    # digit (e.g. track numbers) are indented differently
    if cand:
        starts = [s for s, _ in cand]
        common = max(set(starts), key=starts.count)
        grid = [g for s, g in cand if s == common]
    else:
        grid = []
    # PHRASE/TABLE draw FX command and value fused ("ARP37", "---00"): split them
    if view in ("PHRASE", "TABLE"):
        for g in grid:
            out = []
            for t in g.tokens:
                m = FUSED_FX.match(t.text)
                if m:
                    out.append(Token(m.group(1), t.start, t.start + 3))
                    out.append(Token(m.group(2), t.start + 3, t.end))
                else:
                    out.append(t)
            g.tokens = out
    # only these views are row grids; instrument/mixer/mods/settings are label pages
    is_grid = view in GRID_VIEWS and len(grid) >= 4
    if is_grid:
        counts = sorted(len(g.tokens) for g in grid)
        med = counts[len(counts) // 2]
        grid = [g for g in grid if abs(len(g.tokens) - med) <= 1]
        rows_out = grid
    else:
        rows_out = [GridRow(None, i, tokenize(l, markers=False)) for i, l in enumerate(lines)
                    if l.strip() and not (nonempty and i == nonempty[0][0])]

    # cursor: token with the most highlighted characters
    best, best_n = None, 0
    hl_by_row: dict[int, set] = {}
    for r, c in hl:
        hl_by_row.setdefault(r, set()).add(c)
    for ri, gr in enumerate(rows_out):
        cols = hl_by_row.get(gr.screen_row)
        if not cols:
            continue
        for ci, t in enumerate(gr.tokens):
            n = sum(1 for c in range(t.start, t.end) if c in cols)
            # prefer partial-row highlights (cursor) over whole-row highlights (playhead)
            if n and len(cols) < 3 * max(1, (t.end - t.start)) + 4 and n > best_n:
                best, best_n = (ri, ci), n
    if best is None:   # fall back to any overlap
        for ri, gr in enumerate(rows_out):
            cols = hl_by_row.get(gr.screen_row, set())
            for ci, t in enumerate(gr.tokens):
                n = sum(1 for c in range(t.start, t.end) if c in cols)
                if n > best_n:
                    best, best_n = (ri, ci), n
    return State(view, title, header_id, rows_out, is_grid, best, lines)


# --------------------------------------------------------------- controller --

class UI:
    """Closed-loop control on top of protocol.M8."""

    LARGE_DEFAULT = {"note": 12, "hex": 16}

    def __init__(self, m8, journal_path=None):
        self.m8 = m8
        self.journal_path = journal_path
        self.group = 0
        self.group_call = ""
        self.large = dict(self.LARGE_DEFAULT)
        self.calibrated = set()
        self.fx_order: list[str] = list(KNOWN_FX)   # FX cycle order (seeded, refined live)
        self.fx_known: set[str] = set(KNOWN_FX) | set(INSTRUMENT_FX)   # + seen in Effect Help
        self.time_budget = 90.0            # stay well inside the client's ~120 s tool timeout
        self.view_edges: dict = {          # (view, dir) -> view; from a real fw 6.6.2 capture
            ("SONG", "RIGHT"): "CHAIN", ("CHAIN", "RIGHT"): "PHRASE",
            ("PHRASE", "RIGHT"): "INSTRUMENT", ("INSTRUMENT", "RIGHT"): "TABLE",
            ("CHAIN", "LEFT"): "SONG", ("PHRASE", "LEFT"): "CHAIN",
            ("INSTRUMENT", "LEFT"): "PHRASE", ("TABLE", "LEFT"): "INSTRUMENT",
            ("TABLE", "UP"): "MODS", ("MODS", "UP"): "POOL", ("POOL", "DOWN"): "MODS",
            ("TABLE", "DOWN"): "MIXER", ("MODS", "RIGHT"): "TABLE", ("MIXER", "RIGHT"): "TABLE",
            # from the M8 manual (fw 6.6.4 checked: effect settings below the mixer)
            ("MIXER", "DOWN"): "EFFECTS", ("EFFECTS", "UP"): "MIXER",
            ("SONG", "UP"): "PROJECT", ("PHRASE", "UP"): "GROOVE", ("INSTRUMENT", "UP"): "MODS",
            ("PHRASE", "DOWN"): "MIXER", ("CHAIN", "DOWN"): "MIXER",      # seen on fw 6.6.4
            ("SONG", "DOWN"): "MIXER",      # also from an empty cell, unlike RIGHT
            ("GROOVE", "UP"): "SCALE", ("SCALE", "DOWN"): "GROOVE",
            # SHIFT+LEFT on SONG toggles LIVE mode: never explore it
            ("SONG", "LEFT"): "SONG",
        }
        self.song_use = None        # who uses which chain/phrase, from the last m8_read_song
        self.song_reading = None    # an unfinished m8_read_song, for its resume token
        self.journal: list[dict] = []
        self.settle = 0.0
        # which project the edits belong to: undo never crosses into another one
        self.project = {"name": None, "epoch": 0}
        self._msg_seen = False
        self._load_journal()
        self._load_project()

    # ---- journal (grouped per tool call, persisted)
    def _load_journal(self):
        import json
        if self.journal_path and self.journal_path.exists():
            try:
                self.journal = json.loads(self.journal_path.read_text())[-500:]
                self.group = max((e.get("g", 0) for e in self.journal), default=0)
            except Exception:
                self.journal = []

    def _save_journal(self):
        import json
        if self.journal_path:
            try:
                self.journal_path.write_text(json.dumps(self.journal[-500:]))
            except Exception:
                pass

    def begin_group(self, call: str):
        self.group += 1
        self.group_call = call

    # ---- project tracking (undo must not replay edits from another song)
    def _project_path(self):
        return self.journal_path.parent / "project.json" if self.journal_path else None

    def _load_project(self):
        import json
        p = self._project_path()
        if p and p.exists():
            try:
                d = json.loads(p.read_text())
                self.project = {"name": d.get("name"), "epoch": int(d.get("epoch", 0))}
            except Exception:
                pass

    def _save_project(self):
        import json
        p = self._project_path()
        if p:
            try:
                p.write_text(json.dumps(self.project))
            except Exception:
                pass

    def _new_project_epoch(self, name):
        self.project = {"name": name, "epoch": self.project["epoch"] + 1}
        self._save_project()

    def _watch_project(self, st, rows):
        """Called on every screen read: NEW/LOAD messages and the PROJECT page's NAME
        tell when the song in the M8 changes."""
        text = " ".join(r.upper() for r in rows[-4:])
        msg = "NEW SONG CREATED" in text or "SONG LOADED" in text or "LOADED SONG" in text
        if msg and not self._msg_seen:
            self._new_project_epoch(None)
        self._msg_seen = msg
        if st.title.upper().startswith("PROJECT"):
            for r in st.rows:
                toks = [t.text for t in r.tokens]
                if toks and toks[0].upper() == "NAME":
                    val = toks[1] if len(toks) > 1 else ""
                    name = "" if set(val) <= {"-"} else val
                    old = self.project["name"]
                    if old is None or (old == "" and name):
                        self.project["name"] = name          # learned, or just named
                        self._save_project()
                    elif old != name:
                        self._new_project_epoch(name)        # another song is loaded
                    break

    def song_changed(self, structure: bool = True):
        """An edit was made: an unfinished read can't be continued, and after a change to
        the song or a chain it isn't known any more who uses what."""
        self.song_reading = None
        if structure:
            self.song_use = None

    def _record(self, entry):
        self.song_changed(entry.get("view") in ("SONG", "CHAIN"))
        entry["pe"] = self.project["epoch"]
        entry["g"] = self.group
        entry["call"] = self.group_call
        self.journal.append(entry)
        self._save_journal()

    # ---- basics
    def state(self) -> State:
        rows, hl = self.m8.grid()
        st = parse_state(rows, hl)
        try:
            self._watch_project(st, rows)
        except Exception:
            pass
        if st.cursor is None and rows and not getattr(self, "_no_cursor_ok", False):
            # during playback the M8 sometimes sends a frame without the highlight:
            # re-read a few times, then ask for a full redraw, before giving up
            for i in range(4):
                time.sleep(0.03)
                if i == 2 and hasattr(self.m8, "redraw"):
                    try:
                        self.m8.redraw()
                    except Exception:
                        pass
                rows, hl = self.m8.grid()
                st = parse_state(rows, hl)
                if st.cursor is not None:
                    break
        return st

    def press(self, combo: str, n: int = 1):
        before = getattr(self.m8.screen, "cursor_moved", 0.0)
        for _ in range(n):
            self.m8.press(combo)
        if combo in ("UP", "DOWN", "LEFT", "RIGHT"):
            end = time.time() + 0.25           # the bracket cursor redraws a frame later
            while time.time() < end and getattr(self.m8.screen, "cursor_moved", 0.0) == before:
                time.sleep(0.01)

    def kind_of(self, st: State, ci: int) -> str:
        if not st.is_grid and st.cursor is not None:
            # label pages (mixer track volumes...): a "column" mixes labels and values,
            # so judge by the cell itself
            v = st.cell(*st.cursor) or ""
            if NOTE_RE.match(v):
                return "note"
            if HEX_RE.match(v) or HEX_PREFIX.match(v):
                return "hex"
        vals = [r.tokens[ci].text for r in st.rows if ci < len(r.tokens)]
        if any(NOTE_RE.match(v) for v in vals):
            return "note"
        defaults = DEFAULT_KINDS.get(st.view)
        if defaults and ci < len(defaults) and defaults[ci] == "note":
            return "note"           # a column of only note-offs ("OFF") is still notes
        if any(FX_RE.match(v) and not HEX_RE.match(v) for v in vals):
            return "fx"
        if defaults and ci < len(defaults):
            return defaults[ci]
        if any(HEX_RE.match(v) for v in vals):
            return "hex"
        return "hex"

    # ---- views
    VIEW_ALIASES = {"MIX EQ": "MIXEQ", "MIXER EQ": "MIXEQ", "EQ": "MIXEQ",
                    "SCOPE": "SCOPE", "LIMITER": "SCOPE", "MIX SCOPE": "SCOPE",
                    "LIMITER SCOPE": "SCOPE", "MIDI SETTINGS": "MIDISETTINGS",
                    "MIDI MAPPING": "MIDIMAPPING", "MIDI MAPPINGS": "MIDIMAPPING",
                    "TIME STATS": "TIMESTATS", "SYSTEM": "SYSTEM", "SYSTEM SETTINGS": "SYSTEM",
                    "EFFECT SETTINGS": "EFFECTS",
                    "INSTRUMENT POOL": "POOL", "INST POOL": "POOL", "INST. POOL": "POOL",
                    "POOL": "POOL", "INSTRUMENT MODS": "MODS", "INST MODS": "MODS",
                    "INST. MODS": "MODS", "MODS": "MODS", "MODULATION": "MODS"}

    def goto_id(self, target: str, id_: str, max_steps: int = 130) -> State:
        """INSTRUMENT / MODS / TABLE of a given instrument number: go to the view, then
        step with OPTION+LEFT/RIGHT until the title shows the number."""
        st = self.goto_view(target)
        if st.view not in ("INSTRUMENT", "MODS", "TABLE"):
            raise M8UIError("id works for INSTRUMENT, MODS and TABLE (phrases/chains are "
                            "reached through the song: m8_open_phrase)")
        want = int(str(id_), 16)
        for _ in range(max_steps):
            have = int(st.header_id, 16) if st.header_id else None
            if have is None:
                raise M8UIError("can't read the instrument number on screen")
            if have == want:
                return st
            self.press("OPTION+" + ("RIGHT" if want > have else "LEFT"))
            new = self.state()
            if new.header_id == st.header_id:
                raise M8UIError(f"can't step from {st.header_id} towards {want:02X}")
            st = new
        raise M8UIError(f"gave up looking for {target} {want:02X}")

    def goto_view(self, target: str, max_moves: int = 24) -> State:
        t = " ".join(target.upper().split())
        target = self.VIEW_ALIASES.get(t) or VIEW_WORDS.get(t, t)
        st = self.state()
        if st.view == target:
            return st
        if st.view in SUBPAGES or st.view == "RENDER":     # leave a page opened with EDIT
            self.press("OPTION")
            st = self.state()
        if target in SUBPAGES:
            parent, word, hint = SUBPAGES[target]
            self.goto_view(parent)
            self.goto_word(word, hint)
            self.press("EDIT")
            st = self.state()
            if st.view != target:
                raise M8UIError(f"EDIT on {word} opened {st.view}, not {target}")
            return st
        tried = set()
        dirs = ("RIGHT", "LEFT", "UP", "DOWN")
        for _ in range(max_moves):
            if st.view == target:
                return st
            path = self._path(st.view, target)
            if not path:
                # no known route: try an unexplored direction here, else travel to the
                # nearest known view that still has one
                here = [d for d in dirs if (st.view, d) not in self.view_edges
                        and (st.view, d) not in tried]
                if here:
                    path = [here[0]]
                else:
                    path = self._path_to_unexplored(st.view, tried)
                if not path:
                    break
            d = path[0]
            tried.add((st.view, d))
            before = st.view
            if before == "CHAIN" and d == "RIGHT" and st.is_grid and st.cursor is not None:
                # RIGHT opens the phrase under the cursor: an empty row goes nowhere
                cur = st.rows[st.cursor[0]].tokens[0].text if st.rows[st.cursor[0]].tokens else "--"
                if cur == "--":
                    filled = [r.label for r in st.rows if r.tokens and r.tokens[0].text != "--"]
                    if filled:
                        st = self.goto(filled[0], 0)
            self.press("SHIFT+" + d)
            st = self.state()
            if st.view == before and (before, d) != ("SONG", "LEFT"):
                # nothing happened (e.g. empty cell): not a rule of the map
                self.view_edges.pop((before, d), None)
            else:
                self.view_edges[(before, d)] = st.view
        if st.view != target:
            raise M8UIError(f"could not reach view {target}; now in {st.view}. "
                            f"Known map: {self._map_text()}")
        return st

    def _path_to_unexplored(self, a, tried):
        dirs = ("RIGHT", "LEFT", "UP", "DOWN")
        q, seen = deque([(a, [])]), {a}
        while q:
            v, p = q.popleft()
            fresh = [d for d in dirs if (v, d) not in self.view_edges and (v, d) not in tried]
            if fresh and p:
                return p + [fresh[0]]
            for (src, d), dst in self.view_edges.items():
                if src == v and dst not in seen:
                    seen.add(dst)
                    q.append((dst, p + [d]))
        return None

    def _path(self, a, b):
        q, seen = deque([(a, [])]), {a}
        while q:
            v, p = q.popleft()
            if v == b:
                return p
            for (src, d), dst in self.view_edges.items():
                if src == v and dst not in seen:
                    seen.add(dst)
                    q.append((dst, p + [d]))
        return None

    def _map_text(self):
        return ", ".join(f"{a} -{d}-> {b}" for (a, d), b in self.view_edges.items())

    # ---- cursor
    def goto_word(self, word: str, line_hint: str | None = None) -> State:
        """Label pages: put the cursor on the first token equal to `word` (on the line
        containing `line_hint` if given)."""
        st = self.state()
        w = word.upper()
        nxt = w.endswith(">")              # "MIX>": the value after the label MIX
        w = w.rstrip(">")
        for ri, r in enumerate(st.rows):
            text = " ".join(t.text.upper() for t in r.tokens)
            if line_hint and line_hint.upper() not in text:
                continue
            for ci, t in enumerate(r.tokens):
                if t.text.upper() == w and (not nxt or ci + 1 < len(r.tokens)):
                    return self._goto_xy(st, ri, ci + 1 if nxt else ci)
        raise M8UIError(f"'{word}' not on screen")

    def _goto_xy(self, st, ri, ci, max_steps: int = 60) -> State:
        """Move by screen position: label pages (mixer, scope...) are 2-D layouts where
        the row/column of a token doesn't match the cursor's row/column moves."""
        ty, tx = st.rows[ri].screen_row, st.rows[ri].tokens[ci].start
        tend = st.rows[ri].tokens[ci].end
        ttext = st.rows[ri].tokens[ci].text
        if st.cursor is None:
            self.press("DOWN")
            self.press("UP")
            st = self.state()
        blocked = set()
        visited = set()
        for _ in range(max_steps):
            if st.cursor is None:
                raise M8UIError("lost the cursor while moving")
            cr, cc = st.cursor
            cy, ct = st.rows[cr].screen_row, st.rows[cr].tokens[cc]
            visited.add((cy, ct.start))
            if cy == ty and ct.start < tend and tx < ct.end:
                return st
            opts = []
            if cy != ty:
                opts.append("DOWN" if ty > cy else "UP")
            if ct.start != tx:
                opts.append("RIGHT" if tx > ct.start else "LEFT")
            if cy == ty:
                opts += ["DOWN", "UP"]
            opts = [d for d in opts if (cy, ct.start, d) not in blocked] or ["DOWN", "UP", "RIGHT", "LEFT"]
            d = opts[0]
            self.press(d)
            new = self.state()
            if new.cursor is not None:
                nr, nc = new.cursor
                npos = (new.rows[nr].screen_row, new.rows[nr].tokens[nc].start)
                # no move, or back to a spot already seen (DOWN skips a row, UP returns):
                # don't take that direction from here again
                if npos == (cy, ct.start) or npos in visited:
                    blocked.add((cy, ct.start, d))
            st = new
        raise M8UIError(f"couldn't reach {ttext} on screen")

    def goto(self, row=None, col: int | None = None, max_steps: int = 300) -> State:
        """Move cursor to grid row label (hex string) and token column index.
        For non-grid views, row is the line index."""
        st = self.state()
        if not st.is_grid and row is not None and col is not None and \
                st.view not in ("INSTRUMENT", "MODS", "PROJECT") and int(row) < len(st.rows) \
                and int(col) < len(st.rows[int(row)].tokens):
            return self._goto_xy(st, int(row), int(col))
        if st.cursor is None:
            self.press("DOWN")
            self.press("UP")
            st = self.state()
            if st.cursor is None:
                raise M8UIError("can't find the cursor on screen")
        steps = 0
        stuck = 0
        while steps < max_steps:
            ri, ci = st.cursor
            moved = False
            # vertical
            if row is not None:
                if st.is_grid:
                    cur = int(st.rows[ri].label, 16)
                    tgt = int(str(row), 16)
                else:
                    cur, tgt = ri, int(row)
                if cur != tgt:
                    d = "DOWN" if tgt > cur else "UP"
                    n = min(abs(tgt - cur), 8)
                    self.press(d, n)
                    steps += n
                    moved = True
            # horizontal
            if not moved and col is not None and ci != col:
                d = "RIGHT" if col > ci else "LEFT"
                self.press(d, 1 if not st.is_grid else min(abs(col - ci), 4))
                steps += 1
                moved = True
            if not moved:
                return st
            new = self.state()
            if new.cursor == st.cursor and new.cursor_label() == st.cursor_label():
                stuck += 1
                if stuck >= 3:
                    raise M8UIError(f"cursor stuck at {st.cursor} (row {st.cursor_label()}); "
                                    f"target row {row} col {col}")
            else:
                stuck = 0
            st = new
            if st.cursor is None:
                raise M8UIError("lost the cursor while moving")
        raise M8UIError("too many steps moving the cursor")

    # ---- values
    def _read(self, st: State):
        ri, ci = st.cursor
        return st.cell(ri, ci)

    def _read_when(self, ok, wait: float = 1.5):
        """The cell under the cursor once ok(value) holds: the screen can lag behind the
        keys. After `wait` seconds, whatever it shows then."""
        end = time.time() + wait
        while True:
            got = self._read(self.state())
            if ok(got) or time.time() > end:
                return got
            time.sleep(0.03)

    def set_value(self, value, row=None, col=None, journal=True, search_fx=False) -> str:
        if col is not None and not search_fx:
            st0 = self.state()            # check the value before moving the cursor
            k0 = self.kind_of(st0, int(col)) if st0.is_grid else None
            if k0 == "fx":
                self._check_fx(normalize("fx", value))
        st = self.goto(row, col) if (row is not None or col is not None) else self.state()
        self._refuse_action(st)
        ri, ci = st.cursor
        kind = self.kind_of(st, ci)
        target = normalize(kind, value)
        if kind == "fx" and not search_fx:
            self._check_fx(target)
        cur = st.cell(ri, ci)
        entry = {"view": st.view, "id": st.header_id, "row": st.rows[ri].label if st.is_grid else ri,
                 "col": ci, "old": cur, "new": target}
        if cur == target:
            return cur

        if target in EMPTY:
            self.press("EDIT+OPTION")
            got = self._read_when(lambda v: v in EMPTY)
            if got not in EMPTY:
                raise M8UIError(f"tried to clear but cell shows {got}")
            if journal:
                self._record(entry)
            return got

        inserted = False
        if kind == "note" and target == "OFF":
            got = self._set_note_off(cur)
            if journal:
                self._record(entry)
            return got
        if kind == "note" and cur == "OFF":      # a note-off can't be stepped: clear it
            self.press("EDIT+OPTION")
            cur = self._read_when(lambda v: v in EMPTY)
        if kind != "fx" and (cur in EMPTY or cur is None):
            self.press("EDIT")
            cur = self._read_when(lambda v: v not in EMPTY and v is not None)
            if cur in EMPTY:
                raise M8UIError("EDIT didn't insert a value here (not editable?)")
            inserted = True
        try:
            got = self._set_fx(target, cur) if kind == "fx" else self._set_numeric(kind, target, cur)
            if got != target:
                raise M8UIError(f"wanted {target}, cell shows {got}")
        except M8UIError as e:
            # never leave a half-made edit behind: restore what was there
            try:
                if inserted:
                    self.press("EDIT+OPTION")
                elif entry["old"] is not None:
                    self.set_value(entry["old"], journal=False)
                note = "The cell was restored to its previous value."
            except M8UIError:
                note = f"Could not restore the cell (was {entry['old']}); check it."
            raise M8UIError(f"{e} {note}") from None
        if journal:
            self._record(entry)
        return got

    @staticmethod
    def _refuse_action(st):
        """Setting a value presses EDIT: never on LOAD, SAVE, NEW... or in a prompt."""
        from . import guard
        item = guard.action_item(st)
        if item or guard.is_dialog(st):
            raise M8UIError(f"refused: {item or st.title} is an action, not a value. "
                            f"Nothing was changed.")

    def _set_note_off(self, cur):
        """M8 manual: OPTION+EDIT on an empty note cell inserts a note-off."""
        if cur not in EMPTY and cur is not None:
            self.press("EDIT+OPTION")
        self.press("OPTION+EDIT")
        got = self._read_when(lambda v: v == "OFF")
        if got != "OFF":
            raise M8UIError(f"note-off didn't appear (cell shows {got})")
        return got

    FX_HINTS = {
        "VEL": "velocity is its own column (vel)",
        "SLD": "slides: PSL",
        "GLI": "glide/slide: PSL",
        "RTG": "retrigger: RET",
        "RPT": "repeat: REP",
        "VIB": "vibrato: PVB / PVX",
        "SWG": "swing/groove: GRV",
        "TEM": "tempo: TPO",
        "BPM": "tempo: TPO",
    }

    def _check_fx(self, target):
        """Reject names that can't be FX commands. Unknown 3-character names are left to
        the device: the Effect Help view lists what this instrument offers."""
        if target in EMPTY or target in self.fx_order or target in self.fx_known:
            return
        if FX_NAME.match(target) and target not in self.FX_HINTS:
            return
        hint = self.FX_HINTS.get(target[:3])
        import difflib
        close = difflib.get_close_matches(target, self.fx_order, n=3, cutoff=0.5)
        msg = f"FX command {target} isn't on this M8. Nothing was changed."
        if hint:
            msg += f" Hint: {hint}."
        elif close:
            msg += f" Similar names: {', '.join(close)}."
        msg += " (m8_fx_list shows every command this instrument offers.)"
        raise M8UIError(msg)

    def _set_numeric(self, kind, target, cur):
        tgt = value_int(kind, target)
        retried = False
        for attempt in range(6):
            c = value_int(kind, cur)
            if c is None:
                raise M8UIError(f"can't read value '{cur}' as {kind}")
            diff = tgt - c
            if diff == 0:
                return cur[:2] if kind == "hex" else cur
            big = self.large[kind]
            if kind not in self.calibrated and abs(diff) >= 2:
                # learn the large step size from one press
                d = "UP" if diff > 0 else "DOWN"
                self.press("EDIT+" + d)
                new = value_int(kind, self._read_when(lambda v: v != cur, 0.5))
                step = abs((new or c) - c)
                if step > 1:
                    self.large[kind] = step
                    self.calibrated.add(kind)
                cur = self._read(self.state())
                continue
            n_big, rest = divmod(abs(diff), big)
            sign = 1 if diff > 0 else -1
            if n_big:
                self.press("EDIT+" + ("UP" if sign > 0 else "DOWN"), n_big)
            if rest:
                self.press("EDIT+" + ("RIGHT" if sign > 0 else "LEFT"), rest)
            new = self._read_when(lambda v: value_int(kind, v) == tgt, 0.5)
            if new == cur:
                # the M8 can swallow the first EDIT+direction right after an EDIT tap
                # (seen on fw 6.6.2 in CHAIN view): try once more before giving up
                if retried:
                    if kind == "hex":
                        return self._set_nibbles(target, cur)
                    raise M8UIError(f"value won't change from {cur} (limit reached? target {target})")
                retried = True
                continue
            if kind == "hex" and attempt >= 2:
                # still not there after two rounds: digits may be edited separately
                return self._set_nibbles(target, new)
            cur = new
        if kind == "hex" and value_int(kind, cur) != tgt:
            return self._set_nibbles(target, cur)
        return cur

    def _set_nibbles(self, target, cur):
        """Values whose two hex digits are separate fields (table HOP XY: X = times,
        Y = row; fw 6.6.4): LEFT/RIGHT change the low digit without carry, UP/DOWN the
        high digit with wrap-around. Set each digit, verifying."""
        tgt = value_int("hex", target)
        for _ in range(3):
            c = value_int("hex", cur)
            if c is None:
                raise M8UIError(f"can't read value '{cur}' as hex")
            if c == tgt:
                return cur[:2]
            lo_d = (tgt & 15) - (c & 15)
            if lo_d:
                self.press("EDIT+" + ("RIGHT" if lo_d > 0 else "LEFT"), abs(lo_d))
            hi_d = ((tgt >> 4) - (c >> 4)) % 16
            if hi_d:
                if hi_d <= 8:
                    self.press("EDIT+UP", hi_d)
                else:
                    self.press("EDIT+DOWN", 16 - hi_d)
            new = self._read(self.state())
            if new == cur:
                break
            cur = new
        if value_int("hex", cur) != tgt:
            raise M8UIError(f"value won't change from {cur} (limit reached? target {target})")
        return cur[:2]

    @staticmethod
    def _same(kind, a, b):
        if kind == "hex":
            return value_int("hex", a or "") == value_int("hex", b or "") and value_int("hex", a or "") is not None
        return a == b

    def _set_decimal(self, target: float, cur: str) -> str:
        """Decimal fields like TEMPO (124.00): learn the large/small step, then step."""
        small, large = self.large.get("dec_small"), self.large.get("dec_large")
        for _ in range(8):
            c = value_int("dec", cur)
            if c is None:
                raise M8UIError(f"can't read '{cur}' as a decimal")
            diff = target - c
            if abs(diff) < 0.005:
                return cur
            up = diff > 0
            if large is None and abs(diff) >= 2:
                self.press("EDIT+" + ("UP" if up else "DOWN"))
                new = self._read(self.state())
                large = abs((value_int("dec", new) or c) - c) or None
                self.large["dec_large"] = large
                cur = new
                continue
            if small is None:
                self.press("EDIT+" + ("RIGHT" if up else "LEFT"))
                new = self._read(self.state())
                small = abs((value_int("dec", new) or c) - c) or None
                self.large["dec_small"] = small
                cur = new
                continue
            n_big = int(abs(diff) // large) if large else 0
            if n_big:
                self.press("EDIT+" + ("UP" if up else "DOWN"), n_big)
            rest = abs(diff) - n_big * (large or 0)
            n_small = int(round(rest / small)) if small else 0
            if n_small:
                self.press("EDIT+" + ("RIGHT" if up else "LEFT"), n_small)
            new = self._read(self.state())
            if new == cur:
                raise M8UIError(f"value won't change from {cur} (limit? target {target})")
            cur = new
            if abs(value_int("dec", cur) - target) >= 0.005 and small and rest < small / 2:
                return cur      # target between steps: closest reachable value
        return cur

    def _cycle_text(self, target: str, cur: str, max_steps: int = 64) -> str:
        """Settings with named values (ON/OFF, NONE/LEGATO, TYPE WAVSYNTH...): step with
        EDIT+RIGHT, then EDIT+LEFT, until the screen shows the target."""
        t = " ".join(target.upper().split())
        first = t.split()[0] if t else t

        def ok(v):
            v = (v or "").upper()
            # "01LOWPASS" -> "LOWPASS", "07CUTOFF" -> "CUTOFF" (letters A-F after the
            # number aren't part of it when a name follows)
            core = v[2:] if len(v) > 2 and HEX_RE.match(v[:2]) else v
            return v == t or core == t or v == first or core == first or \
                (len(t) > 2 and core.startswith(t))
        if ok(cur):
            return cur
        seen = [cur]
        for key in ("EDIT+RIGHT", "EDIT+LEFT"):
            start = last = self._read(self.state())
            for _ in range(max_steps):
                self.press(key)
                new = self._read(self.state())
                if ok(new):
                    return new
                if new == last or new == start:
                    break                          # end of the list, or wrapped around
                if new not in seen:
                    seen.append(new)
                last = new
        raise M8UIError(f"'{target}' isn't one of the values here: {', '.join(seen)}")

    def _seek_number(self, target: float, cur: str, max_presses: int = 400) -> str:
        """Closed-loop setter for plain/signed numbers with unknown or uneven steps
        (EQ gain 0.25 dB, log-scaled EQ frequency): large steps until it passes the
        target, then small steps; ends on the closest reachable value. Some defaults
        can't be reached by stepping (EQ FREQ 1000 steps 995 -> 1007): when the closest
        isn't exact, EDIT+OPTION (reset to default) is tried, and kept only if exact."""
        got = self._seek_steps(target, cur, max_presses)
        if abs(float(got) - target) < 1e-6:
            return got
        self.press("EDIT+OPTION")
        new = self._read(self.state())
        try:
            if abs(float(new) - target) < 1e-6:
                return new
        except (TypeError, ValueError):
            pass
        return self._seek_steps(target, new, max_presses)

    def _seek_steps(self, target: float, cur: str, max_presses: int = 400) -> str:
        def val(t):
            try:
                return float(t)
            except (TypeError, ValueError):
                raise M8UIError(f"can't read '{t}' as a number") from None
        big = True
        for _ in range(max_presses):
            c = val(cur)
            diff = target - c
            if abs(diff) < 1e-6:
                return cur
            key = ("UP" if diff > 0 else "DOWN") if big else ("RIGHT" if diff > 0 else "LEFT")
            self.press("EDIT+" + key)
            new = self._read(self.state())
            n = val(new)
            if n == c:
                if big:
                    big = False
                    continue
                raise M8UIError(f"value won't change from {cur} (limit? target {target:g})")
            if (target - n) * diff < 0:          # passed the target
                if big:
                    big = False
                    cur = new
                    continue
                if abs(target - c) < abs(target - n):   # previous one was closer: go back
                    self.press("EDIT+" + ("LEFT" if key == "RIGHT" else "RIGHT"))
                    return self._read(self.state())
                return new
            cur = new
        raise M8UIError(f"gave up setting {target:g} (now {cur})")

    # ---- Effect Help view (M8 manual: hold EDIT, UP/DOWN opens it, arrows move the
    # highlight, releasing EDIT inserts the highlighted command)
    def _held_tap(self, key):
        from .protocol import KEYS
        before = getattr(self.m8.screen, "cursor_moved", 0.0)
        e = KEYS["EDIT"]
        self.m8.controller(e | KEYS[key])
        time.sleep(self.m8.gap)
        self.m8.controller(e)
        time.sleep(self.m8.gap)
        end = time.time() + 0.25
        while time.time() < end and getattr(self.m8.screen, "cursor_moved", 0.0) == before:
            time.sleep(0.01)

    def _help_read(self):
        rows, hl = self.m8.grid()
        return parse_help(rows, hl)

    def _help_goto(self, h, name, max_taps=30):
        """Inside the open help view, move the highlight to `name` (must be visible)."""
        for _ in range(max_taps):
            if h is None or h["cur"] is None:
                return h
            if h["name"] == name:
                return h
            pos = next(((a, b) for a, toks in enumerate(h["rows"])
                        for b, t in enumerate(toks) if t[0] == name), None)
            if pos is None:
                return h
            (a, b), (ca, cb) = pos, h["cur"]
            key = ("DOWN" if a > ca else "UP") if a != ca else ("RIGHT" if b > cb else "LEFT")
            self._held_tap(key)
            new = self._help_read()
            if new is not None and new["cur"] == h["cur"] and new["name"] == h["name"]:
                self._held_tap(key)          # a dropped tap: try once more
                new = self._help_read()
                if new is not None and new["cur"] == h["cur"]:
                    return new               # stuck
            h = new
        return h

    def _help_seek(self, h, name, seen):
        """Walk the help view down, then up, until `name` is visible in the open section.
        Records every command seen. -> the last help state read."""
        def visible(hh):
            return hh is not None and any(t[0] == name for toks in hh["rows"] for t in toks)

        def note(hh):
            for toks in (hh or {}).get("rows", []):
                for t in toks:
                    if t[0] not in seen:
                        seen.append(t[0])
        note(h)
        if name is not None and visible(h):
            return h
        for key in ("DOWN", "UP"):
            same = 0
            for _ in range(40):
                self._held_tap(key)
                new = self._help_read()
                note(new)
                if new is None:
                    return None
                if name is not None and visible(new):
                    return new
                same = same + 1 if h is not None and new["cur"] == h["cur"] else 0
                h = new
                if same >= 2:
                    break          # top or bottom of the list
        return h

    def _help_pick(self, target: str | None, was_empty: bool):
        """Choose `target` from the Effect Help view (target None: only list the commands).
        -> ("absent", None) when the view doesn't open (older firmware),
           ("ok", command) when it was inserted, or ("missing", [all commands seen]),
           in which case the cell is left as it was."""
        from .protocol import KEYS
        seen: list[str] = []
        status = "absent"
        try:
            self.m8.controller(KEYS["EDIT"])
            time.sleep(self.m8.gap)
            self._held_tap("DOWN")
            h = self._help_read()
            if h is None:
                return "absent", None
            orig = h["name"]
            h = self._help_seek(h, target, seen)
            if target is not None:
                h = self._help_goto(h, target)
                if h is not None and h["name"] == target:
                    status = "ok"
            if status != "ok":
                status = "missing"
                if orig and h is not None:      # put the original command back
                    h = self._help_seek(h, orig, [])
                    self._help_goto(h, orig)
        finally:
            self.m8.controller(0)
            time.sleep(self.m8.gap)
        self.fx_known.update(seen)
        if status == "missing" and was_empty:
            self.press("EDIT+OPTION")             # releasing EDIT inserted something
        return status, (target if status == "ok" else seen)

    def fx_catalog(self) -> list[str]:
        """All FX commands the M8 offers on the FX cell under the cursor (scans the
        Effect Help view, leaves the cell as it was)."""
        st = self.state()
        cur = self._read(st)
        status, seen = self._help_pick(None, cur in EMPTY or cur is None)
        if status == "absent":
            raise M8UIError("the Effect Help view didn't open here (put the cursor on an FX "
                            "command cell in PHRASE or TABLE view)")
        return seen

    def _set_fx(self, target, cur):
        status, got = self._help_pick(target, cur in EMPTY or cur is None)
        if status == "ok":
            return self._read(self.state())
        if status == "missing":
            raise M8UIError(f"FX command {target} isn't offered here (the Effect Help view "
                            f"lists: {' '.join(got)}). The cell was left as it was.")
        if cur in EMPTY or cur is None:
            self.press("EDIT")
            cur = self._read_when(lambda v: v not in EMPTY and v is not None)
            if cur in EMPTY:
                raise M8UIError("EDIT didn't insert a value here (not editable?)")
        return self._set_fx_walk(target, cur)

    def _set_fx_walk(self, target, cur):
        """Older firmware without the Effect Help view: step EDIT+LEFT/RIGHT."""
        if target in self.fx_order and cur in self.fx_order:
            n = self.fx_order.index(target) - self.fx_order.index(cur)
            if n:
                self.press("EDIT+" + ("RIGHT" if n > 0 else "LEFT"), abs(n))
            cur = self._read(self.state())
            if cur == target:
                return cur
        # unknown command or the order differs on this firmware: step and look
        found, seen = self._walk_fx(target, cur)
        if found:
            return found
        # fw 6.x: EDIT+LEFT/RIGHT only cycles within the command's group (sequencer/mixer
        # commands ARP..OTI, or the instrument + modulator ones VOL..LT4), and a fresh cell
        # gets the last-used command, so HOP etc. can be out of reach. EDIT+DOWN on an
        # empty cell inserts the first command (ARP): reseed there and walk again.
        if target in KNOWN_FX and seen and seen[0] not in KNOWN_FX:
            self.press("EDIT+OPTION")
            self.press("EDIT+DOWN")
            cur = self._read(self.state())
            if cur == target:
                return cur
            if cur not in EMPTY and cur is not None:
                if cur in KNOWN_FX:
                    n = KNOWN_FX.index(target) - KNOWN_FX.index(cur)
                    if n > 0:
                        self.press("EDIT+RIGHT", n)
                    cur = self._read(self.state())
                    if cur == target:
                        return cur
                found, more = self._walk_fx(target, cur)
                if found:
                    return found
                seen += more
        raise M8UIError(f"FX command {target} not found; available: {' '.join(dict.fromkeys(seen))}")

    def _walk_fx(self, target, cur):
        """Step EDIT+RIGHT from cur until target, a wrap-around or a stuck value."""
        seen, same = [cur], 0
        for _ in range(140):
            self.press("EDIT+RIGHT")
            new = self._read(self.state())
            if new == target:
                self._learn_fx(seen + [new])
                return new, seen
            if new == seen[0] and len(seen) > 3:
                break      # wrapped around
            same = same + 1 if new == seen[-1] else 0
            if same >= 3:
                break      # end of the list
            seen.append(new)
        self._learn_fx(seen)
        return None, seen

    def _learn_fx(self, seq):
        seq = list(dict.fromkeys(seq))
        if len(seq) > 10:                      # a full or long walk: trust the device's order
            self.fx_order = seq + [c for c in self.fx_order if c not in seq]

    # ---- selection mode (fw 6.6.4: hold SHIFT + tap OPTION starts it; arrows extend it;
    # OPTION copies, EDIT+OPTION cuts; hold SHIFT + tap EDIT pastes, or interpolates a
    # single selected column). The screen shows no cursor while selecting, so moves are
    # counted, and the result is checked by reading the grid before and after.
    def _grid_values(self, st):
        return {(r.label, ci): t.text for r in st.rows for ci, t in enumerate(r.tokens)}

    def _select(self, r1, c1, r2, c2):
        st = self.goto(r1, c1)
        if not st.is_grid:
            raise M8UIError("selection works in grid views (song, chain, phrase, table, groove)")
        self.m8.hold("SHIFT", ["OPTION"])
        dr = int(str(r2), 16) - int(str(r1), 16)
        dc = int(c2) - int(c1)
        if dr:
            self.press("DOWN" if dr > 0 else "UP", abs(dr))
        if dc:
            self.press("RIGHT" if dc > 0 else "LEFT", abs(dc))
        return st

    def _journal_changes(self, before, after, st):
        changed = []
        for k, old in before.items():
            new = after.get(k)
            if new is not None and new != old:
                self._record({"view": st.view, "id": st.header_id, "row": k[0], "col": k[1],
                              "old": old, "new": new})
                changed.append(f"{k[0]}:{k[1]} {old}->{new}")
        return changed

    def selection(self, action, r1, c1, r2=None, c2=None, dest_row=None, dest_col=None):
        a = action.lower()
        r2 = r1 if r2 is None else r2
        c2 = c1 if c2 is None else c2
        st0 = self.state()
        before = self._grid_values(st0)
        if a in ("copy", "cut", "copy_to", "move", "interpolate"):
            self._select(r1, c1, r2, c2)
            if a in ("copy", "copy_to"):
                self.press("OPTION")
            elif a in ("cut", "move"):
                self.press("EDIT+OPTION")
            else:
                if int(c1) != int(c2):
                    self.press("OPTION")
                    raise M8UIError("interpolate needs a single column (c1 == c2)")
                self.m8.hold("SHIFT", ["EDIT"])
                self.press("OPTION")          # leave selection mode (copies; harmless)
        if a in ("copy_to", "move", "paste"):
            if a == "paste":
                dest_row, dest_col = r1, c1
            if dest_row is None or dest_col is None:
                raise M8UIError(f"{a} needs dest_row and dest_col")
            self.m8.redraw()
            self.goto(dest_row, dest_col)
            self.m8.hold("SHIFT", ["EDIT"])
        elif a not in ("copy", "cut", "interpolate"):
            raise M8UIError('action must be copy, cut, paste, copy_to, move or interpolate')
        self.m8.redraw()
        st1 = self.state()
        after = self._grid_values(st1)
        changed = self._journal_changes(before, after, st1)
        if a == "copy_to":
            rows = [f"{x:X}" if st1.rows and len(st1.rows[0].label) == 1 else f"{x:02X}"
                    for x in range(int(str(r1), 16), int(str(r2), 16) + 1)]
            bad = []
            for i, rr in enumerate(rows):
                for j in range(int(c1), int(c2) + 1):
                    src = before.get((rr, j))
                    dr = f"{int(str(dest_row), 16) + i:0{len(rr)}X}"
                    dst = after.get((dr, int(dest_col) + j - int(c1)))
                    if src is not None and dst is not None and src != dst:
                        bad.append(f"{dr}:{int(dest_col) + j - int(c1)} {dst} (wanted {src})")
            if bad:
                raise M8UIError("paste didn't match the source: " + ", ".join(bad[:8]))
        if a in ("cut", "move", "paste", "copy_to", "interpolate") and not changed:
            return [f"{a}: nothing changed on screen"]
        return [f"{a}: {len(changed)} cells changed"] + changed

    def leave_note_column(self):
        """The M8 records keyjazz notes into the step while the cursor is on a phrase's
        note column: move to the velocity column, or refuse if the cursor is unknown."""
        st = self.state()
        if st.view != "PHRASE":
            return
        if st.cursor is None:
            raise M8UIError("can't see the cursor on this phrase; not playing, because on the "
                            "note column the M8 would write the notes into it")
        if st.cursor[1] == 0:
            st = self.goto(st.cursor_label(), 1)
            if st.cursor is None or st.cursor[1] == 0:
                raise M8UIError("couldn't leave the note column; not playing, because the M8 "
                                "would write the notes into the phrase")

    # ---- arrangement
    def _write_all(self, cells, expect_id=None, rounds=8):
        """write_grid until every cell is written (it stops at its time budget)."""
        out = []
        for _ in range(rounds):
            res = self.write_grid(cells, expect_id)
            done = {(str(r.split("=")[0].split(":")[0]), int(r.split("=")[0].split(":")[1]))
                    for r in res if "=" in r and not r.startswith("STOPPED")}
            out += [r for r in res if not r.startswith("STOPPED")]
            if not any(r.startswith("STOPPED") for r in res):
                return out
            cells = [c for c in cells if (str(c["row"]), int(c["col"])) not in done]
            if not cells:
                return out
        raise M8UIError(f"gave up: {len(cells)} cells still unwritten")

    def arrange(self, rows, start_row="00", bars=None, silence_chain=None,
                silence_phrase="FE"):
        """_arrange, all or nothing: chains can only be opened through a song cell, so some
        problems show up after the song is written; then this call's edits are reverted."""
        n0 = len(self.journal)
        try:
            return self._arrange(rows, start_row, bars, silence_chain, silence_phrase)
        except M8UIError as e:
            if len(self.journal) == n0:
                raise                          # nothing was written
            try:
                self.undo(1)
                note = "The song was put back as it was."
            except M8UIError as u:
                note = f"Putting the song back stopped early ({u}); run m8_undo."
            raise M8UIError(f"{e}. {note}") from None

    def _arrange(self, rows, start_row="00", bars=None, silence_chain=None,
                 silence_phrase="FE"):
        """Write song rows and make the chains line up.
        rows: list of song rows, each up to 8 entries (track 1..8): a chain id (hex),
        "-" = silent (an empty chain, so the track stays in step), "--" = clear the cell,
        "" or None = leave the cell as it is.
        bars: phrases per chain; each chain used is extended to it by repeating its
        phrases (default: the longest chain used). Returns a report."""
        report = []
        use = self.song_use         # from the last m8_read_song; writing drops it
        st = before = self.goto_view("SONG")
        start = int(str(start_row), 16)
        used = []
        for r in rows:
            if len(r) > 8:
                raise M8UIError("a song row has at most 8 tracks")
            for v in r:
                v = (v or "").strip().upper()
                if v and v not in ("-", "--"):
                    if not HEX_RE.match(v):
                        raise M8UIError(f"'{v}' isn't a chain id (2 hex digits), '-' or '--'")
                    if v not in used:
                        used.append(v)
        silent = any((v or "").strip() == "-" for r in rows for v in r)
        if silent:
            if silence_chain is None:
                visible = {t.text for rr in st.rows for t in rr.tokens}
                silence_chain = next(f"{i:02X}" for i in range(0xFE, 0, -1)
                                     if f"{i:02X}" not in visible and f"{i:02X}" not in used)
            silence_chain = str(silence_chain).upper().zfill(2)
            if silence_chain in used:
                raise M8UIError(f"silence chain {silence_chain} is also used for music")
        cells = []
        for i, r in enumerate(rows):
            for c, v in enumerate(r):
                v = (v or "").strip().upper()
                if not v:
                    continue
                val = silence_chain if v == "-" else ("" if v == "--" else v)
                cells.append({"row": f"{start + i:02X}", "col": c, "value": val})
        # the song view shows 16 rows at a time: write row blocks in view
        self._write_all(cells)
        report.append(f"song rows {start:02X}-{start + len(rows) - 1:02X} written ({len(cells)} cells)")

        def open_chain(cid):
            st = self.goto_view("SONG")
            for i, r in enumerate(rows):
                for c, v in enumerate(r):
                    v = (v or "").strip().upper()
                    if v == cid or (v == "-" and cid == silence_chain):
                        self.goto(f"{start + i:02X}", c)
                        st = self.goto_view("CHAIN")
                        if st.header_id != cid:
                            raise M8UIError(f"opened chain {st.header_id}, expected {cid}")
                        return st
            raise M8UIError(f"chain {cid} not in the arrangement")

        def phrases(st):
            """-> [(phrase, transpose), ...] up to the first empty row"""
            out = []
            for r in st.rows:
                p = r.tokens[0].text if r.tokens else "--"
                if p == "--":
                    break
                out.append((p, r.tokens[1].text if len(r.tokens) > 1 else "00"))
            return out

        planned = {(c["row"], c["col"]) for c in cells}

        def shared(cid):
            at = [(r.label, ci) for r in before.rows for ci, t in enumerate(r.tokens)
                  if t.text == cid]
            if use and use["epoch"] == self.project["epoch"]:
                at += [(f"{r:02X}", ci) for r, ci in use["chains"].get(cid, [])]
            at = [f"{r}/track {ci + 1}" for r, ci in sorted(set(at) - planned)]
            return "; this changes every place that uses it" + \
                (f", also here: row {', row '.join(at)}" if at else "")

        lengths = {}
        for cid in used:
            lengths[cid] = phrases(open_chain(cid))
            if not lengths[cid]:
                raise M8UIError(f"chain {cid} is empty: write its phrases first")
        target = bars or (max(len(v) for v in lengths.values()) if lengths else 1)
        # the silence chain is checked before any music chain is lengthened
        if silent:
            st = open_chain(silence_chain)
            have = [p for p, _ in phrases(st)]
            if have and set(have) != {silence_phrase}:
                raise M8UIError(f"chain {silence_chain} already holds phrases {have}; pass "
                                f"silence_chain=<an unused chain id>")
            if not have:
                # make sure the silence phrase really is empty before using it
                self.write_grid([{"row": "0", "col": 0, "value": silence_phrase}], silence_chain)
                self.goto("0", 0)
                ph = self.goto_view("PHRASE")
                notes = [r.tokens[0].text for r in ph.rows if r.tokens]
                if ph.header_id != silence_phrase or any(n not in ("---", "--") for n in notes):
                    self.goto_view("CHAIN")
                    self.write_grid([{"row": "0", "col": 0, "value": ""}], silence_chain)
                    raise M8UIError(f"phrase {silence_phrase} isn't empty; pass "
                                    f"silence_phrase=<an unused phrase id>")
                open_chain(silence_chain)
            fill = [{"row": f"{k:X}", "col": 0, "value": silence_phrase} for k in range(target)]
            self._write_all(fill, silence_chain)
            report.append(f"silence: chain {silence_chain} = empty phrase {silence_phrase} x{target}")
        for cid in used:
            ph = lengths[cid]
            if len(ph) > target:
                report.append(f"chain {cid} has {len(ph)} phrases (more than {target}): left as is")
                continue
            if len(ph) < target:
                st = open_chain(cid)
                fill = []
                for k in range(len(ph), target):
                    p, tsp = ph[k % len(ph)]
                    fill.append({"row": f"{k:X}", "col": 0, "value": p})
                    if tsp != "00":         # a repeat keeps its transpose
                        fill.append({"row": f"{k:X}", "col": 1, "value": tsp})
                self._write_all(fill, cid)
                names = " ".join(p if t == "00" else f"{p}(TSP {t})" for p, t in ph)
                report.append(f"chain {cid}: {len(ph)} -> {target} phrases ({names} repeated)"
                              + shared(cid))
        self.goto_view("SONG")
        return report

    # ---- bulk
    def write_grid(self, cells: list[dict], expect_id: str | None = None) -> list[str]:
        """cells: [{"row": "0", "col": 0, "value": "C-4"}, ...] in the current view."""
        st = self.state()
        # a view without an id (SONG) never matches: the caller expected a chain/phrase/
        # table, so writing here would put its values in the wrong grid
        if expect_id and st.header_id != expect_id.upper().zfill(2):
            raise M8UIError(f"expected {expect_id}, screen shows {st.view}"
                            + (f" {st.header_id}" if st.header_id else "") + "; nothing written")
        # check FX names first so nothing is half-written
        unknown = []
        for c in cells:
            if self.kind_of(st, int(c["col"])) == "fx":
                v = normalize("fx", c["value"])
                self._check_fx(v)
                if v not in EMPTY and v not in self.fx_known:
                    unknown.append(c)
        if unknown:            # ask the device once, on the first such cell
            c = unknown[0]
            self.goto(str(c["row"]), int(c["col"]))
            offered = set(self.fx_catalog())
            bad = sorted({normalize("fx", c["value"]) for c in unknown} - offered)
            if offered and bad:
                raise M8UIError(f"FX command(s) {' '.join(bad)} aren't offered here; nothing "
                                f"was written. This cell offers: {' '.join(sorted(offered))}")
        report = []
        t0 = time.time()
        def key(c):
            return (int(str(c["row"]), 16) if st.is_grid else int(c["row"]), int(c["col"]))
        todo = sorted(cells, key=key)
        for i, c in enumerate(todo):
            # always write at least one cell, so a caller that retries makes progress
            if i > 0 and time.time() - t0 > self.time_budget:
                left = ", ".join(f"{x['row']}:{x['col']}={x['value']}" for x in todo[i:])
                report.append(f"STOPPED (time budget) - not written yet: {left}. Call again with these.")
                break
            got = self.set_value(c["value"], row=str(c["row"]), col=int(c["col"]))
            report.append(f"{c['row']}:{c['col']}={got}")
        return report

    def phrase_cells(self, steps: list[dict]) -> list[dict]:
        cells = []
        for s in steps:
            row = f"{int(str(s['step']), 16) if isinstance(s['step'], str) else int(s['step']):X}"
            for k, v in s.items():
                if k == "step":
                    continue
                if k not in PHRASE_FIELDS:
                    raise M8UIError(f"unknown phrase field '{k}' (use {', '.join(PHRASE_FIELDS)})")
                cells.append({"row": row, "col": PHRASE_FIELDS[k], "value": v})
        return cells

    def open_phrase(self, track: int, song_row: str = "00", chain_row: str = "0") -> State:
        """Song view -> chain at (song_row, track) -> phrase at chain_row. Creates new
        chain/phrase (EDIT on empty inserts) if the cells are empty."""
        st = self.goto_view("SONG")
        st = self.goto(song_row, track - 1)
        if self._read(st) in EMPTY:
            self.press("EDIT")
            self.press("EDIT")      # double tap: new unused chain
            self.song_changed()
        self.press("SHIFT+RIGHT")
        st = self.state()
        if st.view != "CHAIN":
            raise M8UIError(f"expected CHAIN view, got {st.view}")
        st = self.goto(chain_row, 0)
        if self._read(st) in EMPTY:
            self.press("EDIT")
            self.press("EDIT")      # new unused phrase
            self.song_changed()
        self.press("SHIFT+RIGHT")
        st = self.state()
        if st.view != "PHRASE":
            raise M8UIError(f"expected PHRASE view, got {st.view}")
        return st

    def set_param(self, label: str, value, after: str | None = None, nth: int = 1,
                  index: int = 1) -> str:
        """Non-grid views (instrument, mixer...): set the value next to a label.
        Labels may be several words ("LOOP ST"); values may carry a name ("01LOWPASS").
        Some pages repeat a label (effect settings: MOD DEPTH under MODFX and REVERB):
        `after` starts the search below the first line containing that text, and `nth`
        picks the nth match (1-based). `index` picks the value on a row with several
        (MIX EQ: GAIN for LOW/MID/HIGH is index 1/2/3)."""
        n0 = len(getattr(self, "journal", []))
        try:
            got = self._set_param(label, value, after, nth, index)
        except M8UIError as e:
            parent = CONTEXT_PARAMS.get(" ".join(label.upper().split()))
            if parent is None or "not on screen" not in str(e):
                raise
            # MIX SCOPE: ATK/REL show only while the cursor is on LIM, etc.
            st = self.state()
            for ri, r in enumerate(st.rows):
                toks = [t.text.upper() for t in r.tokens]
                if parent in toks and toks.index(parent) + 1 < len(toks):
                    self._goto_xy(st, ri, toks.index(parent) + 1)
                    got = self._set_param(label, value, after, nth, index)
                    break
            else:
                raise
        if len(getattr(self, "journal", [])) > n0:
            # undo restores label-page values through set_param, not as grid cells
            self.journal[-1]["param"] = {"label": label, "after": after, "nth": nth,
                                         "index": index}
            self._save_journal()
        return got

    def _set_param(self, label, value, after, nth, index):
        st = self.state()
        words = label.upper().split()
        start = 0
        if after:
            # a section heading starts its line ("REVERB INPUT EQ"); "REVERB SEND" elsewhere
            # must not count, so prefer lines that start with the text
            lines = [" ".join(t.text.upper() for t in r.tokens) for r in st.rows]
            indent = [r.tokens[0].start if r.tokens else 99 for r in st.rows]
            left = min(indent, default=0)
            a = " ".join(after.upper().split())
            start = next((ri + 1 for ri, l in enumerate(lines)
                          if indent[ri] == left and (l.startswith(a + " ") or l == a)), None)
            if start is None:
                start = next((ri + 1 for ri, l in enumerate(lines) if a in l), None)
            if start is None:
                raise M8UIError(f"'{after}' not on screen")
            if start - 1 < len(lines) and lines[start - 1].startswith(a + " "):
                start -= 1      # the heading's own line can hold the first parameter
        hits = 0
        for ri, r in enumerate(st.rows):
            if ri < start:
                continue
            texts = [t.text.upper() for t in r.tokens]
            for ci in range(len(texts)):
                seg = texts[ci:ci + len(words)]
                if len(seg) == len(words) and all(a == b or a.startswith(b) for a, b in zip(seg, words)):
                    vi = ci + len(words) + (index - 1)
                    if vi >= len(texts):
                        continue
                    hits += 1
                    if hits < nth:
                        continue
                    try:
                        st2 = self.goto(ri, vi)
                    except M8UIError as e:
                        if "too many steps" not in str(e):
                            raise
                        # 2-D layouts on instrument pages (FM operator rows): move by
                        # screen position instead
                        # find the same cell by screen position: rows can come and
                        # go (the FM page's cursor marker line), shifting indices
                        y, x = st.rows[ri].screen_row, st.rows[ri].tokens[vi].start
                        now = self.state()
                        pos = [(i, j) for i, r in enumerate(now.rows) if r.screen_row == y
                               for j, t in enumerate(r.tokens) if t.start == x]
                        if not pos:
                            raise
                        st2 = self._goto_xy(now, *pos[0])
                    self._refuse_action(st2)
                    cur = self._read(st2)
                    if NOTE_RE.match(cur or ""):
                        kind = "note"
                    elif DEC_RE.match(cur or "") and words == ["TEMPO"]:
                        kind = "dec"
                    elif NUM_RE.match(cur or "") and (not HEX_RE.match(cur or "")):
                        kind = "num"       # -00.25 (EQ gain), 1000 (EQ freq), 00.00
                    elif DEC_RE.match(cur or ""):
                        kind = "dec"
                    elif HEX_PREFIX.match(cur or "") and (HEX_PREFIX.match(str(value).upper())
                                                          or HEX_RE.match(str(value).upper())):
                        kind = "hex"
                    else:
                        kind = "text"      # ON/OFF, LEGATO, instrument TYPE, note names...
                    if kind == "text":
                        got = self._cycle_text(str(value), cur)
                    elif kind == "dec":
                        got = self._set_decimal(float(value), cur)
                    elif kind == "num":
                        got = self._seek_number(float(value), cur)
                    else:
                        tgt = normalize(kind, value)
                        got = self._set_numeric(kind, tgt, cur)
                    self._record({"view": st.view, "id": st.header_id, "row": ri,
                                  "col": vi, "old": cur[:2] if kind == "hex" else cur,
                                  "new": got})
                    return got
        raise M8UIError(f"label '{label}' not on screen")

    # ---- names (on-screen keyboard: hold EDIT on a character of a NAME field, the arrows
    # move through a grid of characters, releasing EDIT types the highlighted one;
    # OPTION+EDIT deletes the character under the cursor)
    def _kbd_read(self):
        rows, hl = self.m8.grid()
        return parse_keyboard(rows, hl)

    def _kbd_type(self, ch: str, max_taps: int = 30):
        """Type `ch` at the name cursor through the on-screen keyboard."""
        from .protocol import KEYS
        k = None
        try:
            self.m8.controller(KEYS["EDIT"])
            end = time.time() + 1.0
            while time.time() < end:
                time.sleep(self.m8.gap)
                k = self._kbd_read()
                if k is not None and k["cur"] is not None:
                    break
            if k is None or k["cur"] is None:
                raise M8UIError("the on-screen keyboard didn't open (is the cursor on a "
                                "NAME field?)")
            pos = next(((a, b) for a, row in enumerate(k["grid"])
                        for b, c in enumerate(row) if c == ch), None)
            if pos is None:
                chars = "".join(c for row in k["grid"] for c in row)
                raise M8UIError(f"'{ch}' isn't on the M8's keyboard ({chars})")
            orig = k["cur"]

            def walk(goal):
                nonlocal k
                for _ in range(max_taps):
                    if k["cur"] == goal:
                        return True
                    (a, b), (ca, cb) = goal, k["cur"]
                    nr = len(k["grid"])
                    if a != ca:     # rows and columns wrap around: take the short way
                        key = "DOWN" if (a - ca) % nr <= (ca - a) % nr else "UP"
                    else:
                        key = "RIGHT" if (b - cb) % 10 <= (cb - b) % 10 else "LEFT"
                    self._held_tap(key)
                    new = self._kbd_read()
                    end = time.time() + 0.5
                    while (new is None or new["cur"] is None) and time.time() < end:
                        time.sleep(0.02)        # caught the screen mid-redraw
                        new = self._kbd_read()
                    if new is None or new["cur"] is None:
                        raise M8UIError("lost the on-screen keyboard while typing")
                    k = new
                return k["cur"] == goal
            if not walk(pos):
                walk(orig)          # releasing EDIT types the highlight: put it back
                raise M8UIError(f"couldn't reach '{ch}' on the on-screen keyboard")
        finally:
            self.m8.controller(0)
            time.sleep(self.m8.gap)

    def _name_field(self, label: str):
        """-> (state, screen row, first column, length) of the NAME field, cursor on it."""
        st = self.state()
        lab = label.upper()
        ri = next((i for i, r in enumerate(st.rows)
                   if len(r.tokens) > 1 and r.tokens[0].text.upper() == lab), None)
        if ri is None:
            raise M8UIError(f"no {label} field on this page ({st.view})")
        # already somewhere in the field (a name with spaces is several tokens): stay
        if st.cursor is None or st.rows[st.cursor[0]].screen_row != st.rows[ri].screen_row:
            st = self._goto_xy(st, ri, 1)
        y, x = st.rows[ri].screen_row, st.rows[ri].tokens[1].start
        rows, _ = self.m8.grid()
        # the field ends where a wide gap starts (a name can hold single spaces)
        n = len(re.split(r"\s{3,}", rows[y][x:].rstrip())[0])
        return st, y, x, n

    def _name_text(self, y, x, n):
        rows, _ = self.m8.grid()
        return rows[y][x:x + n].ljust(n)

    def set_name(self, text: str, label: str = "NAME") -> str:
        """Type `text` into the NAME field on the current page (project, instrument...):
        each character through the on-screen keyboard, then delete what is left of the
        old name. -> the name as shown afterwards."""
        text = str(text).upper()
        bad = sorted(set(text) - KBD_CHARS)
        if bad:
            raise M8UIError(f"the M8 can't type {' '.join(repr(c) for c in bad)}; use "
                            f"A-Z 0-9 space _ - + ! @ # $ % ^ & = ( )")
        st, y, x, n = self._name_field(label)
        if not n:
            raise M8UIError(f"can't read the {label} field")
        if len(text) > n:
            raise M8UIError(f"'{text}' is longer than the {n} characters the M8 allows")
        if not text.strip():
            raise M8UIError("give a name with at least one visible character")
        # The cursor box also covers the character to its left, and a blank doesn't show it,
        # so its position can't be read reliably. It stops at both ends: count from there.
        self.press("LEFT", n)
        for i, ch in enumerate(text):
            shown = self._name_text(y, x, n)[i]
            if shown != ch or ch == NAME_EMPTY:      # '-' also shows an empty character
                self._kbd_type(ch)
                # a space shows as blank or as the empty-character dash
                ok = (" ", NAME_EMPTY) if ch == " " else (ch,)
                end = time.time() + 2.0
                while True:         # the keyboard can stay on screen a moment longer
                    closed = self._kbd_read() is None
                    shown = self._name_text(y, x, n)[i]
                    if (closed and shown in ok) or time.time() > end:
                        break
                    time.sleep(0.02)
                if not closed or shown not in ok:
                    raise M8UIError(f"character {i + 1} shows '{shown}', not '{ch}' "
                                    f"(name now: {self._name_text(y, x, n).rstrip()})")
            else:
                self.press("RIGHT")     # typing moves on by itself
        # clear the rest from the end (a delete leaves the cursor and the others in place)
        if len(text) < n:
            self.press("RIGHT", n)
            for i in range(n - 1, len(text) - 1, -1):
                self.press("OPTION+EDIT")
                if i > len(text):
                    self.press("LEFT")
        got = self._name_text(y, x, n)
        if got[:len(text)] != text and got[:len(text)].replace(NAME_EMPTY, " ") != text:
            raise M8UIError(f"the name shows '{got.rstrip()}', not '{text}'")
        if got[len(text):].strip(NAME_EMPTY + " "):
            raise M8UIError(f"the name shows '{got.rstrip()}': the old ending wasn't cleared")
        return got.rstrip(NAME_EMPTY + " ") or got

    # ---- undo
    def undo(self, n: int = 1) -> list[str]:
        """Revert the last n groups (tool calls) of edits."""
        done = []
        groups = []
        for e in reversed(self.journal):
            if e.get("g") not in groups:
                groups.append(e.get("g"))
        targets = set(groups[:n])
        if self.journal and self.journal[-1].get("g") in targets and self.journal_path:
            # check which song is in the M8 now (the user may have loaded one by hand)
            back = self.state().view
            try:
                self.goto_view("PROJECT")
            except M8UIError:
                pass                      # can't read the name: rely on the session tag
            if back and back != "PROJECT":
                try:
                    self.goto_view(back)
                except M8UIError:
                    pass
        while self.journal and self.journal[-1].get("g") in targets:
            proj = getattr(self, "project", None)
            if proj is not None and self.journal[-1].get("pe") != proj["epoch"]:
                raise M8UIError(
                    "stopped: the next edit in the undo history belongs to another song or "
                    "session (project changed since), so it can't be undone here"
                    + (f". Undone so far: {'; '.join(done)}" if done else ""))
            # restore one group at a time; inside it, go row by row from the left so an
            # FX command comes back before its value (a value can't be set on "---")
            g = self.journal[-1].get("g")
            k = len(self.journal)
            while k > 0 and self.journal[k - 1].get("g") == g:
                k -= 1
            group = self.journal[k:]
            if len(group) > 1 and not any(e.get("param") for e in group):
                # keep the order of screens (song, chain 02, ...) as recorded; sort only
                # inside each screen's run of edits
                seg, last, segs = -1, None, []
                for e in group:
                    vid = (e["view"], e.get("id"))
                    if vid != last:
                        seg, last = seg + 1, vid
                    segs.append(seg)

                def key(i):
                    r = group[i]["row"]
                    try:
                        r = int(str(r), 16)
                    except ValueError:
                        r = 0
                    return (-segs[i], r, group[i]["col"])
                order = sorted(range(len(group)), key=key, reverse=True)
                self.journal[k:] = [group[i] for i in order]
            e = self.journal[-1]
            st = self.state()
            if e["view"] in ("INSTRUMENT", "MODS", "TABLE") and e["id"] and \
                    (st.view != e["view"] or st.header_id != e["id"]):
                st = self.goto_id(e["view"], e["id"])
            elif st.view != e["view"]:
                st = self.goto_view(e["view"])
            if e["id"] and st.header_id and st.header_id != e["id"]:
                raise M8UIError(f"undo needs {e['view']} {e['id']} open (screen shows {st.header_id}); "
                                f"navigate there and call undo again")
            if e.get("param"):
                n0 = len(self.journal)
                self.set_param(value=e["old"], **e["param"])
                del self.journal[n0:]          # the restore itself isn't a new edit
            else:
                try:
                    self.set_value(e["old"], row=e["row"], col=e["col"], journal=False)
                except M8UIError:
                    # an FX value whose command is now "---" can't be set and doesn't
                    # matter (the M8 pre-fills a new command's value, so the journal may
                    # hold a value for a command that undo just removed): skip it
                    st2 = self.state()
                    cmd = None
                    if st2.is_grid and int(e["col"]) > 0:
                        for r in st2.rows:
                            if r.label == str(e["row"]) and int(e["col"]) - 1 < len(r.tokens):
                                cmd = r.tokens[int(e["col"]) - 1].text
                    if cmd not in ("---",):
                        raise
            self.journal.pop()
            self._save_journal()
            done.append(f"{e['view']} {e['id'] or ''} {e['row']}:{e['col']} {e['new']} -> {e['old']}")
        return done
