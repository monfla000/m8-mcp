# m8-mcp

[![CI](https://github.com/monfla000/m8-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/monfla000/m8-mcp/actions/workflows/ci.yml)

Let Claude compose, sound-design, edit, perform and mix on a [Dirtywave M8](https://dirtywave.com) tracker, live, over USB.

m8-mcp is an [MCP](https://modelcontextprotocol.io) server. It reads the M8's screen over USB serial (the same protocol as [m8c](https://github.com/laamaa/m8c)), presses its buttons, plays notes over USB MIDI and listens to its USB audio. Claude works the M8 like a person does: it looks at the screen, presses keys and checks the result.

- **Sees:** it parses the screen into structured state (view, cursor, grid, parameter pages).
- **Edits with verification:** it writes phrases, chains, tables and the song, and sets instrument, mod, mixer and effect parameters by label. Every value is checked on screen, and every edit is journaled and can be undone. Undo never crosses into another song.
- **Listens:** it measures LUFS, peaks, band balance, brightness, stereo width, tempo, groove and swing, notes and key, and draws a spectrogram. It can also solo each track to measure it, compare A and B takes, and compare with reference WAVs.
- **Plays ideas instantly** over USB MIDI, optionally clock-synced with the song.
- **Builds songs:** a one-call arrangement tool, pattern generators (Euclidean drums, hats with groove, 303-style acid lines) and named instrument recipes.
- **Performs and mixes:** scripted live takes (mute, solo and DJ-filter moves on bar numbers, recorded), and a mix assistant that solos each track, measures it and sets mixer levels.

It is careful with your files. The included skill tells Claude never to save, load or delete a project without asking you, and a key guard backs that up: the raw key tools (`m8_press`, `m8_hold`) refuse EDIT on LOAD, SAVE, NEW, RENDER, BUNDLE, CLEAR, USB-DRIVE and DEFAULTS, in file browsers and prompts, on the SYSTEM page, on pages they don't know, and for SHIFT+EDIT in the MIXER (snapshot recall). Claude can pass `allow_dangerous=True` once you have agreed to an action. The guard stops accidents; it can't stop a model that sets the flag without asking.

> Not affiliated with or endorsed by Dirtywave. "M8" is Dirtywave's product; this is an independent tool that talks to it over its documented USB interfaces.

## Requirements

- A Dirtywave M8 (hardware, tested on firmware 6.6.x) connected over USB.
- Python 3.10+.
- [Claude Code](https://claude.com/claude-code) or another MCP client.
- Close m8c or other M8 apps while using it: only one program can own the serial port. Audio and MIDI are separate devices and can be shared.

## Install

```bash
pip install git+https://github.com/monfla000/m8-mcp     # or: pip install .   from a checkout
claude mcp add m8 -s user -- m8-mcp
```

Copy `skill/m8/SKILL.md` to `~/.claude/skills/m8/SKILL.md`. The skill teaches Claude the workflow, the M8's data model and the safety rules.

Windows: `install-windows.cmd` does all of this into `%USERPROFILE%\m8-mcp\.venv` and runs the tests.

Then ask Claude something like *"make an acid track at 132 BPM"* or *"the hats are too loud, fix it"*.

## Tools (38)

| Area | Tools |
|---|---|
| Read | `m8_read_song` (chains, phrases, steps and who shares them, in one call; never presses EDIT) |
| Screen | `m8_state` `m8_screen` `m8_redraw` `m8_connect` `m8_devices` |
| Navigate | `m8_view` (incl. `id=` for instrument/mods/table, and EDIT-pages like MIX EQ, SCOPE) `m8_goto` `m8_open_phrase` |
| Edit | `m8_set` `m8_write` `m8_write_phrase` `m8_set_param` `m8_name` `m8_fx_list` `m8_selection` `m8_clone` `m8_snapshot` |
| Undo | `m8_undo` `m8_journal` |
| Compose | `m8_arrange` `m8_pattern` `m8_recipe` |
| Play | `m8_play` `m8_keyjazz` `m8_mute_solo` `m8_live` `m8_perform` |
| Listen and mix | `m8_listen` `m8_listen_tracks` `m8_compare` `m8_reference` `m8_mixcheck` |
| MIDI | `m8_midi_play` `m8_midi_cc` `m8_midi_stop` |
| Raw keys | `m8_press` `m8_hold` (guarded, see above) |

State is kept in `~/m8-mcp/.state`, or in `M8_STATE_DIR` if set: the undo journal, saved recipes, a log and every recording as WAV.

## Things learned on the hardware (fw 6.6.4)

- Mixer volume is linear in dB, about 0.24 dB per unit (E0 → CB ≈ −5 dB).
- MIDI note *n* plays the tracker note two octaves up. A WAVSYNTH's tracker C-3 sounds as C1.
- The DJ filter is a lowpass below 80 and a highpass above it. LIM drives the master limiter.
- LFO FREQ is the period in steps (40 = 4 phrases).

## Development

```bash
pip install -e .[test]
pytest --ignore=tests/test_real_device.py     # runs against an in-memory M8 simulator
M8_FAKE=1 m8-mcp                              # the whole server against the simulator
M8_CAPTURE_DIR=caps m8-mcp                    # record raw serial traffic from a real M8
python -m m8_mcp.replay caps/m8-*.cap         # print the screen from a capture
```

`M8_KEY_GAP` (seconds, default 0.03) sets button timing. A tool call that hangs writes every thread's stack to the log.

CI runs the simulator tests on Linux, Windows and macOS for every push and pull request. Pushing a tag `vX.Y.Z` that matches the version in `pyproject.toml` builds the package and publishes a GitHub release.

Captures from real devices make the best bug reports, especially from firmware versions other than 6.6.x.

## License

MIT © 2026 Flavio Monigatti
