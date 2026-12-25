"""Read the whole song by paging through it: song grid -> chains -> phrases (-> pool).

Read-only: it moves with the arrows, SHIFT+arrows and OPTION+arrows and blocks EDIT while
it runs, because EDIT on an empty cell would create chains and phrases. Every call reads
the M8 afresh; only an interrupted read is kept, to be continued with its resume token."""
from __future__ import annotations

import re
import secrets
import time

from .ui import EMPTY, PHRASE_FIELDS, SUBPAGES, M8UIError

DEPTHS = ("song", "chains", "phrases", "all")
POOL_ROW = re.compile(r"^[\s<]*([0-9A-F]{2})[ >](.{12})(?: |$)")
MARGIN = 12.0           # seconds kept free for the last item and putting the cursor back


def parse_rows(rows: str) -> tuple[int, int]:
    m = re.fullmatch(r"([0-9A-F]{1,2})(?:-([0-9A-F]{1,2}))?", str(rows).strip().upper())
    lo, hi = (int(m.group(1), 16), int(m.group(2) or m.group(1), 16)) if m else (1, 0)
    if lo > hi:
        raise M8UIError(f"rows must be like \"00-0F\" or \"12\" (hex), not '{rows}'")
    return lo, hi


def ranges(nums: list[int]) -> str:
    """[0, 1, 2, 5] -> "00-02 05" """
    out, nums = [], sorted(nums)
    for n in nums:
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return " ".join(f"{a:02X}" if a == b else f"{a:02X}-{b:02X}" for a, b in out)


def places(cells: list[tuple[int, int]]) -> list[str]:
    """[(song row, track index), ...] -> ["track 1: 00-01", ...]"""
    tracks = sorted({c for _, c in cells})
    return [f"track {t + 1}: {ranges([r for r, c in cells if c == t])}" for t in tracks]


class Reading:
    """One read of the song, possibly spread over several calls."""

    def __init__(self, rows: str, depth: str):
        self.lo, self.hi = parse_rows(rows)
        if depth not in DEPTHS:
            raise M8UIError(f"depth must be one of {', '.join(DEPTHS)}")
        self.depth, self.token = depth, secrets.token_hex(4)
        self.song: dict[int, list[str]] = {}                    # row -> 8 chain ids
        self.chains: dict[str, list[tuple[int, str, str]]] = {}  # id -> (row, phrase, tsp)
        self.phrases: dict[str, list[dict]] = {}
        self.pool: dict[int, str] = {}                          # number -> name, all rows seen
        self.sent = {"song": set(), "chains": set(), "phrases": set(), "pool": set()}

    # ---- what is known so far
    def cells(self) -> dict[str, list[tuple[int, int]]]:
        """chain id -> [(song row, track index), ...] in song order"""
        out: dict[str, list] = {}
        for r in sorted(self.song):
            for c, v in enumerate(self.song[r]):
                if v not in EMPTY:
                    out.setdefault(v, []).append((r, c))
        return out

    def wanted_phrases(self) -> list[str]:
        return list(dict.fromkeys(p for rows in self.chains.values() for _, p, _ in rows))

    def users(self) -> dict[str, list[str]]:
        """phrase id -> chain ids"""
        out: dict[str, list] = {}
        for cid in sorted(self.chains):
            for _, p, _ in self.chains[cid]:
                if cid not in out.setdefault(p, []):
                    out[p].append(cid)
        return out

    def missing(self) -> list[str]:
        out = []
        rows = [r for r in range(self.lo, self.hi + 1) if r not in self.song]
        if rows:
            out.append(f"song rows {ranges(rows)} and what they use")
        if self.depth != "song":
            left = [c for c in self.cells() if c not in self.chains]
            if left:
                out.append(f"chains {' '.join(left)} and their phrases" if self.depth != "chains"
                           else f"chains {' '.join(left)}")
        if self.depth in ("phrases", "all"):
            left = [p for p in self.wanted_phrases() if p not in self.phrases]
            if left:
                out.append(f"phrases {' '.join(left)}")
        if self.depth == "all" and len(self.pool) < 128:
            out.append("the rest of the instrument pool" if self.pool else "the instrument pool")
        return out

    def result(self) -> dict:
        """What was read since the last result; complete says if that finishes the read."""
        def new(kind, have):
            keys = [k for k in sorted(have) if k not in self.sent[kind]]
            self.sent[kind].update(keys)
            return keys
        missing = self.missing()
        d = {"rows": f"{self.lo:02X}-{self.hi:02X}", "depth": self.depth, "complete": not missing}
        if missing:
            d["missing"], d["resume"] = missing, self.token
        d["song"] = {f"{r:02X}": " ".join(self.song[r]) for r in new("song", self.song)
                     if any(v not in EMPTY for v in self.song[r])}
        if self.depth != "song":
            d["chains"] = {c: {f"{r:X}": p + (f" TSP {t}" if t != "00" else "")
                               for r, p, t in self.chains[c]} for c in new("chains", self.chains)}
        if self.depth in ("phrases", "all"):
            d["phrases"] = {p: self.phrases[p] for p in new("phrases", self.phrases)}
        if self.depth == "all":
            d["instruments"] = {f"{n:02X}": self.pool[n] for n in new("pool", self.pool)
                                if self.pool[n]}
        if not missing and self.depth != "song":
            # only counts the song rows that were read
            d["used_by"] = {"chains": {c: places(at) for c, at in sorted(self.cells().items())}}
            if self.depth != "chains":
                d["used_by"]["phrases"] = dict(sorted(self.users().items()))
        return d


