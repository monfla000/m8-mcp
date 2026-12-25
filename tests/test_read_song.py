"""m8_read_song: the whole song in one call, read-only."""
import os
os.environ["M8_KEY_GAP"] = "0.004"
import copy
import json

import pytest

import m8_mcp.server as srv
from m8_mcp.fake import FX, NOTE_OFF
from m8_mcp.protocol import KEYS
from test_guard import dev, Tap  # noqa: F401  (fixture)


def build(fake):
    """Chain 05 plays on two tracks, phrase 0A in two chains, chain 07 only in row 12."""
    def ph(i, steps):
        p = fake._phrase(i)
        for s, vals in steps.items():
            for c, v in vals.items():
                p[s][c] = v
    ph(0x0A, {0: {0: 48, 1: 0x7F, 2: 1}, 4: {3: FX.index("RET"), 4: 0x28}})
    ph(0x0B, {15: {0: NOTE_OFF}})
    ph(0x0C, {})
    ph(0x0D, {2: {0: 60, 7: FX.index("HOP"), 8: 0xFF}})
    for cid, rows in {5: [(0x0A, 0), (0x0A, 0x18), (0x0B, 0)], 6: [(0x0C, 0), (0x0A, 0)],
                      7: [(0x0D, 0)]}.items():
        for r, (p, t) in enumerate(rows):
            fake._chain(cid)[r] = [p, t]
    s = fake.song
    s[0][0] = s[1][0] = s[1][2] = 5
    s[0][1] = 6
    s[0x12][0] = 7
    fake.pool = {0: "WAVSYNTH", 1: "KICK", 0x14: "BIG PAD"}
    srv.m8.redraw()


FULL = {
    "rows": "00-0F", "depth": "phrases", "complete": True,
    "song": {"00": "05 06 -- -- -- -- -- --", "01": "05 -- 05 -- -- -- -- --"},
    "chains": {"05": {"0": "0A", "1": "0A TSP 18", "2": "0B"}, "06": {"0": "0C", "1": "0A"}},
    "phrases": {"0A": [{"step": 0, "note": "C-4", "vel": "7F", "instr": "01"},
                       {"step": 4, "fx1": "RET", "fx1v": "28"}],
                "0B": [{"step": 15, "note": "OFF"}], "0C": []},
    "used_by": {"chains": {"05": ["track 1: 00-01", "track 3: 01"], "06": ["track 2: 00"]},
                "phrases": {"0A": ["05", "06"], "0B": ["05"], "0C": ["06"]}},
}


def read(**k):
    out = srv.m8_read_song(**k)
    assert not out.startswith("ERROR"), out
    return json.loads(out)


def data(fake):
    return copy.deepcopy((fake.song, fake.chains, fake.phrases, fake.inst, fake.name))


def strip(d):
    return {k: v for k, v in d.items() if k not in ("note", "resume", "missing", "seconds")}


def test_reads_exactly_and_changes_nothing(dev):
    fake, m8, ui = dev
    build(fake)
    before = data(fake)
    fake.sent.clear()
    assert strip(read()) == FULL
    assert data(fake) == before
    assert fake.masks() and not any(m & KEYS["EDIT"] for m in fake.masks())


def test_depths_and_rows(dev):
    fake, m8, ui = dev
    build(fake)
    song = strip(read(depth="song", rows="00-12"))
    assert song["song"] == {**FULL["song"], "12": "07 -- -- -- -- -- -- --"}
    assert "chains" not in song and "phrases" not in song
    ch = strip(read(depth="chains"))
    assert ch["chains"] == FULL["chains"] and "phrases" not in ch
    one = strip(read(rows="12"))
    assert one["rows"] == "12-12" and list(one["chains"]) == ["07"]
    assert one["phrases"]["0D"] == [{"step": 2, "note": "C-5", "fx3": "HOP", "fx3v": "FF"}]
    fake.sent.clear()
    full = strip(read(depth="all"))
    assert full["instruments"] == {"00": "WAVSYNTH", "01": "KICK", "14": "BIG PAD"}
    assert not any(m & KEYS["EDIT"] for m in fake.masks())
    for bad in ({"depth": "deep"}, {"rows": "0G"}, {"rows": "05-01"}, {"resume": "nope"}):
        assert srv.m8_read_song(**bad).startswith("ERROR")


