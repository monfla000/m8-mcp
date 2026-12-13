import glob, os
os.environ["M8_KEY_GAP"] = "0.004"
from m8_mcp.fake import FakeM8
from m8_mcp.protocol import M8
from m8_mcp.replay import replay
from m8_mcp.ui import UI, parse_state


def test_capture_and_replay(tmp_path):
    m8 = M8(capture_dir=str(tmp_path))
    m8.connect(FakeM8())
    ui = UI(m8)
    ui.open_phrase(1)
    ui.set_value("E-4", row="5", col=0)
    live = m8.screen.render()
    m8.close()
    cap = glob.glob(str(tmp_path / "*.cap"))[0]
    scr = replay(cap)
    assert scr.render() == live
    st = parse_state(*scr.grid())
    assert st.view == "PHRASE" and st.rows[5].tokens[0].text == "E-4"
