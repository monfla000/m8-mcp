"""Regression tests against screens captured from real M8s (fw 6.0.0 and 6.6.2)."""
from pathlib import Path

import pytest

from m8_mcp.replay import states
from m8_mcp.ui import parse_state

FIX = Path(__file__).parent / "fixtures"


def settled(name):
    """Last settled parse per (view, id) in a capture, plus its sidebar."""
    out = {}
    for _, scr in states(FIX / name):
        rows, hl = scr.grid()
        if rows:
            st = parse_state(rows, hl)
            out[(st.view, st.header_id)] = (st, scr.sidebar())
    return out


FW600 = settled("real-fw600.cap.gz")
FW662 = settled("real-fw662.cap.gz")


@pytest.mark.parametrize("S", [FW600, FW662], ids=["fw600", "fw662"])
def test_every_view_has_cursor_and_full_grids(S):
    for (view, _), (st, _) in S.items():
        assert st.cursor is not None, view
        if st.is_grid and view != "POOL":
            assert len(st.rows) == 16, view
            assert len({len(r.tokens) for r in st.rows}) == 1, view


@pytest.mark.parametrize("S", [FW600, FW662], ids=["fw600", "fw662"])
def test_song_and_sidebar(S):
    st, side = S[("SONG", None)]
    assert [r.label for r in st.rows] == [f"{i:02X}" for i in range(16)]
    assert [t.text for t in st.rows[0].tokens][:5] == ["0D", "0B", "1E", "20", "04"]
    assert side["tempo"] == 124.0 and len(side["notes"]) == 8


def test_fw600_phrase_fused_fx_and_chain_marker():
    st, _ = FW600[("PHRASE", "0C")]
    assert [t.text for t in st.rows[0].tokens] == ["E-1", "64", "0A", "---", "00", "---", "00", "---", "00"]
    st, _ = FW600[("CHAIN", "04")]
    assert [t.text for t in st.rows[1].tokens] == ["0C", "00"]


def test_fw662_phrase_chain_table():
    st, _ = FW662[("PHRASE", "16")]
    assert [t.text for t in st.rows[0].tokens] == ["C-4", "7F", "03", "---", "00", "---", "00", "---", "00"]
    assert [t.text for t in st.rows[0xC].tokens][:3] == ["C-4", "7F", "03"]
    st, _ = FW662[("CHAIN", "0D")]
    assert [t.text for t in st.rows[0].tokens] == ["16", "00"]
    st, _ = FW662[("TABLE", "03")]
    assert len(st.rows[0].tokens) == 8


def test_fw662_label_pages():
    def lines(key):
        return [" ".join(t.text for t in r.tokens) for r in FW662[key][0].rows]
    inst = lines(("INSTRUMENT", "03"))
    assert inst[0].startswith("TYPE SAMPLER") and "CUTOFF FF" in inst
    mix = lines(("MIXER", None))
    assert "SPEAKER VOL DF" in mix and "E0 E0 E0 E0 E0 E0 E0 E0" in mix
    assert FW662[("MODS", "03")][0].cursor is not None
    pool = FW662[("POOL", None)][0]
    assert pool.is_grid and pool.rows[3].tokens[0].text.startswith("BT3AAD0")
