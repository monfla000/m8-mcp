---
name: m8
description: Compose, sound-design, edit and mix on the user's Dirtywave M8 tracker live through the m8 MCP tools. Use whenever the user asks to make, change, play or listen to music on the M8.
---

# Working the M8

The user hears the M8 directly. Work in this order: **sketch → commit → listen → fix**. The screen is the truth; never assume what's there.

## Tools

| Job | Tool |
|---|---|
| Where am I / what's on screen (structured) | `m8_state` (view, id, cursor, grid) |
| Whole song in one call (chains, phrases, steps, `used_by`) | `m8_read_song(rows="00-0F", depth="song"/"chains"/"phrases"/"all")`; if `complete` is false, call again with `resume` |
| Raw screen text | `m8_screen` |
| Change view | `m8_view("PHRASE")` (learns the view map); also pages opened with EDIT: `"MIX EQ"`, `"SCOPE"` (limiter/DJ filter/OTT), `"MIDI SETTINGS"`, `"MIDI MAPPING"`, `"TIME STATS"`, `"SYSTEM"`. A given instrument's page/mods/table: `m8_view("TABLE", id="07")` (always pass id: without it you get whatever instrument was last shown) |
| Open a track's phrase (creates chain/phrase if empty) | `m8_open_phrase(track, song_row="00", chain_row="0")` |
| Write a whole phrase | `m8_write_phrase(steps, track=…)` |
| Write cells in any grid (song/chain/table) | `m8_write(cells, expect_id=…)` |
| Lay out the whole song in one call | `m8_arrange(rows, start_row, bars)`: rows of chain ids per track, `"-"` = silent (empty chain, keeps the track in step), `"--"` clears, `""` leaves alone; chains are extended to `bars` phrases |
| Song or instrument name | `m8_name("ACID-1")` (project NAME), `m8_name("BASS", view="INSTRUMENT")`; up to 12 of A-Z 0-9 space _ - + ! @ # $ % ^ & = ( ) |
| Generate a phrase | `m8_pattern("acid", {"seed": 3, "root": "A-3"}, track=2, audition=True)` to hear it over MIDI, `write=True` to commit; kinds `drums` (Euclidean: hits, rotate, ratchet), `hats` (velocity groove + roll), `acid` (scale, slide, accent, octave). Same seed = same pattern |
| Perform the song live (recorded) | `m8_perform(script, bars, bpm, start_row)`: events on bar numbers: mute/unmute/solo/unsolo tracks, clear, DJ-filter sweeps (`{"bar": 8, "do": "filter", "to": "30", "bars": 4}`). Max ~80 s; edits nothing, cleans up after |
| Mix assistant | `m8_mixcheck({"1": "kick", "2": "bass", "3": "hat"}, row="05")`: solos and measures each track vs club targets relative to the kick and shows mixer changes; `apply=True` sets them and re-measures. Ask before applying to a mix the user already approved |
| Named sounds | `m8_recipe("list")`; `m8_recipe("apply", "acid303", instrument="01")` sets type, page and mods; `m8_recipe("save", "mybass", instrument="02")` keeps a sound for later songs (stored in the tool, not on the M8) |
| One cell | `m8_set(value, row, col)` |
| Instrument/mixer/effects/EQ/scope/settings parameter | `m8_set_param("CUTOFF", "40")`; repeated labels `after="REVERB"` / `nth=2`; several values on a row `index=2`; named values by name (`"LOWPASS"`, `"ON"`, `"FMSYNTH"`) or hex part; numbers as shown (`"-3.25"`, `"1000"`) |
| Copy / cut / paste / move / interpolate a block | `m8_selection(action, row, col, to_row, to_col, dest_row, dest_col)` |
| Live mode (cue chains per track) | `m8_live(True/False)` |
| FX commands this track's instrument offers | `m8_fx_list(row, col)` on an FX cell |
| Mute / solo that stays on | `m8_mute_solo("mute" or "solo", [tracks])`, `m8_mute_solo("clear")` |
| Safety copy of the whole song (in memory) | `m8_snapshot("take")`; `"recall"` only after asking the user |
| Clone a chain / phrase / instrument | `m8_clone(row, col)`; `deep=True` on a SONG cell also copies the chain's phrases (for variations that don't change the original) |
| Hold-style key actions | `m8_hold("EDIT", ["DOWN", ...])` (screen while held + after) |
| Undo your edits / see them | `m8_undo(n)` (n = tool calls, a whole phrase write is one), `m8_journal`. Undo stops at edits made to another song (after NEW/LOAD or a different project NAME) |
| Buttons for anything else | `m8_press([...])` (refuses EDIT on LOAD, SAVE, NEW, browsers, prompts...) |
| Play / stop | `m8_play(action="play")` (song from the song cursor row; `song=False` = current view), `m8_play(action="stop")`; plain `m8_play()` toggles |
| Try an idea without editing | `m8_midi_play(events, bpm, loops, sync, listen=True, label)` |
| Listen to the mix | `m8_listen(seconds, label, bpm)` (every recording is saved as WAV in `.state/recordings`) |
| Listen per track (soloed) | `m8_listen_tracks([1,2,3], seconds, bpm)` |
| A/B or vs reference | `m8_compare(a, b)`, `m8_reference(path, label)` |
| Device trouble | `m8_devices`, `m8_redraw` |

