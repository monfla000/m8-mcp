"""The key guard: raw key presses must not load, save, wipe or recall by accident."""
import os
os.environ["M8_KEY_GAP"] = "0.004"
import copy
import time

import pytest

import m8_mcp.server as srv
from m8_mcp.fake import FakeM8
from m8_mcp.protocol import KEYS, M8
from m8_mcp.ui import UI, M8UIError, parse_state
from test_real_device import FW600, FW662

EDIT = KEYS["EDIT"]


class Tap(FakeM8):
    """Simulator that logs the bytes it receives; `lag` delays what the screen shows."""
    lag = 0.0

    def __init__(self):
        self.sent = []
        self.late = []
        super().__init__()

    def write(self, b):
        self.sent.append(bytes(b))
        super().write(b)

    def read(self):
        data = super().read()
        if data:
            self.late.append((time.time() + self.lag, data))
        if self.late and self.late[0][0] <= time.time():
            return self.late.pop(0)[1]
        return b""

    def masks(self):
        return [b[1] for b in self.sent if b[:1] == b"C"]


@pytest.fixture
def dev(monkeypatch):
    fake, m8 = Tap(), M8()
    m8.connect(fake)
    ui = UI(m8)
    monkeypatch.setattr(srv, "m8", m8)
    monkeypatch.setattr(srv, "ui", ui)
    fake.sent.clear()
    yield fake, m8, ui
    m8.close()


def page(title, *lines, cursor=None):
    """State of a label page with the cursor on the text `cursor` (None: no cursor)."""
    rows = [title, "", *lines]
    hl = set()
    if cursor:
        y = next(i for i, r in enumerate(rows) if i and cursor in r)
        x = rows[y].rindex(cursor)
        hl = {(y, c) for c in range(x, x + len(cursor))}
    return parse_state(rows, hl)


PROJECT = ("PROJECT", "TEMPO        170.00 <>", "MIDI         SETTINGS MAPPINGS",
           "NAME         SAVE--------", "PROJECT      LOAD SAVE NEW",
           "EXPORT/SHARE RENDER BUNDLE", "CLEAR UNUSED PHRASES INST/TBL",
           "SYSTEM       SETTINGS USB-DRIVE")


# ---- the rule itself

@pytest.mark.parametrize("item", ["LOAD", "NEW", "RENDER", "BUNDLE", "PHRASES", "INST/TBL",
                                  "USB-DRIVE"])
@pytest.mark.parametrize("combo", ["EDIT", "EDIT+RIGHT", "OPTION+EDIT", "SHIFT+EDIT"])
def test_edit_refused_on_action_items(item, combo):
    from m8_mcp import guard
    st = page(*PROJECT, cursor=item)
    assert item in guard.check(st, combo)
    assert item in guard.check(st, combo.replace("EDIT", "").strip("+") or "DOWN", held="EDIT")
    for ok in ("UP", "LEFT", "SHIFT+DOWN", "PLAY", "SHIFT+PLAY", "OPTION"):
        assert guard.check(st, ok) is None


@pytest.mark.parametrize("st", [
    page("INST. 00", "TYPE    WAVSYNTH LOAD SAVE", cursor="SAVE"),
    page("INST. 00", "TYPE    WAVSYNTH LOAD SAVE", cursor="LOAD"),
    page("SCALE 00", "KEY C", "SCALE LOAD SAVE", cursor="SAVE"),
    page("MIDI SETTINGS", "SYNC IN OFF", "DEFAULTS", cursor="DEFAULTS"),
    page("LOAD SAMPLE", "/..", "/DRUMS", "KICK.WAV", cursor="KICK.WAV"),
    page("SELECT SAVE DIRECTORY", "SAVE TO /SONGS", "/..", cursor="SAVE TO /SONGS"),
    page("OVERWRITE EXISTING SONG?", "OK CANCEL", cursor="OK"),
    page("INSTRUMENT EXISTS?", "OK CANCEL", cursor="OK"),   # starts with a known view's word
    page("RENDER", "START 00", cursor="00"),
    page("SYSTEM SETTINGS", "FONT 01", cursor="01"),
    page("SOMETHING NEW", "VALUE 01", cursor="01"),
    page("INST. 00", "CUTOFF 40"),                          # no cursor
    parse_state([], set())])
def test_edit_refused_on_pages(st):
    from m8_mcp import guard
    assert guard.check(st, "EDIT")
    assert guard.check(st, "RIGHT", held="EDIT")
    for ok in ("DOWN", "SHIFT+LEFT", "PLAY", "OPTION"):
        assert guard.check(st, ok) is None


