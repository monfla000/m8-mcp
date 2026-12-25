"""m8-mcp: let Claude play, edit and listen to a Dirtywave M8 live."""
from __future__ import annotations

import functools
import math
import json
import os
import sys
import time

try:                                    # mcp >= 2
    from mcp.server.mcpserver import MCPServer as FastMCP, Image
except ImportError:                     # mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image

from pathlib import Path


def _state_dir() -> Path:
    d = os.environ.get("M8_STATE_DIR")
    if d:
        p = Path(d)
    elif (Path.home() / "m8-mcp").is_dir():
        p = Path.home() / "m8-mcp" / ".state"
    else:
        p = Path.home() / ".m8-mcp"
    p.mkdir(parents=True, exist_ok=True)
    return p


STATE = _state_dir()
# matplotlib rebuilds its font cache on every start if it can't persist it (minutes on
# Windows); give it a fixed, writable home.
os.environ.setdefault("MPLCONFIGDIR", str(STATE / "matplotlib"))

import numpy as np

from . import ears, guard, midi, songread
from .protocol import KEYS, M8, parse_combo
from .ui import UI, M8UIError

import threading

m8 = M8()
ui = UI(m8, journal_path=STATE / "journal.json")
DEVICE = threading.RLock()      # tool calls may run concurrently; the M8 is one device

INSTRUCTIONS = """Live control of a Dirtywave M8 tracker; the user hears it directly.
Prefer the high-level tools: m8_state (structured screen), m8_view, m8_open_phrase,
m8_write_phrase / m8_write, m8_set, m8_set_param, m8_undo. They press the buttons and
verify every value. Use m8_press only for things they don't cover; it refuses EDIT on
LOAD, SAVE, NEW and the like (allow_dangerous only after the user agreed to that action).
Sketch ideas with m8_midi_play (instant), commit good ones with m8_write_phrase.
Listen with m8_listen / m8_listen_tracks / m8_compare; also ask the user how it sounds.
Never save, load or delete projects without asking the user. Load the m8 skill for details."""

mcp = FastMCP("m8", instructions=INSTRUCTIONS)


def _transport(port=None):
    if os.environ.get("M8_FAKE"):
        from .fake import FakeM8
        return FakeM8()
    from .protocol import SerialTransport
    return SerialTransport(port)


def _ensure():
    with DEVICE:
        if not m8.connected:
            m8.connect(_transport())


def ui_tool(fn):
    """Connect on demand; on UI errors return the error plus the current screen."""
    @functools.wraps(fn)
    def wrapper(*a, **k):
        import faulthandler
        # a call that hangs leaves every thread's stack in the log (diagnosis)
        if LOG:
            faulthandler.dump_traceback_later(45 if fn.__name__ not in LONG_CALLS else 150,
                                              repeat=False, file=LOG)
        try:
            with DEVICE:
                _ensure()
                ui.begin_group(fn.__name__)
                edits = m8.edits
                try:
                    return fn(*a, **k)
                except M8UIError as e:
                    return f"ERROR: {e}\n\nScreen now:\n{m8.text()}"
                finally:
                    if fn.__name__ in UNTRACKED and m8.edits != edits:
                        ui.song_changed()
        finally:
            if LOG:
                faulthandler.cancel_dump_traceback_later()
    return wrapper


# edits by these aren't (all) journaled cell by cell
UNTRACKED = {"m8_press", "m8_hold", "m8_clone", "m8_selection", "m8_snapshot", "m8_undo"}
LONG_CALLS = {"m8_read_song", "m8_perform", "m8_mixcheck", "m8_listen_tracks", "m8_write_phrase", "m8_arrange",
              "m8_recipe", "m8_write"}


def _analyze_watched(audio, sr, label=None, bpm=None):
    """Analyse; if it takes >20 s, dump all thread stacks to the server log."""
    import faulthandler
    if LOG:
        faulthandler.dump_traceback_later(20, repeat=False, file=LOG)
    try:
        return ears.analyze(audio, sr, label, bpm)
    finally:
        if LOG:
            faulthandler.cancel_dump_traceback_later()