The high-level tools press the buttons, **verify every value on screen**, and journal each edit so `m8_undo` can revert it. Prefer them over `m8_press`. If one returns `ERROR`, read the screen it includes, fix the situation (wrong view, wrong phrase), and retry.

## Workflow

1. **Ask or infer the brief**: genre, BPM, mood, which tracks to use. Check what's already in the song with `m8_read_song` before writing anything (`used_by` shows shared chains and phrases: changing one changes every place it plays, so clone it for a variation); don't overwrite existing chains without asking.
2. **Sketch over MIDI**: `m8_midi_play(..., listen=True, label="sketch1")`. Iterate 2–4 times on the analysis *and* the user's reaction.
3. **Commit**: `m8_write_phrase(steps, track=N)` per track. Use `m8_write` in CHAIN view to sequence several phrases, and in SONG view to arrange chains.
4. **Listen**: `m8_play()` then `m8_listen(label="v1", bpm=…)`; for problems, `m8_listen_tracks` to find which track causes them.
5. **Fix and compare**: change, `m8_listen(label="v2")`, `m8_compare("v1","v2")`. Keep changes that measurably help *and* that the user likes.
6. Summarise in musical terms ("bass now ducks under the kick, hats swung 20%"), not key logs.

## Data model

- **Song**: 8 track columns × rows 00–FF; each cell is a **chain** id (hex). Each track plays down its own column; at an empty cell (`--`) that track jumps back to the top of its block and loops. To end a song, put `HOP FF` (stops the track) at the end of every track, at the same time. To keep a track silent but in step, give it a chain of empty phrases.
- **Chain**: 16 rows of **phrase** id + transpose (TSP, signed hex: 0C = +12, F4 = −12). The first empty phrase row ends the chain. Changing a track's chain in the song while it plays stops that track: restart playback.
- **Phrase**: 16 steps. Columns (0-based for `m8_write`): 0 note, 1 velocity, 2 instrument, 3/5/7 FX command, 4/6/8 FX value. `m8_write_phrase` fields: `note vel instr fx1 fx1v fx2 fx2v fx3 fx3v`.
- **Instrument**: type (WAVSYNTH, MACROSYN, SAMPLER, FM SYNTH, HYPERSYNTH, MIDI OUT, EXTERNAL…) + filter/amp/sends + modulators. Parameter names differ by type: read them with `m8_state` before `m8_set_param`.
- **Label pages** (INSTRUMENT, MODS, MIXER, effects, settings): use `m8_set_param("LABEL", value)`; multi-word labels work ("LOOP ST", "SPEAKER VOL"). Values with names like `01LOWPASS` are edited by their hex part. The MIXER's 8 track volumes are an unlabelled row: `m8_state`, then `m8_goto(row_index, track-1)` + `m8_set`.
- **INSTRUMENT POOL** lists all instruments (number, name, sends); `m8_view("POOL")`.
- **Instrument types** (TYPE order: NONE, WAVSYNTH, MACROSYN, SAMPLER, FMSYNTH, HYPERSYN, MIDI OUT, EXTERNAL; `m8_set_param("TYPE", "FMSYNTH")`). Common to all synths: FILTER/CUTOFF/RES, AMP, LIM, PAN, DRY, MFX/DEL/REV sends, TRANSP., TBL.TIC, EQ.
  - SAMPLER: SAMPLE LOAD (file browser: ask the user first) / REC., SLICE, PLAY (FWD…), START, LOOP ST, LENGTH, DETUNE, DEGRADE.
  - FMSYNTH: ALGO (e.g. 00A>B>C>D), operator shapes A–D, RATIO and LEV/FB per operator (4 values on a row: `index=1..4`), MOD routing rows, MOD1–4 amounts.
  - HYPERSYN: SCALE, CHORD (6 intervals), SHAPE, SHIFT, SWARM, WIDTH, SUBOSC — chords from one note.
  - MIDI OUT: PORT, CHANNEL, BANK:PG, CCA–CCJ (CC:VAL). EXTERNAL: INPUT (line-in), PORT, CHANNEL, CCA–CCD + filter/amp.
