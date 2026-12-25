import os
os.environ["M8_KEY_GAP"] = "0.004"

import pytest
from m8_mcp.fake import FakeM8, FX, NOTE_OFF
from m8_mcp.protocol import M8
from m8_mcp.ui import UI, M8UIError, parse_state, normalize_note


@pytest.fixture
def rig():
    fake = FakeM8()
    m8 = M8()
    m8.connect(fake)
    yield fake, m8, UI(m8)
    m8.close()


def test_state_song(rig):
    fake, m8, ui = rig
    st = ui.state()
    assert st.view == "SONG" and st.is_grid
    assert [r.label for r in st.rows][:3] == ["00", "01", "02"]
    assert len(st.rows) == 16 and all(len(r.tokens) == 8 for r in st.rows)
    assert st.cursor == (0, 0)


def test_goto_scrolls(rig):
    fake, m8, ui = rig
    st = ui.goto("0A", 3)
    assert st.cursor_label() == "0A" and st.cursor[1] == 3
    st = ui.goto("25", 7)
    assert st.cursor_label() == "25" and fake.cur["SONG"] == [0x25, 7]
    st = ui.goto("03", 0)
    assert fake.cur["SONG"] == [3, 0]


def test_open_and_write_phrase(rig):
    fake, m8, ui = rig
    st = ui.open_phrase(1)
    assert st.view == "PHRASE"
    steps = [{"step": 0, "note": "C3", "vel": "70", "instr": "00"},
             {"step": 4, "note": "D#3", "vel": "40"},
             {"step": 8, "note": "G2", "fx1": "RET", "fx1v": "28"},
             {"step": 15, "note": "A#4", "fx2": "VMV", "fx2v": "F0"}]
    ui.write_grid(ui.phrase_cells(steps))
    ph = fake.phrases[fake.phrase_id]
    assert ph[0][:3] == [36, 0x70, 0]
    assert ph[4][:2] == [39, 0x40]
    assert ph[8][0] == 31 and FX[ph[8][3]] == "RET" and ph[8][4] == 0x28
    assert ph[15][0] == 58 and FX[ph[15][5]] == "VMV" and ph[15][6] == 0xF0
    st = ui.state()
    assert st.view == "PHRASE"
    assert [t.text for t in st.rows[8].tokens][:5] == ["G-2", "--", "--", "RET", "28"]


def test_song_has_chain_after_open(rig):
    fake, m8, ui = rig
    ui.open_phrase(3)
    assert fake.song[0][2] is not None
    cid = fake.song[0][2]
    assert fake.chains[cid][0][0] == fake.phrase_id