class Reader:
    def __init__(self, ui, reading: Reading):
        self.ui, self.r = ui, reading
        self.end = time.time() + max(0.0, ui.time_budget - MARGIN)
        self.items = 0

    def more(self) -> bool:
        """Time for another item? The first one always is, so a resumed read advances."""
        self.items += 1
        return self.items == 1 or time.time() < self.end

    # ---- one verified page
    def page(self, view: str, id_: str | None, width: int, max_wait: float = 1.5):
        """The grid page `view` `id_`, once two reads in a row show it complete and equal
        (a redraw can be half done). None if it doesn't come up."""
        end, prev = time.time() + max_wait, None
        while time.time() < end:
            st = self.ui.state()
            body = [[t.text for t in r.tokens] for r in st.rows]
            if st.view == view and (id_ is None or st.header_id == id_) and len(body) == 16 \
                    and all(len(b) == width for b in body):
                if body == prev:
                    return st
                prev = body
            else:
                prev = None
            time.sleep(0.03)
        return None

    def need(self, *a):
        st = self.page(*a)
        if st is None:
            now = self.ui.state()
            raise M8UIError(f"expected {a[0]} {a[1] or ''}, screen shows {now.view} "
                            f"{now.header_id or ''}; nothing was changed")
        return st

    # ---- the parts
    def read_song(self) -> bool:
        r = self.r
        while True:
            left = [n for n in range(r.lo, r.hi + 1) if n not in r.song]
            if not left:
                return True
            if not self.more():
                return False
            for target in (min(left[0] + 15, r.hi), left[0]):   # the view scrolls to show it
                self.ui.goto(f"{target:02X}", None)
                for row in self.need("SONG", None, 8).rows:
                    n = int(row.label, 16)
                    if r.lo <= n <= r.hi:
                        r.song[n] = [t.text for t in row.tokens]
                if left[0] in r.song:
                    break
            else:
                raise M8UIError(f"can't bring song row {left[0]:02X} on screen")

    def to_song(self):
        """PHRASE -> CHAIN -> SONG, each page awaited (redraws can lag behind the keys)."""
        view = self.ui.state().view
        if view == "PHRASE":
            self.ui.press("SHIFT+LEFT")
            self.need("CHAIN", None, 2)
            view = "CHAIN"
        if view == "CHAIN":
            self.ui.press("SHIFT+LEFT")
            self.need("SONG", None, 8)
        else:
            self.ui.goto_view("SONG")

    def open_chain(self, cid: str):
        row, col = self.r.cells()[cid][0]
        self.to_song()
        self.ui.goto(f"{row:02X}", col)
        self.ui.press("SHIFT+RIGHT")
        return self.need("CHAIN", cid, 2)

    def read_chains(self) -> bool:
        r = self.r
        for cid in r.cells():
            known = r.chains.get(cid)
            if known is not None and (r.depth == "chains"
                                      or all(p in r.phrases for _, p, _ in known)):
                continue
            # going back to a known chain for its phrases isn't an item of its own
            if known is None and not self.more():
                return False
            st = self.open_chain(cid)
            r.chains[cid] = [(int(row.label, 16), row.tokens[0].text, row.tokens[1].text)
                             for row in st.rows if row.tokens[0].text not in EMPTY]
            if r.depth != "chains" and not self.read_phrases(cid):
                return False
        return True

    def read_phrases(self, cid: str) -> bool:
        """The chain's phrases that aren't read yet; starts on its CHAIN page."""
        r, at = self.r, None            # at: chain row of the phrase on screen
        for row, pid, _ in r.chains[cid]:
            if pid in r.phrases:
                continue
            if not self.more():
                return False
            st = None
            if at is not None:          # OPTION+DOWN: the chain's next phrase
                self.ui.press("OPTION+DOWN", row - at)
                st = self.page("PHRASE", pid, 9, 0.8)
            if st is None:
                if at is not None:
                    self.open_chain(cid)
                self.ui.goto(f"{row:X}", 0)
                self.ui.press("SHIFT+RIGHT")
                st = self.need("PHRASE", pid, 9)
            at = row
            r.phrases[pid] = [s for s in map(self.step, st.rows) if len(s) > 1]
        return True

    @staticmethod
    def step(row) -> dict:
        """A phrase row in m8_write_phrase's fields, without the empty ones."""
        out = {"step": int(row.label, 16)}
        t = [x.text for x in row.tokens]
        for name, c in PHRASE_FIELDS.items():
            cmd = c - 1 if name.endswith("v") else c
            if t[c] not in EMPTY and t[cmd] not in EMPTY:
                out[name] = t[c]
        return out

    def read_pool(self) -> bool:
        r = self.r
        self.ui.goto_view("POOL")
        while len(r.pool) < 128:
            if not self.more():
                return False
            first = next(n for n in range(128) if n not in r.pool)
            for target in (min(first + 15, 127), first):
                self.ui.goto(f"{target:02X}", None)
                prev = None
                for _ in range(20):         # two equal reads, as in page()
                    st = self.ui.state()
                    if st.view == "POOL" and st.lines == prev:
                        break
                    prev = st.lines
                    time.sleep(0.03)
                for line in st.lines:       # names can hold spaces: read by position
                    m = POOL_ROW.match(line)
                    if m and int(m.group(1), 16) < 128:
                        r.pool[int(m.group(1), 16)] = m.group(2).rstrip("- ")
                if first in r.pool:
                    break
            else:
                raise M8UIError(f"can't bring instrument {first:02X} on screen")
        return True

    # ---- the player's place
    def leave(self) -> dict:
        """Note where we are on every page on the way to SONG, and go there."""
        def here(st):
            return st.header_id, st.cursor_label() if st.is_grid else None, \
                st.cursor[1] if st.cursor else 0
        st = self.ui.state()
        pos = {"view": st.view, st.view: here(st)}
        if st.view == "PHRASE":
            pos["CHAIN"] = here(self.ui.goto_view("CHAIN"))
        pos["SONG"] = here(self.ui.goto_view("SONG"))
        return pos

    def back(self, pos: dict) -> str | None:
        """Return there. -> None, or a note if that wasn't possible."""
        ui, view = self.ui, pos["view"]
        try:
            self.to_song()
            ui.goto(pos["SONG"][1], pos["SONG"][2])
            if view in ("CHAIN", "PHRASE"):
                for v in ("CHAIN", "PHRASE")[:1 if view == "CHAIN" else 2]:
                    ui.press("SHIFT+RIGHT")
                    self.need(v, pos[v][0], 2 if v == "CHAIN" else 9)
                    ui.goto(pos[v][1], pos[v][2])
            elif view in SUBPAGES or view not in {a for a, _ in ui.view_edges}:
                return f"The M8 now shows SONG (it was on {view}, which takes EDIT to open)."
            elif view != "SONG":
                ui.goto_view(view)
        except (M8UIError, RuntimeError):
            return f"Couldn't return to {view}; the M8 now shows {ui.state().view}."
        return None