- **Table**: per-instrument step sequence that runs during a note: use for arps, ratchets, pitch drops. `m8_view("TABLE")` shows the current instrument's table; columns (0-based): 0 transpose N (hex, 0C = +12, F4 = −12), 1 volume V, 2/4/6 FX command, 3/5/7 FX value; write with `m8_write(cells, expect_id=table number)`. Speed is the instrument's TBL.TIC (01 = 1 tick per row); `TIC` in a table row overrides it (TIC00 = one row per note, FC/FD/FE map octave/velocity/note to the row, FF = 200 Hz). A table loops from the bottom to the top; `HOP XY` in a table jumps to row Y, X times (X = 0: always): the two digits are separate fields, the tools handle it.
- **Scale** page is above GROOVE (`m8_view("SCALE")`): KEY, then per note EN ON/OFF and OFFSET (±24.00 semitones), TUNE, NAME (LOAD/SAVE there are file actions: ask first). Apply with `SCA` (track) / `SCG` (song) or project SCALE.
- **Groove**: 6 ticks per step by default (24 PPQN); the page also shows PPQ and SWING %. Swing = alternate rows like 07,05 or 08,04 (keep the sum at 12 per pair). On the groove page EDIT+UP/DOWN changes the row and its neighbour together. Assign with `GRV` per track or project GROOVE.
- **FX commands** are three letters. The tools pick them from the M8's **Effect Help view**, which lists four groups: SEQUENCER FX (ARP CHA DEL GRV HOP RET REP RND TBL TPO KIL OFF PSL PBN PVB…), CURRENT INSTRUMENT (depends on the instrument: VOL PIT FIN CUT RES AMP PAN DRY SDL SRV…), INSTRUMENT MODS (EA1 AT1 DE1 … LA3 LF3 …), and MIXER/EFFECTS (VMV VT1–VT8 XDT XRS DJC OTT…). Any listed command works; `m8_fx_list` shows the list for a track. Instrument commands are relative to the instrument's own setting unless the help text says otherwise.
- **Note-off**: note `"OFF"` in `m8_write_phrase`/`m8_set`. ADSR envelopes only reach their release on a note-off (or an OFF FX command); the KIL command cuts a note after a number of ticks.
- When you enter a note, the M8 fills velocity and instrument from the last ones used. That's normal; set them explicitly when they matter.
- Long writes stop after ~90 s and report what's left: call again with the remainder.
- All values are **hex**. Notes are like `C-4`, `F#2`. An instrument column value is the instrument number; set it on the first note of a track's phrase at least.

## Buttons (when you need m8_press)