def test_clear_and_undo(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("C-4", row="2", col=0)
    ui.set_value("7F", row="2", col=1)
    ui.set_value("---", row="2", col=0)
    assert fake.phrases[fake.phrase_id][2][0] is None
    done = ui.undo(3)
    assert len(done) == 3
    assert fake.phrases[fake.phrase_id][2][0] is None and fake.phrases[fake.phrase_id][2][1] is None


def test_undo_partial(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.begin_group("m8_set")
    ui.set_value("E-3", row="1", col=0)
    ui.begin_group("m8_set")
    ui.set_value("G-3", row="1", col=0)
    ui.undo(1)
    assert fake.phrases[fake.phrase_id][1][0] == 40


def test_fx_order_learning(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("TPO", row="0", col=3)
    assert len(ui.fx_order) >= 5
    ui.set_value("CHA", row="1", col=3)
    assert FX[fake.phrases[fake.phrase_id][1][3]] == "CHA"


def test_bad_fx(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    with pytest.raises(M8UIError):
        ui.set_value("ZZZ", row="0", col=3)


def test_views_and_param(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    st = ui.goto_view("INSTRUMENT")
    assert st.view == "INSTRUMENT"
    ui.set_param("VOLUME", "A0")
    assert fake.inst["VOLUME"] == 0xA0
    ui.set_param("CUTOFF", "3C")
    assert fake.inst["CUTOFF"] == 0x3C
    st = ui.goto_view("SONG")
    assert st.view == "SONG"


def test_calibration_learns_step(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("C-7", row="0", col=0)      # from default C-4: forces large steps
    assert ui.large["note"] == 12
    assert fake.phrases[fake.phrase_id][0][0] == 84


def test_expect_id_guard(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    with pytest.raises(M8UIError):
        ui.write_grid([{"row": "0", "col": 0, "value": "C-4"}], expect_id="7E")


def test_note_normalize():
    assert normalize_note("C4") == "C-4"
    assert normalize_note("db3") == "C#3"
    assert normalize_note(60) == "C-4"
    assert normalize_note("F#2") == "F#2"


def test_parse_ignores_track_header():
    rows = ["SONG", "   1  2  3  4  5  6  7  8"] + [f"{r:02X} " + " ".join(["--"] * 8) for r in range(16)]
    st = parse_state(rows, {(2, 3), (2, 4)})
    assert st.rows[0].label == "00" and len(st.rows) == 16
    assert st.cursor == (0, 0)


def test_unknown_fx_rejected_before_any_change(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    with pytest.raises(M8UIError, match="isn't on this M8"):
        ui.set_value("VEL", row="8", col=3)          # a known mistake: refused at once
    with pytest.raises(M8UIError, match="isn't offered here"):
        ui.set_value("QQQ", row="8", col=3)          # the Effect Help view doesn't list it
    assert fake.phrases[fake.phrase_id][8][3] is None and ui.journal == []
    with pytest.raises(M8UIError, match="nothing was written"):
        ui.write_grid(ui.phrase_cells([{"step": 0, "note": "C-3"}, {"step": 8, "fx1": "QQQ"}]))
    assert fake.phrases[fake.phrase_id][0][0] is None      # validated before writing anything
    assert fake.phrases[fake.phrase_id][8][3] is None


def test_fx_picked_from_effect_help_view(rig):
    """fw 6.x: hold EDIT + DOWN opens the Effect Help view; instrument, modulator and
    mixer commands are all reachable from it, empty cell or not."""
    fake, m8, ui = rig
    ui.open_phrase(1)
    assert ui.set_value("VOL", row="1", col=3) == "VOL"      # instrument section
    assert ui.set_value("LT4", row="1", col=3) == "LT4"      # last modulator command
    assert ui.set_value("ARP", row="1", col=3) == "ARP"      # back up to the first section
    assert ui.set_value("OTI", row="2", col=5) == "OTI"      # mixer, empty cell
    ph = fake.phrases[fake.phrase_id]
    assert FX[ph[1][3]] == "ARP" and FX[ph[2][5]] == "OTI" and fake.help is None
    assert "SRV" in ui.fx_known and "XRZ" in ui.fx_known
    ui.goto("3", 3)
    cat = ui.fx_catalog()
    assert {"ARP", "VOL", "EA1", "OTI"} <= set(cat) and ph[3][3] is None   # cell untouched


def test_note_off(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.write_grid(ui.phrase_cells([{"step": 0, "note": "C-4"}, {"step": 4, "note": "OFF"},
                                   {"step": 0, "note": "off"}]))
    ph = fake.phrases[fake.phrase_id]
    assert ph[4][0] == NOTE_OFF and ph[0][0] == NOTE_OFF
    ui.begin_group("set")
    assert ui.set_value("D-4", row="4", col=0) == "D-4"
    ui.undo(1)
    assert ph[4][0] == NOTE_OFF


def test_failed_edit_is_rolled_back(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    with pytest.raises(M8UIError, match="restored"):
        ui.set_value("ZZZ", row="2", col=3, search_fx=True)
    assert fake.phrases[fake.phrase_id][2][3] is None and ui.journal == []


def test_fx_fast_path_uses_known_order(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("OTI", row="0", col=3)      # last in the list: one batch of presses
    assert FX[fake.phrases[fake.phrase_id][0][3]] == "OTI"


def test_fx_reachable_from_other_command_group(rig):
    # fw 6.6.2: a fresh cell gets the last-used command (here DE1, an instrument/mod
    # command) and EDIT+LEFT/RIGHT never leave that group; HOP needs a reseed via ARP.
    from m8_mcp.fake import FX
    fake, m8, ui = rig
    ui.open_phrase(1)
    fake.last["fx"] = FX.index("DE1")
    assert ui.set_value("HOP", row="0", col=3, search_fx=True) == "HOP"
    assert FX[fake.phrases[fake.phrase_id][0][3]] == "HOP"
    fake.last["fx"] = FX.index("LT4")
    ui.write_grid(ui.phrase_cells([{"step": 4, "fx1": "HOP", "fx1v": "FF"}]))
    row = fake.phrases[fake.phrase_id][4]
    assert FX[row[3]] == "HOP" and row[4] == 0xFF


def test_reads_fast_despite_marker_redraws():
    import time
    fake = FakeM8(marker_noise=True)
    m8 = M8()
    m8.connect(fake)
    ui = UI(m8)
    t = time.time()
    for _ in range(5):
        ui.state()
    assert time.time() - t < 2.0          # was 1.5 s per read before the fix
    m8.close()


def test_undo_reverts_whole_calls(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.begin_group("m8_write_phrase")
    ui.write_grid(ui.phrase_cells([{"step": 0, "note": "C-3", "vel": "50"},
                                   {"step": 4, "note": "E-3"}]))
    ui.begin_group("m8_set")
    ui.set_value("G-3", row="4", col=0)
    assert len(ui.undo(1)) == 1                       # just the m8_set
    assert fake.phrases[fake.phrase_id][4][0] == 40
    ui.undo(1)                                        # the whole phrase write
    ph = fake.phrases[fake.phrase_id]
    assert ph[0][0] is None and ph[4][0] is None and ph[0][1] is None


def test_journal_persists(tmp_path):
    from m8_mcp.ui import UI
    fake = FakeM8()
    m8 = M8()
    m8.connect(fake)
    ui = UI(m8, journal_path=tmp_path / "j.json")
    ui.open_phrase(1)
    ui.begin_group("m8_set")
    ui.set_value("D-3", row="0", col=0)
    ui2 = UI(m8, journal_path=tmp_path / "j.json")    # "server restart"
    assert ui2.journal and ui2.journal[-1]["new"] == "D-3"
    ui2.undo(1)
    assert fake.phrases[fake.phrase_id][0][0] is None
    m8.close()


def test_fx_rejected_without_moving_cursor(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    before = list(fake.cur["PHRASE"])
    with pytest.raises(M8UIError, match="velocity"):
        ui.set_value("VEL", row="9", col=3)
    assert fake.cur["PHRASE"] == before


def test_decimal_param_like_tempo(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.goto_view("INSTRUMENT")
    got = ui.set_param("TEMPO", "72")
    assert fake.inst["TEMPO"] == 72.0 and got.startswith("072") or got == "72.00", got
    ui.set_param("TEMPO", "131")
    assert fake.inst["TEMPO"] == 131.0


def test_markers_kept_on_label_pages():
    from m8_mcp.ui import parse_state
    rows = ["INST. 00", "", "TYPE    FMSYNTH       LOAD SAVE", "ALGO    07[A>B]+[C>D]"]
    st = parse_state(rows, set())
    assert any("07[A>B]+[C>D]" in [t.text for t in r.tokens] for r in st.rows)


def test_route_to_pool_uses_real_map(rig):
    fake, m8, ui = rig
    assert ui._path("INSTRUMENT", "POOL") == ["UP", "UP"]          # INSTRUMENT -> MODS -> POOL
    assert ui._path("PHRASE", "EFFECTS") == ["DOWN", "DOWN"]        # via MIXER (manual)


def test_missing_midi_port_opens_no_audio(monkeypatch):
    import m8_mcp.server as srv
    opened = []
    monkeypatch.setattr(srv.ears, "Recorder", lambda *a, **k: opened.append(1))
    def no_port():
        raise RuntimeError("No M8 MIDI output port")
    monkeypatch.setattr(srv.midi, "out", no_port)
    with pytest.raises(RuntimeError, match="No M8 MIDI"):
        srv.m8_midi_play([{"ch": 1, "step": 0, "note": "C3"}], listen=True)
    assert opened == []


def test_set_param_after_heading_and_nth():
    from m8_mcp.ui import parse_state
    rows = [" EFFECT SETTINGS", "",
            " MODFX  MOD TYPE      00CHORUS",
            "        STEREO WIDTH  FF",
            "        REVERB SEND   00",
            " DELAY  FEEDBACK      80",
            "        STEREO WIDTH  FF",
            " REVERB ROOM SIZE     FF",
            "        STEREO WIDTH  FF"]

    class Probe(UI):
        def __init__(self):
            self.went = None
        def state(self):
            return parse_state(rows, set())
        def goto(self, row=None, col=None, max_steps=300):
            self.went = row
            raise M8UIError("stop")          # only the chosen row matters here

    # parsed rows (title and blank line dropped): 0 MODFX, 1 width, 2 REVERB SEND,
    # 3 DELAY, 4 width, 5 REVERB, 6 width
    for kw, want in (({"after": "REVERB"}, 6), ({"after": "DELAY"}, 4), ({"nth": 2}, 4),
                     ({}, 1), ({"after": "REVERB", "label": "ROOM SIZE"}, 5)):
        p = Probe()
        label = kw.pop("label", "STEREO WIDTH")
        with pytest.raises(M8UIError, match="stop"):
            p.set_param(label, "FE", **kw)
        assert p.went == want, (kw, p.went)


def test_lost_connection_gives_clear_error():
    class Dead:
        def read(self):
            return b""
        def write(self, b):
            raise OSError("The device does not recognize the command.")
        def close(self):
            pass
    m = M8(Dead())
    with pytest.raises(RuntimeError, match="connection lost"):
        m.write(b"R")
    assert m.alive() is False


class _NumField(UI):
    """A field with uneven steps, like the EQ FREQ (log scale)."""
    def __init__(self, values, start, default=None):
        self.values, self.i, self.default = values, values.index(start), default
        self.at_default = False
    def state(self):
        return None
    def _read(self, st):
        if self.at_default:
            return str(self.default)
        v = self.values[self.i]
        return f"{v:.2f}" if isinstance(v, float) else str(v)
    def press(self, combo, n=1):
        for _ in range(n):
            if combo == "EDIT+OPTION":
                self.at_default = self.default is not None
                continue
            self.at_default = False
            step = {"EDIT+UP": 8, "EDIT+DOWN": -8, "EDIT+RIGHT": 1, "EDIT+LEFT": -1}[combo]
            self.i = max(0, min(len(self.values) - 1, self.i + step))


def test_seek_number_uneven_steps_and_signed():
    freqs = [20, 22, 25, 30, 35, 40, 50, 60, 70, 80, 90, 98, 100, 102, 113, 125, 140, 160,
             180, 200, 250, 300, 400, 500, 700, 1000, 1500, 2000, 3000, 5000, 8000]
    f = _NumField(freqs, 100)
    assert f._seek_number(2000, "100") == "2000"
    assert f._seek_number(95, "2000") == "98"          # between steps: closest value
    # a default that stepping can't reach (EQ FREQ 1000 between 995 and 1007)
    h = _NumField([796, 850, 900, 950, 995, 1007, 1100], 796, default=1000)
    assert h._seek_number(1000, "796") == "1000"
    assert h._seek_number(1100, "1000") == "1100"
    gains = [round(-12 + 0.25 * i, 2) for i in range(97)]   # -12.00 .. +12.00
    g = _NumField(gains, 0.0)
    assert g._seek_number(-3.25, "0.00") == "-3.25"
    assert g._seek_number(6, "-3.25") == "6.00"


def test_goto_xy_on_2d_mixer_layout():
    from m8_mcp.ui import parse_state
    # the cursor moves on a 2-D layout: (row, x) positions of selectable cells
    layout = {(3, 28): "EQ", (4, 1): "E0", (4, 13): "00", (4, 28): "E0", (5, 28): "00"}
    base = [" MIXER", "", " E0 E0 E0 E0",
            "                            EQ",
            " E0 E0 E0    00 -- 00   MIX E0",
            " MX DE RE    INPUT USB  LIM 00"]

    class Mixer(UI):
        def __init__(self):
            self.pos = (4, 13)
        def state(self):
            y, x = self.pos
            hl = {(y, x + k) for k in range(len(base[y][x:].split()[0]))}
            return parse_state(base, hl)
        def press(self, combo, n=1):
            y, x = self.pos
            cells = sorted(layout)
            if combo in ("UP", "DOWN"):
                ys = sorted({c[0] for c in cells if (c[0] < y if combo == "UP" else c[0] > y)},
                            reverse=combo == "UP")
                if ys:
                    row = [c for c in cells if c[0] == ys[0]]
                    self.pos = min(row, key=lambda c: abs(c[1] - x))
            else:
                row = [c for c in cells if c[0] == y and (c[1] > x if combo == "RIGHT" else c[1] < x)]
                if row:
                    self.pos = min(row, key=lambda c: abs(c[1] - x))
    m = Mixer()
    st = m.goto_word("EQ")                       # up and across from the input volume
    assert m.pos == (3, 28) and st.cell(*st.cursor) == "EQ"
    st = m.state()
    ri = next(i for i, r in enumerate(st.rows) if r.tokens and r.tokens[0].text == "MX")
    m._goto_xy(st, ri, len(st.rows[ri].tokens) - 1)      # the LIM value
    assert m.pos == (5, 28)


def test_goto_xy_escapes_down_up_bounce():
    # real fw 6.6.4 mixer: DOWN from the input volume (x 19) skips the LIM row and
    # lands on the MX send row; UP goes back. The LIM value must still be reached.
    from m8_mcp.ui import parse_state
    base = [" MIXER", "", " E0 E0 E0 E0",
            "                            EQ",
            " E0 E0 E0    00 -- 00   MIX E0",
            " MX DE RE    INPUT USB  LIM 00",
            "          MX 00    00   DJF 80"]
    layout = {(3, 28), (4, 1), (4, 13), (4, 19), (4, 28), (5, 28), (6, 13), (6, 19), (6, 28)}

    class Mixer(UI):
        def __init__(self):
            self.pos = (4, 19)
        def state(self):
            y, x = self.pos
            hl = {(y, x + k) for k in range(len(base[y][x:].split()[0]))}
            return parse_state(base, hl)
        def press(self, combo, n=1):
            y, x = self.pos
            if combo in ("UP", "DOWN"):
                same_x = sorted((c for c in layout if c[1] == x and
                                 (c[0] < y if combo == "UP" else c[0] > y)),
                                key=lambda c: abs(c[0] - y))
                if same_x:
                    self.pos = same_x[0]
            else:
                row = [c for c in layout if c[0] == y and (c[1] > x if combo == "RIGHT" else c[1] < x)]
                if row:
                    self.pos = min(row, key=lambda c: abs(c[1] - x))
    m = Mixer()
    st = m.state()
    ri = next(i for i, r in enumerate(st.rows) if r.tokens and r.tokens[0].text == "MX")
    m._goto_xy(st, ri, len(st.rows[ri].tokens) - 1)
    assert m.pos == (5, 28)
    m.pos = (4, 19)
    m.goto_word("MIX>")                                  # the value after the MIX label
    assert m.pos == (4, 28)


def test_hex_digits_edited_separately_like_table_hop():
    class Hop(UI):
        def __init__(self, v):
            self.v = v
            self.large = dict(UI.LARGE_DEFAULT)
            self.calibrated = {"hex"}
        def state(self):
            return None
        def _read(self, st):
            return f"{self.v:02X}"
        def press(self, combo, n=1):
            for _ in range(n):
                hi, lo = self.v >> 4, self.v & 15
                if combo == "EDIT+RIGHT":
                    lo = min(15, lo + 1)          # no carry into the high digit
                elif combo == "EDIT+LEFT":
                    lo = max(0, lo - 1)
                elif combo == "EDIT+UP":
                    hi = (hi + 1) % 16            # high digit wraps
                elif combo == "EDIT+DOWN":
                    hi = (hi - 1) % 16
                self.v = hi << 4 | lo
    h = Hop(0xF6)
    assert h._set_numeric("hex", "00", "F6") == "00"
    h = Hop(0x37)
    assert h._set_numeric("hex", "2F", "37") == "2F"
    h = Hop(0x00)
    assert h._set_numeric("hex", "C5", "00") == "C5"


def test_cycle_text_values():
    class Field(UI):
        def __init__(self, values, start):
            self.values, self.i = values, values.index(start)
        def state(self):
            return None
        def _read(self, st):
            return self.values[self.i]
        def press(self, combo, n=1):
            for _ in range(n):
                d = 1 if combo == "EDIT+RIGHT" else -1
                self.i = max(0, min(len(self.values) - 1, self.i + d))   # no wrap
    types = ["NONE", "WAVSYNTH", "MACROSYN", "SAMPLER", "FMSYNTH", "HYPERSYN", "MIDI", "EXTERNAL"]
    f = Field(types, "SAMPLER")
    assert f._cycle_text("fmsynth", "SAMPLER") == "FMSYNTH"
    assert f._cycle_text("WAVSYNTH", "FMSYNTH") == "WAVSYNTH"       # needs LEFT
    assert f._cycle_text("MIDI OUT", "WAVSYNTH") == "MIDI"          # 2-word value, 1st token
    with pytest.raises(M8UIError, match="isn't one of"):
        f._cycle_text("PIANO", "MIDI")
    g = Field(["00OFF", "01LOWPASS", "02HIGHPASS"], "00OFF")
    assert g._cycle_text("HIGHPASS", "00OFF") == "02HIGHPASS"
    d = Field(["00OFF", "01VOLUME", "02PITCH", "07CUTOFF", "08RES"], "00OFF")
    assert d._cycle_text("CUTOFF", "00OFF") == "07CUTOFF"


def test_state_rereads_when_a_frame_has_no_cursor(rig):
    # during playback the M8 can send a frame without the highlight
    fake, m8, ui = rig
    real = m8.grid
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        rows, hl = real()
        return (rows, set()) if calls["n"] == 1 else (rows, hl)
    m8.grid = flaky
    st = ui.state()
    assert st.cursor is not None and calls["n"] >= 2


def test_play_marker_detection():
    import re
    from m8_mcp.server import PLAY_MARK as pat
    assert re.match(pat, " 04 01 02>03 04 --")    # only track 3 plays (LIVE mode)
    assert re.match(pat, " 00>01>02 -- --")       # song, playing
    assert re.match(pat, " 1>05 00")              # chain, playing
    assert not re.match(pat, " 00 01 02 -- --")   # song, stopped
    assert not re.match(pat, "<0 C-3 7F 00")      # phrase marker '<' isn't the play head


def test_undo_restores_commands_before_values():
    class Rec(UI):
        def __init__(self):
            self.journal, self.journal_path, self.done = [], None, []
        def state(self):
            class S: view, header_id = "TABLE", "07"
            return S()
        def set_value(self, value, row=None, col=None, journal=True, search_fx=False):
            self.done.append((row, col, value))
    u = Rec()
    # a cut journals command then value, row by row; undo used to restore value first
    u.journal = [{"view": "TABLE", "id": "07", "row": r, "col": c, "old": o, "new": n, "g": 1}
                 for r, c, o, n in [("2", 2, "HOP", "---"), ("2", 3, "20", "00"),
                                    ("5", 4, "VOL", "---"), ("5", 5, "20", "00")]]
    u.undo(1)
    assert u.done == [("2", 2, "HOP"), ("2", 3, "20"), ("5", 4, "VOL"), ("5", 5, "20")]
    assert u.journal == []


def test_undo_skips_value_of_removed_command():
    from m8_mcp.ui import parse_state
    rows = [" TABLE 07", "", "   N  V  FX1   FX2   FX3"] + \
        [f" {i:X} 00 -- ---00 ---00 ---00" for i in range(16)]

    class Rec(UI):
        def __init__(self):
            self.journal, self.journal_path = [], None
        def state(self):
            return parse_state(rows, {(7, 9), (7, 10), (7, 11)})
        def set_value(self, value, row=None, col=None, journal=True, search_fx=False):
            if col == 3:
                raise M8UIError("value won't change")
    u = Rec()
    u.journal = [{"view": "TABLE", "id": "07", "row": "4", "col": 3, "old": "20", "new": "03", "g": 5}]
    u.undo(1)
    assert u.journal == []


def test_project_change_blocks_undo(tmp_path):
    from m8_mcp.ui import parse_state
    proj = [" PROJECT", "", " TEMPO        132.00 <>", " NAME         {}",
            " PROJECT      LOAD SAVE NEW"]

    class P(UI):
        def __init__(self):
            self.journal, self.journal_path = [], tmp_path / "j.json"
            self.project, self._msg_seen = {"name": None, "epoch": 0}, False
        def see(self, rows):
            st = parse_state(rows, set())
            self._watch_project(st, rows)
    u = P()
    u.see([r.format("------------") for r in proj])         # unnamed new song
    assert u.project == {"name": "", "epoch": 0}
    u.see([r.format("ACIDTEST") for r in proj])             # the user names it: same song
    assert u.project == {"name": "ACIDTEST", "epoch": 0}
    u.see([r.format("OTHERSONG") for r in proj])            # another song was loaded
    assert u.project["epoch"] == 1
    u.see([" SONG", "", " NEW SONG CREATED"])               # NEW
    u.see([" SONG", "", " NEW SONG CREATED"])               # same message still on screen
    assert u.project["epoch"] == 2
    u.journal = [{"view": "SONG", "id": None, "row": "00", "col": 0, "old": "--",
                  "new": "01", "g": 3, "pe": 0}]
    u.journal_path = None                                     # skip the PROJECT page visit
    with pytest.raises(M8UIError, match="another song"):
        u.undo(1)
    assert len(u.journal) == 1                                # nothing was undone


def test_arrange_aligns_chains_and_silence(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)                                  # chain for track 1 with one phrase
    ui.set_value("C-4", row="0", col=0)
    ui.open_phrase(2)
    ui.set_value("E-4", row="0", col=0)
    st = ui.goto_view("SONG")
    c1, c2 = st.rows[0].tokens[0].text, st.rows[0].tokens[1].text
    ui.begin_group("m8_arrange")
    rep = ui.arrange([[c1, "-"], [c1, c2]], bars=4)
    st = ui.goto_view("SONG")
    assert st.rows[0].tokens[0].text == c1 and st.rows[1].tokens[1].text == c2
    sil = st.rows[0].tokens[1].text
    assert sil not in (c1, c2, "--")
    for cid in (c1, c2, sil):
        ui.goto("00" if cid != c2 else "01", 0 if cid == c1 else 1)
        ch = ui.goto_view("CHAIN")
        ph = [r.tokens[0].text for r in ch.rows][:5]
        assert ph[3] != "--" and ph[4] == "--", (cid, ph)
        ui.goto_view("SONG")
    assert any("silence" in line for line in rep)


def test_recipe_read_pairs():
    from m8_mcp.ui import parse_state
    from m8_mcp.recipes import read_pairs
    inst = [" INST. 01", "", " TYPE    WAVSYNTH      LOAD SAVE", " NAME    ------------",
            " TRANSP. ON   TBL.TIC 01   EQ --", "", " SHAPE   04SAW",
            " SIZE    20        AMP 00", " MULT    00        LIM 00CLIP",
            " FILTER  01LOWPASS MFX 00", " CUTOFF  38        DEL 30", " RES     D0        REV 00"]
    pairs = read_pairs(parse_state(inst, set()))
    d = {(p[0], p[2]): p[1] for p in pairs}
    assert d[("SHAPE", 1)] == "04" and d[("FILTER", 1)] == "01" and d[("LIM", 1)] == "00"
    assert d[("RES", 1)] == "D0" and d[("TRANSP.", 1)] == "ON"
    assert not any(p[0] in ("TYPE", "NAME", "EQ") for p in pairs)
    mods = [" INST. MODS 01", "", " MOD1 00AHD ENV  MOD3 03LFO", " DEST 07CUTOFF   DEST 07CUTOFF",
            " AMT  A0         AMT  50", " DEC  30         FREQ 40"]
    pairs = read_pairs(parse_state(mods, set()))
    assert ["MOD3", "03", 1, 1] in pairs and ["MOD1", "00", 1, 1] in pairs
    assert ["DEST", "07", 2, 1] in pairs and ["AMT", "50", 2, 1] in pairs
    fm = [" INST. 07", "", " RATIO   01.00 02.00 01.00 01.00", " LEV/FB  80/00 80/00 80/00 80/00"]
    pairs = read_pairs(parse_state(fm, set()))
    assert ["RATIO", "02.00", 1, 2] in pairs and not any(p[0] == "LEV/FB" for p in pairs)


def test_patterns():
    from m8_mcp import patterns as P
    assert [i for i, x in enumerate(P.euclid(4)) if x] == [0, 4, 8, 12]
    assert [i for i, x in enumerate(P.euclid(3, 8)) if x] == [0, 3, 6]          # tresillo
    assert [i for i, x in enumerate(P.euclid(4, rotate=2)) if x] == [2, 6, 10, 14]
    a1, a2 = P.acid(seed=5), P.acid(seed=5)
    assert a1 == a2 and a1[0]["note"] == "A-3" and a1[0]["step"] == 0
    assert all(P.note_num(s["note"]) - P.note_num("A-3") % 12 >= 0 for s in a1)
    pcs = {(P.note_num(s["note"]) - P.note_num("A-3")) % 12 for s in a1}
    assert pcs <= set(P.SCALES["minor"])
    assert not any(s.get("fx1") == "PSL" and not any(t["step"] == s["step"] - 1 for t in a1) for s in a1)
    h = P.hats(seed=2)
    assert {s["step"] for s in h} >= {2, 6, 10, 14} and h[-1].get("fx1") == "RET"
    ev = P.to_midi(P.drums(hits=4, note="C-4"), 1)
    assert [e["note"] for e in ev] == [60 + P.MIDI_OFFSET] * 4 and ev[0]["vel"] == 0x7F
    assert P.note_name(P.note_num("F#2")) == "F#2"


def test_mix_plan():
    from m8_mcp import show
    levels = {1: (-12.0, -3.0), 2: (-16.0, -6.0), 3: (-20.0, -10.0)}
    anchor, rows = show.plan(levels, {1: "kick", 2: "bass", 3: "hat"},
                             ["E0", "B0", "C0", "E0", "E0", "E0", "E0", "E0"])
    assert anchor == 1
    r = {x["track"]: x for x in rows}
    assert r[1]["new_vol"] == 0xE0                                # anchor unchanged
    assert abs(r[2]["delta"] - 2.0) < 1e-9 and r[2]["new_vol"] > 0xB0      # bass up 2 dB
    assert abs(r[3]["delta"] - -3.0) < 1e-9 and r[3]["new_vol"] < 0xC0     # hats down 3 dB
    assert show.volume_for(0xE0, -24.2) in range(0x79, 0x7E)        # measured: E0 -> 7B
    assert show.volume_for(0xB0, 8.9) in range(0xD2, 0xD7)          # measured: B0 -> D4
    assert show.volume_for(0xF0, 12) == 0xFF and show.volume_for(0x10, -40) == 1


def test_arrange_finishes_after_time_budget(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("C-4", row="0", col=0)
    st = ui.goto_view("SONG")
    c1 = st.rows[0].tokens[0].text
    ui.time_budget = 0.0                     # every write_grid call stops after one cell
    ui.begin_group("m8_arrange")
    ui.arrange([[c1], [c1], [c1]], bars=1)
    st = ui.goto_view("SONG")
    assert [st.rows[i].tokens[0].text for i in range(3)] == [c1] * 3


def test_arrange_keeps_chain_transpose(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("C-4", row="0", col=0)
    st = ui.goto_view("SONG")
    c1 = st.rows[0].tokens[0].text
    ui.goto("00", 0)
    ui.goto_view("CHAIN")
    ui.write_grid([{"row": "0", "col": 1, "value": "0C"}], c1)      # +12 on the only row
    ui.begin_group("m8_arrange")
    rep = ui.arrange([[c1]], bars=3)
    chain = fake.chains[int(c1, 16)]
    assert [row[1] for row in chain[:3]] == [0x0C] * 3, chain[:4]
    assert chain[3][0] is None
    assert any("TSP 0C" in line for line in rep)


def test_write_with_expect_id_refuses_song_view(rig):
    fake, m8, ui = rig
    ui.goto_view("SONG")
    with pytest.raises(M8UIError, match="nothing written"):
        ui.write_grid([{"row": "00", "col": 1, "value": "24"}], "07")
    assert fake.song[0][1] is None


def test_parse_keyboard():
    from m8_mcp.ui import parse_keyboard
    rows = ["         1 2 3 4 5 6 7 8 9 0", "         A B C D E F G H I J",
            "         K L M N O P Q R S T", "         U V W X Y Z   _ - +",
            "         ! @ # $ % ^ & = ( )", "", "         RANDOM         ABC>"]
    k = parse_keyboard(rows, {(2, 25)})                     # fw 6.6.4 screen, 'S' highlighted
    assert len(k["grid"]) == 5 and k["grid"][3][6] == " " and k["cur"] == (2, 8)
    assert k["char"] == "S"
    assert parse_keyboard([" PROJECT", " NAME  ABC"], set()) is None


def test_set_name_types_and_shortens(rig):
    fake, m8, ui = rig
    ui.goto_view("PROJECT")
    assert ui.set_name("jade chicken") == "JADE CHICKEN"
    assert "".join(c or "-" for c in fake.name) == "JADE CHICKEN"
    assert ui.set_name("ACID-1") == "ACID-1"
    assert "".join(c or "-" for c in fake.name) == "ACID-1------"
    assert fake.name[6:] == [None] * 6
    assert ui.set_name("ABID-23") == "ABID-23"          # some characters already right
    assert ui.set_name("ACID-1") == "ACID-1"
    with pytest.raises(M8UIError, match="can't type"):
        ui.set_name("café")
    with pytest.raises(M8UIError, match="longer"):
        ui.set_name("A" * 13)
    assert "".join(c or "-" for c in fake.name) == "ACID-1------"


def test_set_name_waits_for_a_slow_screen(rig, monkeypatch):
    # after EDIT is released, the keyboard can stay on screen for a few more reads
    from m8_mcp.ui import parse_keyboard
    fake, m8, ui = rig
    ui.goto_view("PROJECT")
    real, last, late = m8.grid, [None], [0]

    def slow_grid():
        g = real()
        if parse_keyboard(*g) is not None:
            last[0], late[0] = g, 4
        elif late[0]:
            late[0] -= 1
            return last[0]
        return g
    monkeypatch.setattr(m8, "grid", slow_grid)
    assert ui.set_name("A B-1") == "A B-1"
    assert ui.set_name("C") == "C"
    assert "".join(c or "-" for c in fake.name) == "C-----------"


def test_keyjazz_never_writes_into_the_phrase(rig, monkeypatch):
    import m8_mcp.server as srv
    fake, m8, ui = rig
    monkeypatch.setattr(srv, "m8", m8)
    monkeypatch.setattr(srv, "ui", ui)
    ui.open_phrase(1)
    ui.set_value("C-4", row="2", col=0)
    before = [list(r) for r in fake._phrase(fake.phrase_id)]
    assert fake.cur["PHRASE"] == [2, 0]                 # on the note column
    assert srv.m8_keyjazz([60, 64], duration_ms=5) == ["ok"]
    assert fake._phrase(fake.phrase_id) == before
    assert fake.cur["PHRASE"] == [2, 1]
    ui.goto("2", 0)                                     # the simulator does record there
    m8.keyjazz(60, 100)
    assert fake._phrase(fake.phrase_id)[2][0] == 60


def test_mix_plan_needs_an_audible_anchor():
    from m8_mcp import show
    vols = ["E0"] * 8
    with pytest.raises(M8UIError, match="silent in this section"):
        show.plan({1: (-70.0, -180.0), 2: (-22.0, -8.0)}, {1: "kick", 2: "bass"}, vols)
    with pytest.raises(M8UIError, match="known role"):
        show.plan({1: (-20.0, -5.0), 2: (-22.0, -8.0)}, {1: "tom", 2: "bass"}, vols, anchor=1)


@pytest.mark.parametrize("case", ["empty chain", "silence chain in use", "silence phrase in use"])
def test_arrange_failure_leaves_the_song_alone(rig, case):
    fake, m8, ui = rig
    ui.open_phrase(1)
    ui.set_value("C-4", row="0", col=0)
    c1 = f"{fake.song[0][0]:02X}"
    fake.song[0][1] = 0x33
    fake._chain(0x33)[0][0] = 0x12
    if case == "silence chain in use":                  # further down, off screen
        fake.song[0x40][2] = 0xFE
        fake._chain(0xFE)[0][0] = 0x11
    if case == "silence phrase in use":
        fake._phrase(0xFE)[3][0] = 48
    plan = [[c1, "44"], [c1, "44"]] if case == "empty chain" else [[c1, "-"], [c1, c1]]
    song = [list(r) for r in fake.song]
    chains = {k: [list(p) for p in v] for k, v in fake.chains.items()}
    ui.begin_group("m8_set")
    ui._record({"view": "SONG", "id": None, "row": "05", "col": 0, "old": "--", "new": "77"})
    ui.begin_group("m8_arrange")
    with pytest.raises(M8UIError, match="put back as it was"):
        ui.arrange(plan, bars=4)
    assert fake.song == song
    assert all(fake.chains[k] == v for k, v in chains.items())
    assert [e["new"] for e in ui.journal][-1] == "77"   # the earlier edit is still undoable


def test_arrange_says_when_a_lengthened_chain_is_shared(rig):
    fake, m8, ui = rig
    ui.open_phrase(1)
    c1 = f"{fake.song[0][0]:02X}"
    fake.song[9][2] = fake.song[0][0]
    m8.redraw()
    ui.begin_group("m8_arrange")
    rep = " ".join(ui.arrange([[c1]], bars=2))
    assert "every place that uses it" in rep and "row 09/track 3" in rep


def test_acid_pentatonic_favours_the_fifth():
    from collections import Counter
    from m8_mcp import patterns as P
    n = Counter((P.note_num(s["note"]) - P.note_num("A-3")) for seed in range(200)
                for s in P.acid(seed=seed, scale="minor_pent", octave=0, density=1))
    assert n[7] > n[10] and n[7] > n[3] and set(n) <= set(P.SCALES["minor_pent"])


BUSY_WIN = "could not open port 'COM5': PermissionError(13, 'Access is denied.', None, 5)"


@pytest.mark.parametrize("platform,error,busy", [
    ("win32", BUSY_WIN, True),
    ("linux", "[Errno 16] could not open port /dev/ttyACM0: Device or resource busy", True),
    # on Linux "permission denied" means the user isn't in the dialout group
    ("linux", "[Errno 13] could not open port /dev/ttyACM0: Permission denied", False),
    ("win32", "could not open port 'COM5': FileNotFoundError(2, 'not found', None, 2)", False)])
def test_busy_port_says_who_to_close(monkeypatch, platform, error, busy):
    import serial
    import serial.tools.list_ports        # picks its platform on import: before the patch
    import m8_mcp.protocol as proto
    import m8_mcp.server as srv

    def refuse(*a, **k):
        raise serial.SerialException(error)
    monkeypatch.setattr(serial, "Serial", refuse)
    monkeypatch.setattr(proto.sys, "platform", platform)
    monkeypatch.setattr(srv, "m8", M8())
    monkeypatch.setattr(srv, "ui", UI(srv.m8))
    monkeypatch.delenv("M8_FAKE", raising=False)
    monkeypatch.setattr(srv, "_transport", lambda port=None: proto.SerialTransport("COM5"))
    for call in (srv.m8_connect, srv.m8_state):         # by hand and on demand
        with pytest.raises(Exception) as e:
            call()
        assert ("Another program is using the M8 (Claude Code, the Claude desktop app or m8c). "
                "Close it there first." in str(e.value)) == busy
        if not busy:
            assert error in str(e.value)
        assert not srv.m8.connected
