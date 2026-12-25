"""Pattern generators: return phrase steps for m8_write_phrase (and MIDI events to audition).

Everything is deterministic for a given seed, so a pattern you liked can be made again.
"""
from __future__ import annotations

import random

NOTES = ["C-", "C#", "D-", "D#", "E-", "F-", "F#", "G-", "G#", "A-", "A#", "B-"]
SCALES = {
    "minor": [0, 2, 3, 5, 7, 8, 10], "major": [0, 2, 4, 5, 7, 9, 11],
    "phrygian": [0, 1, 3, 5, 7, 8, 10], "dorian": [0, 2, 3, 5, 7, 9, 10],
    "minor_pent": [0, 3, 5, 7, 10], "harmonic": [0, 2, 3, 5, 7, 8, 11],
}


def note_num(name: str) -> int:
    """'A-3' / 'F#2' / 'A3' -> MIDI-style number (C-4 = 60)."""
    n = name.strip().upper()
    if len(n) == 2:
        n = n[0] + "-" + n[1]
    pc, octv = n[:2], int(n[2:])
    if pc not in NOTES:
        raise ValueError(f"'{name}' isn't a note like A-3 or F#2")
    return (octv + 1) * 12 + NOTES.index(pc)


def note_name(num: int) -> str:
    return f"{NOTES[num % 12]}{num // 12 - 1}"


def euclid(hits: int, steps: int = 16, rotate: int = 0) -> list[bool]:
    """Hits spread as evenly as possible over steps (Bjorklund), rotated right."""
    if not 0 <= hits <= steps:
        raise ValueError("hits must be between 0 and steps")
    pat = [(i * hits) % steps < hits for i in range(steps)]   # Bresenham form, starts on a hit
    rotate %= steps
    return pat[-rotate:] + pat[:-rotate] if rotate else pat


def _hx(v: int) -> str:
    return f"{max(0, min(0x7F, v)):02X}"


def drums(hits: int = 4, steps: int = 16, rotate: int = 0, note: str = "C-4",
          vel: int = 0x60, accent: int = 0x7F, accent_first: bool = True,
          instr: str | None = None, ratchet: list[int] | None = None,
          ratchet_fx: str = "RET", ratchet_val: str = "33") -> list[dict]:
    """A Euclidean drum line. accent_first: the first hit of each group is louder.
    ratchet: step numbers that get a retrigger (RET 33 = 3 extra hits, fading)."""
    out, ratchet = [], set(ratchet or [])
    pat = euclid(hits, steps, rotate)
    for i, on in enumerate(pat):
        if not on or i > 15:
            continue
        s = {"step": i, "note": note, "vel": _hx(accent if (accent_first and i % 4 == 0) else vel)}
        if instr:
            s["instr"] = instr
        if i in ratchet:
            s["fx1"], s["fx1v"] = ratchet_fx, ratchet_val
        out.append(s)
    return out


def hats(seed: int = 1, note: str = "C-6", instr: str | None = None, density: float = 1.0,
         base: int = 0x30, swing_accent: bool = True, roll: bool = True) -> list[dict]:
    """16th hats with a human velocity groove: offbeats loud, downbeats soft, random
    ghost drops (density < 1) and a retrigger roll at the end of the bar (roll)."""
    rnd = random.Random(seed)
    out = []
    for i in range(16):
        if i % 4 != 2 and rnd.random() > density:
            continue
        if i % 4 == 2:
            v = base + 0x30                       # the offbeat 8th: the groove
        elif i % 2 == 1 and swing_accent:
            v = base + 0x10 + rnd.randint(-6, 6)  # off 16ths: medium
        else:
            v = base - 0x08 + rnd.randint(-6, 6)  # on the beat: soft (the kick is there)
        s = {"step": i, "note": note, "vel": _hx(v)}
        if instr:
            s["instr"] = instr
        if roll and i == 15:
            s["fx1"], s["fx1v"] = "RET", "33"
        out.append(s)
    return out


def acid(seed: int = 1, root: str = "A-3", scale: str = "minor", density: float = 0.75,
         slide: float = 0.25, accent: float = 0.3, octave: float = 0.25,
         instr: str | None = None, slide_fx: str = "PSL", slide_val: str = "03") -> list[dict]:
    """A 303-style line: mostly root and fifth/seventh with octave jumps, accents (high
    velocity) and slides (a PSL on the note that should glide in from the previous one)."""
    if scale not in SCALES:
        raise ValueError(f"scale must be one of {', '.join(SCALES)}")
    rnd = random.Random(seed)
    r = note_num(root)
    deg = SCALES[scale]
    # weighted pitch choices: root heavy, then fifth, seventh/third, the rest
    # (by interval, not position: in a pentatonic scale the 5th entry is the seventh)
    third = next(d for d in deg if d in (3, 4))
    pool = [0] * 6 + [7] * 3 + [deg[-1]] * 2 + [third] * 2 + deg[1:]
    out, prev = [], None
    for i in range(16):
        on = i == 0 or rnd.random() < density
        if not on:
            continue
        p = r + (0 if i == 0 else rnd.choice(pool))      # bar starts on the root
        if i and rnd.random() < octave:
            p += 12
        s = {"step": i, "note": note_name(p),
             "vel": _hx(0x7F if (i == 0 or rnd.random() < accent) else rnd.choice([0x40, 0x48, 0x50]))}
        if instr:
            s["instr"] = instr
        if prev is not None and prev == i - 1 and rnd.random() < slide:
            s["fx1"], s["fx1v"] = slide_fx, slide_val
        out.append(s)
        prev = i
    return out


GENERATORS = {"drums": drums, "euclid": drums, "hats": hats, "acid": acid}


def generate(kind: str, options: dict | None = None) -> list[dict]:
    k = kind.lower()
    if k not in GENERATORS:
        raise ValueError(f"kind must be one of {', '.join(GENERATORS)}")
    return GENERATORS[k](**(options or {}))


# MIDI note n plays the M8's tracker note two octaves up (measured fw 6.6.4: MIDI A3 sounded
# where tracker A-5 does), so auditions send 24 lower to sound like the written phrase
MIDI_OFFSET = -24


def to_midi(steps: list[dict], ch: int) -> list[dict]:
    """Phrase steps -> m8_midi_play events (length up to the next note, max 2 steps).
    Tracker FX (slides, rolls) don't travel over MIDI: the audition is notes and velocity."""
    on = sorted(s["step"] for s in steps if s.get("note") not in (None, "OFF"))
    ev = []
    for s in steps:
        if s.get("note") in (None, "OFF"):
            continue
        nxt = [t for t in on if t > s["step"]]
        ln = min(2, (nxt[0] - s["step"]) if nxt else 2, 16 - s["step"])   # stay in the bar
        ev.append({"ch": ch, "step": s["step"], "note": max(0, note_num(s["note"]) + MIDI_OFFSET),
                   "vel": int(s.get("vel", "64"), 16) or 1, "len": ln})
    return ev


def show(steps: list[dict]) -> str:
    """Readable 16-step grid."""
    by = {s["step"]: s for s in steps}
    lines = []
    for i in range(16):
        s = by.get(i)
        if not s:
            lines.append(f"{i:X} ---")
        else:
            fx = f" {s['fx1']}{s['fx1v']}" if s.get("fx1") else ""
            lines.append(f"{i:X} {s['note']} {s.get('vel', '--')}{fx}")
    return "\n".join(lines)