@pytest.mark.parametrize("depth", ["phrases", "all"])
def test_resume_gives_the_same_as_one_read(dev, depth):
    fake, m8, ui = dev
    build(fake)
    whole = strip(read(depth=depth, rows="00-12"))
    ui.time_budget = 0                  # one item per call
    part = read(depth=depth, rows="00-12")
    assert part["complete"] is False and part["missing"] and "used_by" not in part
    merged, calls = {}, 1
    while True:
        for k, v in strip(part).items():
            merged[k] = {**merged.get(k, {}), **v} if isinstance(v, dict) else v
        if part["complete"]:
            break
        part = read(resume=part["resume"])
        calls += 1
        assert calls < 60
    assert calls > 4 and merged == whole


def test_resume_refused_after_an_edit(dev):
    fake, m8, ui = dev
    build(fake)
    ui.time_budget = 0
    part = read()
    ui.time_budget = 90
    srv.m8_write_phrase([{"step": 1, "note": "C-3"}], track=2)
    out = srv.m8_read_song(resume=part["resume"])
    assert out.startswith("ERROR") and "start again" in out
    part = read(rows="00-0F")
    assert part["complete"] and part["phrases"]["0C"][0]["note"] == "C-3"


def test_a_new_read_is_always_fresh(dev):
    fake, m8, ui = dev
    build(fake)
    read()
    fake.phrases[0x0B][3][0] = 50           # changed behind our back (MIDI recording...)
    assert {"step": 3, "note": "D-4"} in read()["phrases"]["0B"]


@pytest.mark.parametrize("view", ["PHRASE", "CHAIN", "SONG", "MIXER"])
def test_puts_the_cursor_back(dev, view):
    fake, m8, ui = dev
    build(fake)
    ui.goto("00", 1)
    if view in ("CHAIN", "PHRASE"):
        ui.goto_view("CHAIN")
        ui.goto("1", 0)
    if view == "PHRASE":
        ui.goto_view("PHRASE")
        ui.goto("7", 2)
    ui.goto_view(view)
    st = ui.state()
    read()
    now = ui.state()
    assert (now.view, now.header_id, now.cursor) == (st.view, st.header_id, st.cursor)


def test_sees_through_a_slow_screen(dev):
    fake, m8, ui = dev
    build(fake)
    fake.lag = 0.12
    assert strip(read()) == FULL


def test_edit_is_blocked_while_reading(dev):
    fake, m8, ui = dev
    m8.no_edit = True
    fake.sent.clear()
    with pytest.raises(RuntimeError, match="read-only"):
        m8.press("EDIT")
    assert not any(m & KEYS["EDIT"] for m in fake.masks())
    m8.no_edit = False


def test_writes_say_where_else_it_is_used(dev):
    fake, m8, ui = dev
    build(fake)
    assert "also" not in srv.m8_write_phrase([{"step": 1, "note": "C-3"}], track=1)
    read()
    out = srv.m8_write_phrase([{"step": 2, "note": "C-3"}], track=1)
    assert "chain 05" in out and "chain 06" in out and "also" in out
    ui.goto_view("CHAIN")
    out = srv.m8_write([{"row": "2", "col": 1, "value": "0C"}], expect_id="05")
    assert "track 1: 00-01" in out and "track 3: 01" in out
    # a chain was edited: what was read about sharing may be wrong now
    assert "also" not in srv.m8_write_phrase([{"step": 3, "note": "C-3"}], track=1)


def test_raw_edits_drop_the_sharing_info(dev):
    fake, m8, ui = dev
    build(fake)
    read()
    ui.goto_view("SONG")
    srv.m8_press(["DOWN", "UP"])
    assert ui.song_use is not None              # only moved
    ui.goto("05", 5)
    srv.m8_press(["EDIT"])
    assert ui.song_use is None


def test_arrange_lists_shared_rows_out_of_view(dev):
    fake, m8, ui = dev
    build(fake)
    fake.song[0x30][3] = 6
    read(rows="00-30")
    out = srv.m8_arrange([["06"]], start_row="02", bars=3)
    assert "row 30/track 4" in out and "row 00/track 2" in out