`LEFT UP DOWN RIGHT SHIFT PLAY OPTION EDIT`; in `m8_press`, `A+B` = hold A, tap B, release (the order matters: `OPTION+EDIT` ≠ `EDIT+OPTION`). For actions where a key stays held while you press others, use `m8_hold`.
- SHIFT+direction: change view. EDIT: insert/confirm. OPTION: back/cancel.
- EDIT+LEFT/RIGHT small step, EDIT+UP/DOWN large step. EDIT+OPTION: delete/reset to default. OPTION+EDIT on an empty note: note-off.
- EDIT, EDIT (double tap) on a chain/phrase/instrument cell: new unused one.
- Selection: use `m8_selection` (details below). Clone: hold SHIFT, tap OPTION, tap EDIT (`m8_clone`); double-tap EDIT for a deep clone ("CLONED CHAIN & PHRASES": a chain using one phrase 4× gets one new phrase, used 4×). Don't double-tap EDIT in selection mode: with playback stopped that renders the selection to a new instrument.
- OPTION+UP/DOWN in PHRASE: previous/next phrase of the chain; OPTION+LEFT/RIGHT: other track. In SONG, OPTION+UP/DOWN jumps 16 rows.
- PLAY: play current; SHIFT+PLAY: play song from the cursor row. Mute OPTION+SHIFT, solo OPTION+PLAY: they only stay on if OPTION is released first (`m8_mute_solo` does this). OPTION+SHIFT+PLAY clears all.
- SONG view: SHIFT+LEFT toggles live mode (title "LIVE (SHIFT+LEFT TO EXIT)"); use `m8_live`. LEFT+PLAY cues a song row (incoming MIDI notes on SONGROW CUE CH do the same).
- SONG view: OPTION three times on a cell creates/removes a bookmark ("BOOKMARK CREATED"/"REMOVED"). Track reorder (manual: UP, UP on row 00, then EDIT+LEFT/RIGHT, DOWN exits) changes the song layout: ask first; it didn't show on screen in a test.
- MIDI note recording (manual): notes on REC.NOTE CHAN (MIDI SETTINGS) are written into the phrase being edited while recording; RECORD VELOCITY / DELAY/KILL options there. Not wired into the tools: write phrases with `m8_write_phrase` instead.
- Selection (`m8_selection`): hold SHIFT + tap OPTION starts it (no cursor is shown while selecting), arrows extend it, OPTION copies, EDIT+OPTION cuts, hold SHIFT + tap EDIT pastes (or interpolates one selected column).
- MIDI SETTINGS (PROJECT → MIDI SETTINGS): track N listens on channel N by default; INST# per track is the instrument MIDI notes play (00 unless set) — check it when sketching with `m8_midi_play`.
- FX command cell: holding EDIT and pressing UP/DOWN opens the **Effect Help view**; arrows move while EDIT stays held; **releasing EDIT inserts the highlighted command**. A plain EDIT+UP/DOWN tap therefore inserts whatever was highlighted. `m8_set`/`m8_write_phrase` do this for you.
- On the INSTRUMENT or MODS page, SHIFT+LEFT goes to the phrase and makes the highlighted parameter the default FX command.
- PROJECT: EDIT on TEMPO is tap-tempo; don't tap EDIT there by accident. TRANSPOSE/GROOVE/SCALE apply when EDIT is released.

## MIDI sketching

`events`: `{"ch": track 1–8, "step": 16th index, "note": "A1"|33, "vel": 1–127, "len": steps}`. C4 = MIDI 60. Assumes the M8's MIDI settings send channel N to track N; if nothing sounds, check PROJECT → MIDI SETTINGS with the user (per track: CHAN, INST#, MODE MONO/LEGATO/POLY, PG CHANGE).
- `sync="free"`: standalone. `"lead"`: also sends clock/start, so set M8 MIDI SYNC IN to clock and the M8 song plays along. `"follow"`: waits for the user/you to start the M8 (M8 SYNC OUT = clock) and plays the sketch over the running song.

## Reading the ears

- **Loudness**: finished club mixes on the M8 commonly sit around −14 to −9 LUFS; peaks should stay below −1 dBFS. CLIPPING → lower instrument AMP or mixer track volumes. The MIXER also has the main limiter (LIM, on above 00), OTT (parallel multiband compression; 80+ fades the dry mix), a DJ filter (DJF 80 = off) and the mix EQ.
  - `m8_view("SCOPE")`: PEAK readout, ZOOM, MIX, LIM, DJF, OTT; sub-settings appear on the row of their parent and `m8_set_param` finds them: SOFT CLIP (MIX), ATK/REL (LIM; REL 00 = auto), TYPE/RES (DJF), TIME/COLOR (OTT).
  - `m8_view("MIX EQ")`: LOW/MID/HIGH bands × GAIN (dB, 0.25 steps), FREQ (Hz), Q, TYPE (LOWCUT, LOWSHELF, BELL, BANDPASS, HI.SHELF, HI.CUT, ALLPASS), MODE (STEREO/MID/SIDE/LEFT/RIGHT): `m8_set_param("GAIN", "-3", index=2)` cuts the MID band 3 dB.
