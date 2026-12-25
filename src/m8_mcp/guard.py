"""Key guard: which raw key presses could load, save, wipe or recall something.

Only EDIT confirms or changes things on the M8, so only chords with EDIT are checked;
moving around, playing and going back are always allowed. It stops accidents. It can't
stop a caller that sets allow_dangerous without asking the user."""
from __future__ import annotations

import re

from .protocol import KEYS, parse_combo
from .ui import GRID_VIEWS, SUBPAGES, State, parse_help, parse_keyboard

# pages where EDIT only edits values (or opens another page); any other title is refused
EDIT_VIEWS = GRID_VIEWS | (set(SUBPAGES) - {"SYSTEM"}) | {
    "INSTRUMENT", "MODS", "MIXER", "EFFECTS", "GROOVE", "SCALE", "PROJECT"}
ACTIONS = {"LOAD", "SAVE", "NEW", "RENDER", "BUNDLE", "CLEAR", "USB-DRIVE", "DEFAULTS"}
# file browsers and prompts: "LOAD SAMPLE", "SELECT SAVE DIRECTORY", "OVERWRITE EXISTING SONG?"
DIALOG = re.compile(r"^(LOAD|SAVE|SELECT|OVERWRITE|DELETE|CREATE|RENDER)\b|\?")


def is_dialog(st: State) -> bool:
    return bool(DIALOG.search(st.title.upper()))


def action_item(st: State) -> str | None:
    """The action under the cursor (EDIT would run it), e.g. "SAVE", else None."""
    if st.is_grid or st.cursor is None:
        return None
    ri, ci = st.cursor
    words = [t.text.upper() for t in st.rows[ri].tokens]
    if words[0] == "NAME" and ci > 0:
        return None                         # a song or instrument that is called SAVE
    if words[0] == "CLEAR" or (words[ci] in ACTIONS):
        # "CLEAR UNUSED  PHRASES INST/TBL": the items don't say what they do
        return " ".join(words[:2] + [words[ci]]) if words[0] == "CLEAR" and ci > 1 else words[ci]
    return None


def check(state: State, combo: str, held: str = "") -> str | None:
    """None if the press is fine, else the reason it is refused. `held`: keys that are
    already down (m8_hold)."""
    down = parse_combo(held) if held else 0
    chord = down | (parse_combo(combo) if combo else 0)
    if not chord & KEYS["EDIT"]:
        return None
    if down & KEYS["EDIT"] and (parse_help(state.lines, set())
                                or parse_keyboard(state.lines, set())):
        return None         # EDIT is down: picking an FX command or a character of a name
    if is_dialog(state):
        return f"'{state.title}' is a file browser, a prompt or the render page"
    if state.view == "SYSTEM":
        return "this is the SYSTEM page"
    if state.view not in EDIT_VIEWS:
        return f"unknown page '{state.title or '(empty screen)'}'"
    if state.cursor is None:
        return f"can't read where the cursor is on the {state.view} page"
    item = action_item(state)
    if item:
        return f"the cursor is on {item} ({state.view} page)"
    if state.view == "MIXER" and chord & KEYS["SHIFT"]:
        return "SHIFT+EDIT in the MIXER recalls the snapshot and replaces the song"
    return None