def test_snapshot_recall_refused_only_in_mixer():
    from m8_mcp import guard
    st = page("MIXER", "SPEAKER VOL DF", cursor="DF")
    assert "snapshot" in guard.check(st, "SHIFT+EDIT")
    assert "snapshot" in guard.check(st, "EDIT", held="SHIFT")
    assert guard.check(st, "SHIFT+OPTION") is None and guard.check(st, "EDIT+UP") is None


def test_normal_editing_allowed_on_every_captured_screen():
    """Screens of real M8s: EDIT is refused only in the browser and on LOAD / SAVE."""
    from m8_mcp import guard
    checked = set()
    for (view, _), (st, _) in [*FW600.items(), *FW662.items()]:
        for ri, r in enumerate(st.rows):
            for ci, t in enumerate(r.tokens):
                st2 = copy.copy(st)
                st2.cursor = (ri, ci)
                bad = view == "LOAD" or (not st.is_grid and t.text in ("LOAD", "SAVE"))
                assert bool(guard.check(st2, "EDIT")) == bad, (view, t.text)
                checked.add(view)
    assert {"SONG", "CHAIN", "PHRASE", "TABLE", "INSTRUMENT", "MODS", "POOL", "MIXER"} <= checked


def test_a_song_named_save_can_still_be_edited():
    from m8_mcp import guard
    rows = list(PROJECT)
    st = page(*rows[:1], rows[3], cursor="SAVE--------")
    assert guard.check(st, "EDIT") is None
    st = page("PROJECT", "NAME         SAVE", cursor="SAVE")
    assert guard.check(st, "EDIT") is None


# ---- m8_press

def to_save(ui, fake):
    ui.goto_view("PROJECT")             # cursor on NAME, first character
    ui.press("DOWN")
    ui.press("RIGHT")
    assert ui.state().cell(*ui.state().cursor) == "SAVE"
    fake.sent.clear()


def test_press_stops_before_edit_on_save(dev):
    fake, m8, ui = dev
    ui.goto_view("PROJECT")
    ui.press("UP")
    fake.sent.clear()
    out = srv.m8_press(["DOWN", "DOWN", "RIGHT", "EDIT", "DOWN"])
    assert out.startswith("ERROR") and "SAVE" in out and "3 keys" in out
    assert not any(m & EDIT for m in fake.masks())
    assert fake.actions == [] and fake.cur["PROJECT"] == [2, 1]      # DOWN after it not sent


def test_press_reads_the_cursor_after_a_slow_redraw(dev):
    fake, m8, ui = dev
    ui.goto_view("PROJECT")
    fake.lag = 0.18                     # the screen still shows NAME when EDIT is due
    out = srv.m8_press(["DOWN", "RIGHT", "EDIT"])
    assert out.startswith("ERROR") and "SAVE" in out and fake.actions == []


def test_press_moves_and_plays_on_save(dev):
    fake, m8, ui = dev
    to_save(ui, fake)
    out = srv.m8_press(["PLAY", "LEFT", "RIGHT", "SHIFT+DOWN"])
    assert "ERROR" not in out and fake.view == "SONG"


def test_press_allow_dangerous(dev):
    fake, m8, ui = dev
    to_save(ui, fake)
    srv.m8_press(["EDIT"], allow_dangerous=True)
    assert fake.actions == ["SAVE"]
    assert srv.m8_press(["EDIT"]).startswith("ERROR")               # the save prompt
    assert fake.actions == ["SAVE"]


def test_press_recall_refused_but_snapshot_tool_works(dev):
    fake, m8, ui = dev
    ui.open_phrase(1)
    ui.goto_view("MIXER")
    assert "snapshot" in srv.m8_press(["SHIFT+EDIT"]) and fake.actions == []
    assert "snapshot" in srv.m8_hold("SHIFT", ["EDIT"]) and fake.actions == []
    assert srv.m8_snapshot("take").startswith("snapshot take")
    assert srv.m8_snapshot("recall").startswith("snapshot recall")
    assert fake.actions == ["TAKE", "RECALL"]


def test_press_edits_normally(dev):
    fake, m8, ui = dev
    out = srv.m8_press(["EDIT", "SHIFT+RIGHT", "EDIT", "SHIFT+RIGHT", "EDIT", "EDIT+UP"])
    assert "ERROR" not in out and fake.view == "PHRASE"
    assert fake.phrases[fake.phrase_id][0][0] == 60
    first = fake.chain_id
    srv.m8_press(["SHIFT+LEFT", "SHIFT+LEFT", "DOWN"])
    srv.m8_press(["EDIT", "EDIT"])                       # double tap: a new unused chain
    assert fake.song[1][0] not in (None, first)


# ---- m8_hold