- **Mixer volume is in dB steps**: about 0.24 dB per unit (0x10 = ~4 dB; E0 -> CB = -5 dB). Measured on fw 6.6.4; it is not linear gain. **LIM** (MIXER page) drives the master limiter: on an acid techno test track LIM 40 gave +4.5 LU with peaks held at -2 dBFS; LIM 70 added nothing (more squash only). Measure each step from the same song row: the song moves on while you listen.
- **Balance**: dance music sub+bass ≈ 40–60%. >70% boomy/muddy, <25% thin. Hi-mid + air > 35% usually harsh.
- **Brightness**: a centroid falling between versions = duller; rising = brighter/harsher.
- **Timing**: mean deviation > 10 ms on a straight beat = sloppy/flammy; swing % is offbeat 16ths' delay (0 straight, ~15–30 typical shuffle).
- **Per-track**: two tracks with most energy in the same band → masking. Fix with EQ/filter, octave or arrangement.
- **Notes heard** gives the pitch at each note start in standard pitch (C4 = 261.6 Hz), plus the melody as pitch classes. Compare the *pitch classes and their order* with what you wrote: the M8's octave numbers can sit octaves away from standard pitch (on the test unit a WAVSYNTH's C-3 sounded at 32.7 Hz = C1) and the recording may start mid-phrase. Drums and sweeps show `?`. `m8_keyjazz` numbers are standard MIDI (60 = C4 = 261.6 Hz). Very low sine patches are hard to hear on small speakers; that's worth telling the user. SILENCE → not playing, muted, volume 0, or USB audio not routed.
- Numbers support judgment; the user's ears decide.

## Sound-design recipes

Start from the instrument's current parameters (`m8_view("INSTRUMENT")`, `m8_state`), change a few values, preview with `m8_keyjazz`, then listen. Names below are concepts; map them to the labels on screen.

- **Kick (MACROSYN or FM)**: MACROSYN has drum shapes (kick-type models); low pitch (~C-2..F-2), short decay, filter open. FM: sine carrier, a fast-decaying pitch envelope (mod slot → pitch, big amount, short decay), little feedback. Check the balance report: energy mostly in sub/bass, onset sharp.
- **Acid / 303 bass (WAVSYNTH saw or square)**: lowpass, cutoff low-mid, resonance high; envelope → cutoff with short decay; use slides/accents via FX (look up the glide/porta command in Effect Help) and velocity variation. Notes in octave 1–2.
- **Sub bass**: sine/triangle, octave 1, filter closed above ~200 Hz, no reverb. Keep it mono.
- **Pad**: HYPERSYNTH or WAVSYNTH with slow attack/release envelope on amp, moderate reverb and chorus sends, filter around mid; chords via HYPERSYNTH chord settings or several tracks.
- **Hats / percussion**: noise-based shapes (MACROSYN noise/cymbal models or WAVSYNTH noise), highpass or bandpass high, very short decay; use velocity and the retrigger FX for rolls.
- **Snare/clap**: noise + short tonal body; reverb send for space.
- **Plucks/leads**: short amp decay, envelope → cutoff, delay send for movement.

When a recipe sounds wrong, `m8_listen_tracks` the soloed track and adjust one parameter at a time, comparing labels.

## Genre starting points

- **House/techno 120–132 BPM**: kick on steps 0,4,8,C; offbeat hat on 2,6,A,E; clap/snare on 4,C; bass between kicks.
- **Drum & bass 170–176**: kick 0 and A, snare 4 and C, ghost notes low velocity; reese/sub bass.
- **Hip-hop 85–95**: swung 16ths (groove), kick on 0 and 7/A, snare on 4/C.

## Safety

- Never save, load, overwrite or delete projects/songs/files without asking the user. RENDER, BUNDLE, CLEAR UNUSED and NEW count too, and so do LOAD/SAVE on instrument, scale and MIDI SETTINGS (DEFAULTS) pages, SAMPLE LOAD, and SYSTEM → USB-DRIVE. Name the song with `m8_name("MYSONG")` (types it through the on-screen keyboard; changes only the name in memory) before saving; ask the user which name they want.
- `m8_press` and `m8_hold` refuse EDIT where it could load, save, wipe or recall something. A refusal means: stop and ask the user. Pass `allow_dangerous=True` only after they agreed to that exact action, with only the keys for it; never to get past an unknown page.
- Before big edits, `m8_snapshot("take")` (in memory, nothing saved). Recalling replaces the song, so ask first.
- Before replacing existing content, tell the user what's there. `m8_undo` only covers edits made through the high-level tools, so be careful with raw `m8_press` edits.
- If the screen stops making sense: `m8_redraw`, then `m8_view("SONG")`.