def _keep(audio, sr, label):
    """Save the recording so it can be listened to / used to tune the analysis."""
    import re as _re
    d = STATE / "recordings"
    d.mkdir(exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + (f"-{_re.sub(r'[^A-Za-z0-9_-]', '_', label)}" if label else "")
    path = d / f"{name}.wav"
    try:
        ears.save_wav(path, audio, sr)
        old = sorted(d.glob("*.wav"))[:-200]          # keep the last 200
        for f in old:
            f.unlink(missing_ok=True)
        return f"\nSaved: {path}"
    except Exception as e:
        return f"\n(could not save recording: {e})"


def _img(png):
    return Image(data=png, format="png")


# ------------------------------------------------------------- raw access --

@mcp.tool()
def m8_connect(port: str | None = None) -> str:
    """Connect to the M8 over USB serial (auto-detects). Close m8c first."""
    with DEVICE:
        if m8.connected and not m8.alive():        # stale handle after a power cycle
            try:
                m8.close()
            except Exception:
                m8.t = None
        if not m8.connected:
            m8.connect(_transport(port))
        m8.redraw()
        return m8.text()


@mcp.tool()
@ui_tool
def m8_screen() -> str:
    """The M8 screen as a text grid with highlighted/cursor cells."""
    return m8.text()


@mcp.tool()
@ui_tool
def m8_state() -> str:
    """Structured screen: view, id (e.g. phrase number), cursor {row, col, value}, and the
    grid (row label -> cell values) or parameter lines. Columns are 0-based token indexes;
    in PHRASE: 0 note, 1 vel, 2 instr, 3/5/7 FX cmd, 4/6/8 FX value."""
    return json.dumps(ui.state().to_dict(), indent=1)


class _Guard:
    """Checks each raw key of one m8_press / m8_hold call on a fresh screen."""

    def __init__(self, tool: str):
        self.tool, self.sent, self.last, self.at, self.quick = tool, 0, 0, 0.0, False

    def sending(self, combo: str):
        self.sent, self.last, self.at = self.sent + 1, parse_combo(combo), time.time()

    def _screen(self):
        """The screen once it shows the result of the last key. A stale one could hide
        that the cursor is now on SAVE."""
        st = ui.state()
        # EDIT twice is a double tap (new chain, deep clone), which the M8 times: in the
        # song/chain/phrase grids the first EDIT opens no page, so one read will do
        if self.last & KEYS["EDIT"] and st.view in ("SONG", "CHAIN", "PHRASE") and not self.quick:
            self.quick = True
            return st
        self.quick = False
        end = self.at + 0.3
        while self.last and time.time() < end and m8.screen.content_updated < self.at:
            time.sleep(0.01)
        end = time.time() + 1.5
        st = ui.state()
        while time.time() < end:                    # two equal reads, 0.1 s apart
            time.sleep(0.1)
            st, old = ui.state(), st
            if (st.title, st.cursor, st.cursor_label()) == (old.title, old.cursor,
                                                            old.cursor_label()):
                return st
        raise M8UIError(f"refused: the screen doesn't settle. {self.sent} keys were sent "
                        f"before this one, nothing after.")

    def check(self, combo: str, held: str = ""):
        chord = parse_combo(combo) | (parse_combo(held) if held else 0)
        if not chord & KEYS["EDIT"]:
            return
        why = guard.check(self._screen(), combo, held)
        if why:
            raise M8UIError(
                f"refused {held + ' + ' if held else ''}{combo}: {why}. {self.sent} keys were "
                f"sent before it, and nothing after. Ask the user first; only if they agree to "
                f"exactly this action, call {self.tool} with allow_dangerous=True.")


@mcp.tool()
@ui_tool
def m8_read_song(rows: str = "00-0F", depth: str = "phrases", resume: str | None = None) -> str:
    """Read the whole song in one call, as JSON. Read-only: it never presses EDIT.
    rows: song rows, hex ("00-0F", "12"). depth: "song" (the chain grid), "chains" (plus
    their phrases and transposes), "phrases" (plus every step, in m8_write_phrase's fields),
    "all" (plus the instrument names).
    used_by lists where each chain and phrase plays: check it before changing a shared one
    (it counts only the rows read). Empty steps and rows are left out.
    complete=false: time ran out. "missing" says what isn't read yet; call again with
    resume=<token> for the rest. Never treat an incomplete read as the whole song.
    The M8 pages through the song on screen meanwhile (it can keep playing) and returns to
    where it was. About a second per chain and per phrase."""
    return json.dumps(songread.read_song(ui, rows, depth, resume), separators=(",", ":"))


@mcp.tool()
@ui_tool
def m8_press(keys: list[str], repeat: int = 1, allow_dangerous: bool = False) -> str:
    """Tap buttons/combos, e.g. ["SHIFT+UP", "DOWN", "EDIT+RIGHT"]. Returns the screen.
    EDIT is refused where it could load, save, wipe or recall something (LOAD, SAVE, NEW,
    RENDER, CLEAR..., file browsers, prompts, SYSTEM, unknown pages, SHIFT+EDIT in MIXER).
    allow_dangerous=True skips that check: set it only after the user agreed to that
    exact action, and send only the keys for it."""
    for k in keys:
        parse_combo(k)                      # a typo stops the call before any key is sent
    g = _Guard("m8_press")
    for _ in range(max(1, repeat)):
        for k in keys:
            if not allow_dangerous:
                g.check(k)
            g.sending(k)
            m8.press(k)
    return m8.text()


@mcp.tool()
@ui_tool
def m8_hold(held: str, taps: list[str], allow_dangerous: bool = False) -> str:
    """Hold a key (or chord, e.g. "EDIT" or "SHIFT+OPTION"), tap `taps` while it stays
    down, and return the screen BEFORE and AFTER releasing it. For hold-style M8 actions,
    e.g. m8_hold("EDIT", ["DOWN", "RIGHT"]) on an FX command cell opens the Effect Help
    view, moves the highlight and inserts that command on release.
    EDIT is refused in the same places as in m8_press; allow_dangerous=True skips that
    check: set it only after the user agreed to that exact action."""
    for k in [held, *taps]:
        parse_combo(k)
    g = _Guard("m8_hold")

    def check(combo, down):
        g.check(combo, down)
        g.sending(combo)
    held_text = m8.hold(held, taps, peek=m8.text, check=None if allow_dangerous else check)
    return f"--- while holding {held}:\n{held_text}\n--- after release:\n{m8.text()}"


@mcp.tool()
@ui_tool
def m8_redraw() -> str:
    """Force a full screen resend (use if the text grid looks stale or garbled)."""
    m8.redraw()
    return m8.text()


@mcp.tool()
@ui_tool
def m8_keyjazz(notes: list[int], velocity: int = 100, duration_ms: int = 250,
               listen: bool = False, label: str | None = None) -> list:
    """Audition notes on the current instrument (M8 keyjazz note numbers, one after
    another). listen=True records while they play and returns the analysis - the way to
    hear single notes (separate m8_keyjazz and m8_listen calls can't overlap).
    On a phrase's note column the M8 would write the notes into the song, so the cursor
    is moved to the velocity column first."""
    ui.leave_note_column()
    if not listen:
        for n in notes:
            m8.keyjazz(n, velocity)
            time.sleep(duration_ms / 1000)
            m8.keyjazz_off()
            time.sleep(0.02)
        return ["ok"]
    total = 0.1 + len(notes) * (duration_ms / 1000 + 0.02) + 0.3
    rec = ears.Recorder(total).start()              # returns once audio is flowing
    try:
        time.sleep(0.1)
        for n in notes:
            m8.keyjazz(n, velocity)
            time.sleep(duration_ms / 1000)
            m8.keyjazz_off()
            time.sleep(0.02)
        audio, sr = rec.finish()
    finally:
        rec.close()                                 # never leave a live audio stream behind
    t1 = time.time()
    rep, png = _analyze_watched(audio, sr, label, None)
    rep += f"\n(recorded {len(audio) / sr:.1f}s, analysed {time.time() - t1:.1f}s)"
    return [f"Played keyjazz {notes} (MIDI numbers: 60 = C4)\n\n" + rep
            + _keep(audio, sr, label or "keyjazz"), _img(png)]


# ------------------------------------------------------- high-level edits --

@mcp.tool()
@ui_tool
def m8_view(view: str, id: str | None = None) -> str:
    """Go to a view: SONG, CHAIN, PHRASE, INSTRUMENT, TABLE, MIXER, GROOVE, PROJECT,
    EFFECTS, MODS, POOL, SCALE, ... and pages opened with EDIT: "MIX EQ", "SCOPE" (limiter,
    DJ filter, OTT), "MIDI SETTINGS", "MIDI MAPPING", "TIME STATS", "SYSTEM".
    id (hex) picks the instrument for INSTRUMENT / MODS / TABLE: m8_view("TABLE", id="07")
    opens instrument 07's table (without id these show the current instrument).
    Learns the view map as it goes."""
    st = ui.goto_id(view, id) if id is not None else ui.goto_view(view)
    return json.dumps(st.to_dict(), indent=1)


@mcp.tool()
@ui_tool
def m8_goto(row: str | None = None, col: int | None = None) -> str:
    """Move the cursor to grid row label (hex, e.g. "0A") and column index (0-based)."""
    st = ui.goto(row, col)
    return json.dumps(st.to_dict()["cursor"])


@mcp.tool()
@ui_tool
def m8_set(value: str, row: str | None = None, col: int | None = None,
           search_fx: bool = False) -> str:
    """Set one cell (moves there first if row/col given). Notes like "C-4"/"C4"/"F#2",
    "OFF" for a note-off, hex like "7F", FX commands like "ARP" or instrument ones like
    "VOL"/"CUT"/"EA1", "" or "---" to clear. Verified on screen; a failed edit restores
    the cell. FX commands are picked from the M8's Effect Help view, so any command the
    track's instrument offers works (m8_fx_list shows them). search_fx is for old
    firmware without that view."""
    return f"set to {ui.set_value(value, row, col, search_fx=search_fx)}"


@mcp.tool()
@ui_tool
def m8_write(cells: list[dict], expect_id: str | None = None) -> str:
    """Set many cells in the current grid view: [{"row":"0","col":0,"value":"C-4"}, ...].
    expect_id guards against writing into the wrong phrase/chain/table."""
    st = ui.state()
    note = songread.usage_note(ui, st.view, st.header_id)       # as known before this write
    return "\n".join(ui.write_grid(cells, expect_id)) + note


@mcp.tool()
@ui_tool
def m8_pattern(kind: str, options: dict | None = None, track: int | None = None,
               song_row: str = "00", chain_row: str = "0", write: bool = False,
               audition: bool = False, bpm: float = 120,
               audition_instr: str | None = None) -> list:
    """Generate a phrase. kind:
      "drums" (Euclidean): hits, steps=16, rotate, note="C-4", vel=0x60, accent=0x7F,
        accent_first, instr, ratchet=[steps with RET]
      "hats": seed, note="C-6", instr, density (1 = all 16ths), base velocity, roll
      "acid": seed, root="A-3", scale (minor major phrygian dorian minor_pent harmonic),
        density, slide (chance of PSL), accent, octave (chance of +12), instr
    Same seed = same pattern. Without write it only shows the steps.
    audition=True plays it over MIDI on `track`'s channel (needs track) and listens. MIDI
      plays the instrument set as INST# for that channel in MIDI SETTINGS; audition_instr
      (or options' instr) points the channel at that instrument for the audition and
      sets it back afterwards.
    write=True writes it into the phrase of `track` at song_row/chain_row (verified,
    m8_undo reverts). Writing replaces those steps; check what's there first."""
    from . import patterns as P
    try:
        steps = P.generate(kind, options)
    except (ValueError, TypeError) as e:
        raise M8UIError(str(e))
    out = [f"{kind} {options or {}}:\n" + P.show(steps)]
    if audition:
        if track is None:
            raise M8UIError("audition needs track (its MIDI channel plays the pattern)")
        want = (audition_instr or (options or {}).get("instr") or "").upper().zfill(2) \
            if (audition_instr or (options or {}).get("instr")) else None
        st = ui.goto_view("MIDI SETTINGS")
        cur = None
        for r in st.rows:
            toks = [t.text for t in r.tokens]
            if toks and toks[0].upper() == "INST#" and len(toks) > track:
                cur = toks[track]
        note = f"MIDI channel {track} plays instrument {cur}"
        changed = want is not None and cur is not None and want != cur
        if changed:
            ui.set_param("INST#", want, index=track)
            note = f"MIDI channel {track}: instrument {cur} -> {want} for the audition"
        try:
            res = m8_midi_play(P.to_midi(steps, track), bpm=bpm, loops=2, label=f"pattern_{kind}")
        finally:
            if changed:
                ui.goto_view("MIDI SETTINGS")
                ui.set_param("INST#", cur, index=track)
                note += f" (set back to {cur})"
        res = res if isinstance(res, list) else [res]
        res[0] = note + "\n" + res[0]
        out += res
    if write:
        if track is None:
            raise M8UIError("write needs track")
        ui.open_phrase(track, song_row, chain_row)
        n = ui.write_grid(ui.phrase_cells(steps))
        out[0] += f"\nwritten to PHRASE {ui.state().header_id} ({_wrote(n)})"
    return out


@mcp.tool()
@ui_tool
def m8_perform(script: list[dict], bars: int, bpm: float, start_row: str = "00",
               label: str = "performance") -> list:
    """Perform the song live and record it: play from start_row for `bars` bars while
    the script runs on bar numbers (0 = first bar). Events:
      {"bar": 4, "do": "mute" | "unmute" | "solo" | "unsolo", "tracks": [3, 5]}
      {"bar": 8, "do": "clear"}                           (all mutes/solos off)
      {"bar": 12, "do": "filter", "to": "30", "bars": 4}  (DJ filter sweep: 80 open,
                                                           lower = lowpass, higher = highpass)
    Max ~80 s. Nothing in the song is edited; at the end it stops, clears mutes and puts
    the DJ filter back to 80. Returns the log, an energy-per-bar curve and the analysis;
    the recording is saved as a WAV under `label`."""
    from . import show
    log, audio, sr = show.perform(ui, m8, script, bars, bpm, start_row, label)
    curve = show.curve_text(show.bar_loudness(audio, sr, bpm, bars))
    rep, png = _analyze_watched(audio, sr, label, bpm)
    return ["\n".join(log) + "\n" + curve + "\n\n" + rep + _keep(audio, sr, label), _img(png)]


@mcp.tool()
@ui_tool
def m8_mixcheck(roles: dict, row: str = "00", seconds: float = 4.0, apply: bool = False,
                anchor: int | None = None, tolerance: float = 1.5) -> str:
    """Mix assistant. roles: {"1": "kick", "2": "bass", "3": "hat", ...} (roles: kick bass
    sub acid clap snare hat hat_open ride perc lead stab pad arp chord fx vocal).
    Plays the song from `row` (a section where all those tracks play), solos and measures
    each track, compares with club-mix targets relative to the anchor (the kick by
    default) and shows the mixer changes. apply=True sets the mixer volumes, measures
    again and reports the result (m8_undo reverts). Targets are a starting point: the
    user's ears decide."""
    from . import show
    tracks = sorted(int(t) for t in roles)
    roles = {int(t): str(r).lower() for t, r in roles.items()}
    if seconds > 6.5:
        raise M8UIError("seconds must fit in one song row (4 bars at 132 BPM = 7.3 s); use <= 6")
    vrow, vols = show.mixer_volumes(ui)
    levels = show.measure_tracks(ui, m8, tracks, seconds, row)
    mix_lufs, mix_peak = levels.pop(0)
    anchor_t, plan = show.plan(levels, roles, vols, anchor, tolerance)
    out = [f"section at row {row}, mix: {mix_lufs:.1f} LUFS, peak {mix_peak:.1f} dBFS",
           show.plan_text(anchor_t, plan)]
    if apply:
        changes = [p for p in plan if p["new_vol"] != p["vol"]]
        if not changes:
            out.append("nothing to change (all within tolerance)")
        else:
            for p in changes:
                vrow, _ = show.mixer_volumes(ui)
                show.set_volume(ui, vrow, p["track"], p["new_vol"])
            after = show.measure_tracks(ui, m8, [p["track"] for p in changes] + [anchor_t],
                                        seconds, row)
            ref = after[anchor_t][0] - show.ROLE_TARGETS[roles[anchor_t]]
            lines = ["after:"]
            for p in changes:
                lines.append(f"  track {p['track']} {p['role']}: {after[p['track']][0]:.1f} LUFS "
                             f"(target {ref + show.ROLE_TARGETS[p['role']]:.1f})")
            lines.append(f"mix after: {after[0][0]:.1f} LUFS, peak {after[0][1]:.1f} dBFS")
            out.append("\n".join(lines))
    ui.goto_view("SONG")
    return "\n\n".join(out)


@mcp.tool()
@ui_tool
def m8_recipe(action: str = "list", name: str | None = None, instrument: str | None = None,
              notes: str | None = None) -> str:
    """Named instrument sounds (nothing is stored on the M8).
    action "list": built-in and saved recipes with their notes.
    action "apply": set instrument `instrument` (hex) to recipe `name`: TYPE, its page and
      its modulators, each value verified (other settings are left as they are; use an
      empty instrument for a clean result). m8_undo reverts it.
    action "save": read instrument `instrument`'s page and mods and store them as `name`
      (with optional `notes`), to reuse in any song.
    Built-in: acid303, kick, hat_closed, hat_open, clap, perc_wood, stab_dark."""
    from . import recipes as R
    path = STATE / "recipes.json"
    user = R.load_user(path)
    a = action.lower()
    if a == "list":
        lines = [f"{k} ({v['type']}, built-in): {v.get('notes', '')}" for k, v in R.BUILTIN.items()]
        lines += [f"{k} ({v['type']}, saved): {v.get('notes', '')}" for k, v in user.items()]
        return "\n".join(lines)
    if not name or instrument is None:
        raise M8UIError(f'{a} needs name and instrument (e.g. name="acid303", instrument="01")')
    key = name.strip().lower()
    if a == "apply":
        rec = user.get(key) or R.BUILTIN.get(key)
        if rec is None:
            raise M8UIError(f"no recipe '{name}'; m8_recipe('list') shows them")
        rep = R.apply(ui, rec, instrument)
        return "\n".join(rep) + (f"\nTip: {rec['notes']}" if rec.get("notes") else "")
    if a == "save":
        if key in R.BUILTIN:
            raise M8UIError(f"'{name}' is a built-in recipe; pick another name")
        st = ui.goto_id("INSTRUMENT", instrument)
        typ = st.rows[0].tokens[1].text if st.rows and len(st.rows[0].tokens) > 1 else None
        if not typ or typ.upper() == "NONE":
            raise M8UIError(f"instrument {instrument} has no sound (TYPE NONE)")
        params = R.read_pairs(st)
        mods = R.read_pairs(ui.goto_id("MODS", instrument))
        ui.goto_id("INSTRUMENT", instrument)
        user[key] = {"type": typ.upper(), "params": params, "mods": mods,
                     "notes": notes or f"saved from instrument {instrument}"}
        R.save_user(path, user)
        return f"saved '{key}': {typ} with {len(params)} settings and {len(mods)} mod settings"
    raise M8UIError('action must be "list", "apply" or "save"')


@mcp.tool()
@ui_tool
def m8_arrange(rows: list[list], start_row: str = "00", bars: int | None = None,
               silence_chain: str | None = None, silence_phrase: str = "FE") -> str:
    """Lay out the song in one call and keep every track in step.
    rows: song rows from start_row down, each a list of up to 8 entries (tracks 1-8):
    a chain id ("02"), "-" = this track is silent here, "--" = clear the cell,
    "" / null = leave the cell alone. Example (intro, then full):
    [["01","-","03"], ["01","02","03"]].
    Every chain used is extended to `bars` phrases by repeating its phrases (default: the
    longest chain used), so all tracks change sections together. Silent cells get an
    empty chain (silence_chain, default an unused id from FE down, filled with the empty
    phrase silence_phrase; both are checked to be empty). m8_undo reverts it."""
    out = ui.arrange(rows, start_row, bars, silence_chain, silence_phrase)
    return "\n".join(out) + "\n" + m8.text()


@mcp.tool()
@ui_tool
def m8_open_phrase(track: int, song_row: str = "00", chain_row: str = "0") -> str:
    """Navigate song -> chain -> phrase for track 1-8. Creates a new chain/phrase if empty."""
    return json.dumps(ui.open_phrase(track, song_row, chain_row).to_dict(), indent=1)


def _wrote(report: list[str]) -> str:
    """"wrote N cells", and what is left if write_grid ran out of time."""
    left = [r for r in report if r.startswith("STOPPED")]
    return "\n".join([f"wrote {len(report) - len(left)} cells"] + left)


@mcp.tool()
@ui_tool
def m8_write_phrase(steps: list[dict], track: int | None = None, song_row: str = "00",
                    chain_row: str = "0") -> str:
    """Write steps into a phrase. steps: [{"step": 0, "note": "C-3", "vel": "60",
    "instr": "00", "fx1": "ARP", "fx1v": "37"}, ...] (fields optional; step 0-15).
    note "OFF" writes a note-off (needed to release ADSR envelopes); FX commands can be
    any the instrument offers (sequencer, instrument, modulator, mixer).
    With track given it first opens that phrase (m8_open_phrase); otherwise writes to the
    phrase on screen. Every value is verified; m8_undo reverts."""
    if track is not None:
        ui.open_phrase(track, song_row, chain_row)
    st = ui.state()
    if st.view != "PHRASE":
        raise M8UIError(f"not in PHRASE view (in {st.view}); pass track= or open a phrase")
    note = songread.usage_note(ui, "PHRASE", st.header_id)
    out = ui.write_grid(ui.phrase_cells(steps))
    return f"PHRASE {ui.state().header_id}: {_wrote(out)}{note}\n" + m8.text()


@mcp.tool()
@ui_tool
def m8_set_param(label: str, value: str, after: str | None = None, nth: int = 1,
                 index: int = 1) -> str:
    """In instrument/mixer/effects/EQ/scope/settings views: set the value next to a label,
    e.g. ("CUTOFF", "40"); named values by their hex part ("01" for 01LOWPASS); plain or
    signed numbers as shown ("-3.25" EQ gain, "1000" EQ freq).
    Repeated labels (effect settings: MOD DEPTH under MODFX and REVERB, WIDTH three
    times): after="REVERB" searches below that heading, nth=2 takes the 2nd match.
    Rows with several values: index=2 takes the 2nd (MIX EQ: GAIN index 1/2/3 = LOW/MID/
    HIGH). On MIX SCOPE, ATK/REL (LIM), TYPE/RES (DJF), TIME/COLOR (OTT) and SOFT CLIP
    (MIX) are found by moving to their parent first."""
    return f"{label} = {ui.set_param(label, value, after=after, nth=nth, index=index)}"


@mcp.tool()
@ui_tool
def m8_name(name: str, view: str | None = "PROJECT", label: str = "NAME") -> str:
    """Type a name into a NAME field through the M8's on-screen keyboard: the song name
    (view "PROJECT", the default; set it before saving), or the instrument name (view
    "INSTRUMENT", the current instrument). view=None uses the page on screen (e.g. the
    RENDER page). Up to 12 characters from A-Z 0-9 space _ - + ! @ # $ % ^ & = ( );
    letters are typed in upper case. Changes only the name in memory: saving is a separate
    step (ask the user first)."""
    if view:
        ui.goto_view(view)
    return f"{label} = {ui.set_name(name, label)}"


@mcp.tool()
@ui_tool
def m8_fx_list(row: str | None = None, col: int | None = None) -> str:
    """List every FX command the M8 offers on an FX command cell (PHRASE or TABLE view;
    moves there if row/col given). Reads the Effect Help view, which depends on the
    track's instrument; the cell is left unchanged."""
    if row is not None or col is not None:
        ui.goto(row, col)
    return " ".join(ui.fx_catalog())


@mcp.tool()
@ui_tool
def m8_mute_solo(action: str, tracks: list[int] | None = None) -> str:
    """Latched mute/solo (the M8 way: release OPTION first so it stays on).
    action "mute" or "solo" toggles it on each of `tracks` (1-8); "clear" removes all
    mutes and solos. Works from the song view; the user hears it at once."""
    a = action.lower()
    if a == "clear":
        m8.press("OPTION+SHIFT+PLAY")
        return "cleared all mutes and solos\n" + m8.text()
    if a not in ("mute", "solo") or not tracks:
        raise M8UIError('action must be "mute", "solo" (with tracks) or "clear"')
    st = ui.goto_view("SONG")
    row = st.cursor_label() or "00"
    combo = "OPTION+SHIFT" if a == "mute" else "OPTION+PLAY"
    for t in tracks:
        if not 1 <= int(t) <= 8:
            raise M8UIError(f"track {t} is not 1-8")
        ui.goto(row, int(t) - 1)
        m8.press(combo, release_mods_first=True)
    return f"{a} toggled on tracks {', '.join(map(str, tracks))}; now {_mute_flags()}\n" + m8.text()


def _mute_flags() -> str:
    """Read the song header ("1M 2  3 ... 7S"): M = muted, S = soloed."""
    import re as _re
    rows, _ = m8.grid()
    for r in rows[:4]:
        if _re.match(r"^\s*1[MS ]?\s+2", r):
            flags = _re.findall(r"([1-8])([MS])", r)
            return ", ".join(f"track {t} {'muted' if f == 'M' else 'solo'}" for t, f in flags) \
                or "no mutes or solos"
    return "mute/solo state not readable here"


@mcp.tool()
@ui_tool
def m8_selection(action: str, row: str, col: int, to_row: str | None = None,
                 to_col: int | None = None, dest_row: str | None = None,
                 dest_col: int | None = None) -> str:
    """Selection mode in the current grid view (song/chain/phrase/table/groove).
    The block is row..to_row × col..to_col (rows hex labels, cols 0-based as in m8_state).
    action: "copy" (to the M8's copy buffer), "cut" (clear the block, kept in the buffer),
    "paste" (paste the buffer at row/col), "copy_to" / "move" (copy or cut, then paste at
    dest_row/dest_col), "interpolate" (one column: fill between the first and last value).
    Changes are checked on screen and m8_undo reverts them."""
    out = ui.selection(action, row, col, to_row, to_col, dest_row, dest_col)
    return "\n".join(out) + "\n" + m8.text()


@mcp.tool()
@ui_tool
def m8_live(on: bool) -> str:
    """Switch the song view's LIVE mode on or off (SHIFT+LEFT in SONG). In live mode PLAY
    on a song cell cues that chain for its track (it starts when the playing chain ends,
    per PROJECT LIVE QUANTIZ) and SHIFT+PLAY stops that track."""
    st = ui.goto_view("SONG")
    if ("LIVE" in st.title.upper()) != on:
        m8.press("SHIFT+LEFT")
        st = ui.state()
    if ("LIVE" in st.title.upper()) != on:
        raise M8UIError(f"live mode didn't switch {'on' if on else 'off'}\n" + m8.text())
    return f"live mode {'on' if on else 'off'}\n" + m8.text()


@mcp.tool()
@ui_tool
def m8_snapshot(action: str) -> str:
    """Song snapshot in the M8's memory (mixer view, M8 manual): action "take" stores the
    whole song; "recall" replaces the current song with the stored one. Nothing is
    written to the SD card. Take one before big edits. Recall throws away every change
    since the snapshot, so ask the user before recalling."""
    a = action.lower()
    if a not in ("take", "recall"):
        raise M8UIError('action must be "take" or "recall"')
    ui.goto_view("MIXER")
    m8.press("SHIFT+OPTION" if a == "take" else "SHIFT+EDIT")
    text = m8.text()
    if "SNAPSHOT" not in text:      # fw 6.6.4 shows "STORED SONG SNAPSHOT"
        raise M8UIError(f"no snapshot message on screen; check it\n{text}")
    return f"snapshot {a}\n" + text


@mcp.tool()
@ui_tool
def m8_clone(row: str | None = None, col: int | None = None, deep: bool = False) -> str:
    """Clone the chain (SONG view), phrase (CHAIN view) or instrument (PHRASE instrument
    column) under the cursor into a new unused number and put it in the cell: hold SHIFT,
    tap OPTION, tap EDIT (fw 6.6.4 shows "CLONED CHAIN"). deep=True (SONG view only) also
    copies every phrase inside the chain (EDIT double-tapped), so the new chain can be
    changed without touching the original's phrases. Undo with m8_undo (the copies stay
    in memory, unused)."""
    st = ui.goto(row, col) if (row is not None or col is not None) else ui.state()
    if deep and st.view != "SONG":
        raise M8UIError("deep clone works on a chain in SONG view")
    ri, ci = st.cursor
    old = st.cell(ri, ci)
    if old in ("--", "---", None):
        raise M8UIError("nothing to clone: the cell is empty")
    shown = m8.hold("SHIFT", ["OPTION", "EDIT", "EDIT"] if deep else ["OPTION", "EDIT"],
                    peek=m8.text) or ""
    after = m8.text()
    if "RENDER" in shown.upper() or "RENDER" in after.upper():
        # in selection mode a double EDIT opens "selection to sample": cancel it
        m8.press("OPTION")
        m8.redraw()
        raise M8UIError("the M8 opened the render dialog instead of cloning; it was "
                        "cancelled with OPTION. Nothing was cloned.\n" + m8.text())
    m8.redraw()
    st2 = ui.state()
    new = st2.cell(*st2.cursor) if st2.cursor else None
    if "CLONE" not in (shown + after).upper() or new in (None, old):
        raise M8UIError(f"clone didn't happen (cell shows {new})\n" + m8.text())
    ui._record({"view": st.view, "id": st.header_id,
                "row": st.rows[ri].label if st.is_grid else ri, "col": ci, "old": old, "new": new})
    msg = next((l.strip() for l in (shown + "\n" + after).splitlines() if "CLONE" in l.upper()), "")
    return f"{st.view} cell {old} -> new {new}" + (" (deep)" if deep else "") + (f": {msg}" if msg else "")


@mcp.tool()
@ui_tool
def m8_undo(n: int = 1) -> str:
    """Revert the last n edit CALLS (a whole m8_write_phrase counts as one) made through
    m8_set/m8_write/m8_write_phrase/m8_set_param. The journal survives server restarts."""
    return "\n".join(ui.undo(n)) or "nothing to undo"


@mcp.tool()
def m8_journal(last: int = 20) -> str:
    """Show recent edits (what m8_undo would revert)."""
    with DEVICE:
        return "\n".join(f"#{e.get('g', '?')} {e.get('call', '')}: {e['view']} {e['id'] or ''} "
                     f"{e['row']}:{e['col']} {e['old']} -> {e['new']}"
                     for e in ui.journal[-last:]) or "no edits yet"


@mcp.tool()
@ui_tool
def m8_play(song: bool = True, action: str = "toggle") -> str:
    """Start or stop playback. action: "play", "stop" or "toggle" (default).
    play: song=True plays the song from the song cursor row (SHIFT+PLAY), else the current
    view (PLAY). stop: stops whatever plays. The state is read from the play-head marker
    on the song/chain/phrase screen, so "stop" never starts playback by mistake."""
    a = action.lower()
    if a not in ("play", "stop", "toggle"):
        raise M8UIError('action must be "play", "stop" or "toggle"')
    playing = _is_playing()
    if playing is None and a in ("stop", "toggle"):
        ui.goto_view("SONG")
        playing = _is_playing()
    if a == "toggle":
        a = "stop" if playing else "play"
    if a == "stop":
        if playing is False:
            return "already stopped"
        if _is_live():
            # PLAY in the live song view cues the chain under the cursor again (and in the
            # mixer it doesn't stop reliably): leave LIVE mode, stop all, go back to it
            m8.press("SHIFT+LEFT")
            if _is_live():
                raise M8UIError("couldn't leave LIVE mode to stop; still playing")
            m8.press("PLAY")
            time.sleep(0.3)
            m8.press("SHIFT+LEFT")
            return "stopped" if not _is_playing() else "ERROR: still playing\n" + m8.text()
        m8.press("PLAY")
        time.sleep(0.3)
        if _is_playing():
            m8.press("PLAY")          # a tap can be swallowed: one retry
            time.sleep(0.3)
        return "stopped" if not _is_playing() else "ERROR: still playing\n" + m8.text()
    if playing:
        return "already playing"
    m8.press("SHIFT+PLAY" if song else "PLAY")
    time.sleep(0.3)
    now = _is_playing()
    return "playing" if now is not False else "ERROR: didn't start\n" + m8.text()


def _is_live() -> bool:
    st = ui.state()
    return st.view == "SONG" and "LIVE" in st.title.upper()


PLAY_MARK = r"^[\s<]*[0-9A-F]{1,2}(?:>|\s.*>)"


def _is_playing():
    """True if a play-head marker shows before a cell ("00>01", " 1>05", "04 01 02>03") on a
    song/chain/phrase screen; False only on the song screen with no marker (a chain or
    phrase screen shows the marker only while that chain/phrase plays); else None.
    The marker blinks in LIVE mode, so there "no marker" has to last 1.5 s."""
    playing = _marker_shown()
    if playing is False and _is_live():
        end = time.time() + 1.5
        while playing is False and time.time() < end:
            time.sleep(0.05)
            playing = _marker_shown()
    return playing


def _marker_shown():
    import re as _re
    rows, _ = m8.grid()
    st = ui.state()
    if st.view not in ("SONG", "CHAIN", "PHRASE"):
        return None
    if any(_re.match(PLAY_MARK, r) for r in rows):
        return True
    return False if st.view == "SONG" else None


# ------------------------------------------------------------------- ears --

@mcp.tool()
def m8_listen(seconds: float = 8.0, label: str | None = None, bpm: float | None = None) -> list:
    """Record the M8's audio and analyse it: LUFS, peak/clipping, band balance, brightness,
    width, onsets/tempo, timing vs grid + swing (pass bpm for accuracy), key guess.
    label stores it for m8_compare (e.g. "before", "after")."""
    t0 = time.time()
    with DEVICE:
        audio, sr = ears.record(seconds)
    t1 = time.time()
    rep, png = _analyze_watched(audio, sr, label, bpm)
    rep += f"\n(recorded {t1 - t0:.1f}s, analysed {time.time() - t1:.1f}s)" + _keep(audio, sr, label)
    return [rep, _img(png)]


@mcp.tool()
@ui_tool
def m8_listen_tracks(tracks: list[int], seconds: float = 6.0, bpm: float | None = None) -> list:
    """Solo each track in turn (song must be playing), record and analyse it separately.
    Results are stored as labels "track1".."track8". Clears solos afterwards."""
    st = ui.goto_view("SONG")
    row = st.cursor_label() or "00"
    out = []
    try:
        for t in tracks:
            ui.goto(row, t - 1)
            m8.press("OPTION+PLAY", release_mods_first=True)
            time.sleep(0.3)
            audio, sr = ears.record(seconds)
            rep, png = _analyze_watched(audio, sr, f"track{t}", bpm)
            rep += _keep(audio, sr, f"track{t}")
            m8.press("OPTION+SHIFT+PLAY")
            time.sleep(0.2)
            out += [rep, _img(png)]
    finally:
        m8.press("OPTION+SHIFT+PLAY")
    return out


@mcp.tool()
def m8_compare(a: str, b: str) -> list:
    """Compare two stored recordings/references (labels from m8_listen, m8_listen_tracks,
    m8_reference, or "last"): loudness, balance, brightness, spectral difference plot."""
    rep, png = ears.compare(a, b)
    return [rep, _img(png)]


@mcp.tool()
def m8_reference(path: str, label: str = "ref") -> list:
    """Analyse a reference WAV on this computer (a track the user wants to sound like) and
    store it under label for m8_compare."""
    audio, sr = ears.load_wav(path)
    rep, png = ears.analyze(audio, sr, label)
    return [rep, _img(png)]


# ------------------------------------------------------------------- MIDI --

@mcp.tool()
def m8_midi_play(events: list[dict], bpm: float = 120, loops: int = 2, steps_per_beat: int = 4,
                 sync: str = "free", listen: bool = True, label: str | None = None) -> list:
    """Play a pattern on the M8 over USB MIDI instantly (no tracker editing).
    events: [{"ch": 1, "step": 0, "note": "C3", "vel": 100, "len": 1}, ...]; ch = track's
    MIDI input channel (default track N = ch N), step = 16th index, len in steps.
    sync: "free" (own clock), "lead" (sends MIDI clock/start; M8 SYNC IN = MIDI follows),
    "follow" (waits for the M8 to start and plays on its clock; M8 SYNC OUT = clock).
    listen=True records while playing and returns the analysis (stored under label)."""
    res = {}
    midi.out()                       # fail on a missing MIDI port BEFORE opening audio
    if not listen:
        return [midi.play(events, bpm, loops, steps_per_beat, sync)]
    dur = midi.duration(events, bpm, loops, steps_per_beat) + (8 if sync == "follow" else 0.6)
    rec = ears.Recorder(dur).start()                # returns once audio is flowing
    try:
        time.sleep(0.05)
        summary = midi.play(events, bpm, loops, steps_per_beat, sync)
        res["audio"], res["sr"] = rec.finish()
    finally:
        rec.close()
    t1 = time.time()
    rep, png = _analyze_watched(res["audio"], res["sr"], label, bpm)
    rep += f"\n(recorded {len(res['audio']) / res['sr']:.1f}s, analysed {time.time() - t1:.1f}s)"
    rep += _keep(res["audio"], res["sr"], label or "midi")
    return [summary + "\n\n" + rep, _img(png)]


@mcp.tool()
def m8_midi_cc(ch: int, cc: int, value: int) -> str:
    """Send a MIDI CC (for parameters mapped on the M8's MIDI MAPPING page)."""
    midi.cc(ch, cc, value)
    return "ok"


@mcp.tool()
def m8_midi_stop() -> str:
    """All notes off on all channels."""
    midi.panic()
    return "ok"


@mcp.tool()
def m8_devices() -> str:
    """List audio inputs and MIDI ports (debug when the M8 isn't found)."""
    return ears.devices()


def _prewarm():
    """Import matplotlib and draw once in the background so the first m8_listen is fast."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig = plt.figure(figsize=(1, 1))
        fig.savefig(__import__("io").BytesIO(), format="png")
        plt.close(fig)
    except Exception:
        pass


def _quiet_stderr():
    """Send everything the server would print to stderr (warnings, logging, C libs) to a
    log file. A stdio MCP client may not drain stderr while a call runs; once the pipe
    buffer fills, the next warning blocks the whole server until the client gives up."""
    import faulthandler
    import logging
    import warnings
    log = open(STATE / "server.log", "a", buffering=1, encoding="utf-8")
    try:
        os.dup2(log.fileno(), 2)          # C-level writes to fd 2 as well
    except OSError:
        pass
    sys.stderr = log
    logging.basicConfig(stream=log, level=logging.WARNING,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.captureWarnings(True)
    warnings.simplefilter("default")
    faulthandler.enable(file=log)
    log.write(f"\n--- m8-mcp start {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    return log


LOG = None


def main():
    global LOG
    LOG = _quiet_stderr()
    threading.Thread(target=_prewarm, daemon=True).start()
    mcp.run()


if __name__ == "__main__":
    main()