def test_hold_refused_on_save_and_released(dev):
    fake, m8, ui = dev
    to_save(ui, fake)
    out = srv.m8_hold("EDIT", ["RIGHT"])
    assert out.startswith("ERROR") and "SAVE" in out
    assert fake.sent[-1] == b"C\x00" and not any(m & EDIT for m in fake.masks())
    fake.sent.clear()
    out = srv.m8_hold("SHIFT", ["OPTION", "EDIT"])
    assert out.startswith("ERROR") and fake.sent[-1] == b"C\x00"
    assert not any(m & EDIT for m in fake.masks())
    srv.m8_hold("EDIT", [], allow_dangerous=True)
    assert fake.actions == ["SAVE"]


def test_hold_still_opens_effect_help_and_keyboard(dev):
    fake, m8, ui = dev
    ui.open_phrase(1)
    ui.goto("0", 3)
    out = srv.m8_hold("EDIT", ["DOWN", "RIGHT", "RIGHT"])
    assert "ERROR" not in out and fake.phrases[fake.phrase_id][0][3] is not None
    ui.goto_view("PROJECT")
    out = srv.m8_hold("EDIT", ["DOWN", "RIGHT"])
    assert "ERROR" not in out and fake.name[0] is not None


# ---- stop in LIVE mode (PLAY cues the chain under the cursor again there)

def live_rig(fake, ui):
    ui.open_phrase(1)
    ui.open_phrase(3)
    ui.goto_view("SONG")
    assert srv.m8_live(True).startswith("live mode on")


def test_stop_in_live_mode_stops_every_track(dev):
    fake, m8, ui = dev
    live_rig(fake, ui)
    ui.goto("00", 0)
    m8.press("PLAY")
    ui.goto("00", 2)
    m8.press("PLAY")
    assert fake.playing == {0: 0, 2: 0}
    assert srv.m8_play(action="stop") == "stopped"
    assert fake.playing == {} and fake.view == "SONG" and fake.live


def test_stop_in_live_mode_sees_a_track_other_than_1(dev):
    fake, m8, ui = dev
    live_rig(fake, ui)
    ui.goto("00", 2)
    m8.press("PLAY")
    ui.goto("01", 5)                            # cursor on an empty cell
    assert srv.m8_play(action="stop") == "stopped" and fake.playing == {}
    assert srv.m8_play(action="stop") == "already stopped" and fake.playing == {}


def test_stop_in_live_mode_while_the_marker_is_dark(dev):
    import threading
    fake, m8, ui = dev
    live_rig(fake, ui)
    ui.goto("00", 2)
    m8.press("PLAY")
    fake.dark = True
    m8.redraw()

    def on():
        fake.dark = False
        fake._render()
    threading.Timer(0.5, on).start()
    assert srv.m8_play(action="stop") == "stopped" and fake.playing == {}


def test_play_and_stop_in_song_mode(dev):
    fake, m8, ui = dev
    ui.open_phrase(1)
    ui.goto_view("SONG")
    assert srv.m8_play(action="play") == "playing" and fake.playing
    assert srv.m8_play(action="stop") == "stopped" and not fake.playing


# ---- m8_set / m8_set_param

def test_set_refuses_action_items(dev):
    fake, m8, ui = dev
    to_save(ui, fake)
    for call in (lambda: srv.m8_set("01"), lambda: srv.m8_set(""),
                 lambda: srv.m8_set_param("PROJECT", "01"),
                 lambda: srv.m8_set_param("PROJECT", "SAVE", index=2),
                 lambda: srv.m8_set_param("CLEAR UNUSED", "01")):
        out = call()
        assert out.startswith("ERROR") and "refused" in out, out
    assert not any(m & EDIT for m in fake.masks()) and fake.actions == []


def test_set_refuses_browsers_and_prompts(dev):
    fake, m8, ui = dev
    to_save(ui, fake)
    srv.m8_press(["EDIT"], allow_dangerous=True)
    fake.sent.clear()
    assert "refused" in srv.m8_set("")
    assert not any(m & EDIT for m in fake.masks())


def test_cell_edits_wait_for_a_slow_screen(dev):
    """On a busy machine the screen can lag behind the keys (macOS CI): an inserted value
    was missed, reported as an error and left behind in the song."""
    fake, m8, ui = dev
    ui.open_phrase(1)
    m8.wait_quiet()
    fake.lag = 0.3
    assert ui.set_value("E-4", row="0", col=0) == "E-4"
    assert ui.set_value("", row="0", col=0) in ("---", "--")
    assert ui.set_value("OFF", row="0", col=0) == "OFF"


def test_an_unfinished_write_says_so(dev):
    """m8_write_phrase counted the "STOPPED" line as a cell and looked complete."""
    fake, m8, ui = dev
    ui.time_budget = -1
    out = srv.m8_write_phrase([{"step": 0, "note": "C-4"}, {"step": 4, "note": "E-4"}], track=1)
    assert "wrote 1 cells" in out and "STOPPED" in out and "4:0=E-4" in out