def read_song(ui, rows: str = "00-0F", depth: str = "phrases", resume: str | None = None) -> dict:
    if resume:
        r = ui.song_reading
        if r is None or r.token != resume:
            raise M8UIError("this read can't be continued (the song was edited or the server "
                            "restarted since): start again without resume")
    else:
        r = Reading(rows, depth)
    ui.song_reading = None
    t0, epoch = time.time(), ui.project["epoch"]
    rd = Reader(ui, r)
    ui.m8.no_edit = True
    try:
        pos = rd.leave()
        try:
            _ = rd.read_song() and (r.depth == "song" or rd.read_chains()) and \
                (r.depth != "all" or rd.read_pool())
        finally:
            note = rd.back(pos)
    finally:
        ui.m8.no_edit = False
    if ui.project["epoch"] != epoch:
        raise M8UIError("another song was loaded during the read: start again")
    d = r.result()
    d["seconds"] = round(time.time() - t0, 1)
    if note:
        d["note"] = note
    if not d["complete"]:
        ui.song_reading = r
    elif r.depth != "song":
        ui.song_use = {"epoch": epoch, "rows": d["rows"], "chains": r.cells(),
                       "phrases": r.users()}
    return d


def usage_note(ui, view: str, id_: str | None) -> str:
    """Where else the shared chain / phrase just written plays, as of the last full read."""
    use = ui.song_use
    if use is None or use["epoch"] != ui.project["epoch"] or not id_:
        return ""
    if view == "CHAIN":
        at = use["chains"].get(id_, [])
        text = "; ".join(places(at))
    elif view == "PHRASE":
        by = use["phrases"].get(id_, [])
        at = [c for cid in by for c in use["chains"].get(cid, [])]
        text = "; ".join(f"chain {cid} ({'; '.join(places(use['chains'].get(cid, [])))})"
                         for cid in by)
    else:
        return ""
    if len(at) < 2:
        return ""
    return f"\nThis also changes every place that uses {view} {id_}: {text} (song rows {use['rows']})."
