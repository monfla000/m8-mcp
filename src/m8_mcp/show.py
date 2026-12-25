"""Scripted live performance (mute / solo / DJ-filter moves while the song plays, recorded)
and the mix assistant (measure each track soloed, compare with a balance target, fix the
mixer volumes)."""
from __future__ import annotations

import math
import time

import numpy as np

from . import ears
from .ui import M8UIError

MAX_SECONDS = 80.0          # stay inside the client's tool timeout

# loudness of each role relative to the kick, in LU, for club music (a starting point: the
# user's ears decide). Roughly what reference techno/house mixes measure soloed.
ROLE_TARGETS = {
    "kick": 0.0, "bass": -2.0, "sub": -2.0, "acid": -2.0, "clap": -5.0, "snare": -4.0,
    "hat": -11.0, "hats": -11.0, "hat_open": -12.0, "ride": -12.0, "perc": -10.0,
    "lead": -4.0, "stab": -6.0, "pad": -9.0, "arp": -7.0, "chord": -7.0, "fx": -12.0,
    "vocal": -3.0,
}


def playing(m8) -> bool:
    """SONG view: a play-head marker ("00>01") shows on a row while the song plays."""
    import re
    rows, _ = m8.grid()
    return any(re.match(r"^\s?[0-9A-F]{1,2}>", r) for r in rows)


def _bar_seconds(bpm):
    return 4 * 60.0 / bpm


def _song_row(ui):
    st = ui.state()
    if st.view != "SONG":
        st = ui.goto_view("SONG")
    return st


def _mute_toggle(ui, m8, row, track, combo):
    ui.goto(row, track - 1)
    m8.press(combo, release_mods_first=True)


def perform(ui, m8, script: list[dict], bars: int, bpm: float, start_row: str = "00",
            label: str = "performance", lead: float = 0.06):
    """Play the song from start_row for `bars` bars and run the script on bar numbers
    (0 = first bar). Events:
      {"bar": 4, "do": "mute"/"unmute"/"solo"/"unsolo", "tracks": [3, 5]}
      {"bar": 8, "do": "clear"}                          all mutes and solos off
      {"bar": 12, "do": "filter", "to": "30", "bars": 4} DJ filter sweep (80 = open,
                                                          lower = lowpass, higher = highpass)
    The song is stopped, mutes cleared and the DJ filter reset to 80 at the end.
    Returns (log, audio, sr)."""
    bar_s = _bar_seconds(bpm)
    total = bars * bar_s
    if total > MAX_SECONDS:
        raise M8UIError(f"{bars} bars at {bpm} BPM is {total:.0f}s; the limit is "
                        f"{MAX_SECONDS:.0f}s ({int(MAX_SECONDS / bar_s)} bars)")
    events = sorted(script, key=lambda e: float(e.get("bar", 0)))
    for e in events:
        if e.get("do") not in ("mute", "unmute", "solo", "unsolo", "clear", "filter"):
            raise M8UIError(f"unknown action {e.get('do')!r}")
        if e["do"] in ("mute", "unmute", "solo", "unsolo") and not e.get("tracks"):
            raise M8UIError(f"{e['do']} at bar {e.get('bar')} needs tracks")
        if float(e.get("bar", 0)) >= bars:
            raise M8UIError(f"event at bar {e.get('bar')} is past the end ({bars} bars)")

    # expand filter sweeps into timed key presses on the DJF field (large step = 0x10)
    timeline = []          # (time, kind, payload)
    djf = 0x80
    for e in events:
        t = float(e.get("bar", 0)) * bar_s
        if e["do"] == "filter":
            to = int(str(e["to"]), 16)
            if not 0 <= to <= 0xFF:
                raise M8UIError("filter 'to' must be 00-FF (80 = open)")
            span = float(e.get("bars", 0)) * bar_s
            # absolute, verified values; about one per half bar (each takes ~0.3 s)
            n = max(1, min(round(abs(to - djf) / 0x10), int(span / (bar_s / 2)) or 1))
            for k in range(1, n + 1):
                v = round(djf + (to - djf) * k / n)
                timeline.append((t + span * (k - 1) / max(1, n - 1) if n > 1 else t,
                                 "djf", f"{v:02X}"))
            djf = to
        else:
            timeline.append((t, e["do"], [int(x) for x in e.get("tracks", [])]))
    timeline.sort(key=lambda x: x[0])
    uses_filter = any(k == "djf" for _, k, _ in timeline)

    # get ready: stopped, no mutes, cursor on the start row
    m8.press("OPTION+SHIFT+PLAY")
    ui.goto_view("SONG")
    if playing(m8):
        m8.press("PLAY")
    st = ui.goto(start_row, 0)
    log, muted, soloed, where = [], set(), set(), "SONG"
    rec = ears.Recorder(total + 1.0).start()
    try:
        time.sleep(0.05)
        m8.press("SHIFT+PLAY")
        t0 = time.time()
        log.append(f"bar 0: play from row {start_row}")
        for t, kind, payload in timeline:
            # be on the right page a little early, then press on the beat
            if kind == "djf" and where != "MIXER":
                ui.goto_view("MIXER")
                ui.goto_word("DJF>")         # the value after the DJF label
                where = "MIXER"
            elif kind != "djf" and where != "SONG":
                ui.goto_view("SONG")
                where = "SONG"
            wait = t0 + t - lead - time.time()
            if wait > 0:
                time.sleep(wait)
            late = time.time() - (t0 + t)
            bar = t / bar_s
            if kind == "djf":
                got = ui.set_param("DJF", payload)
                nxt = [x for x in timeline if x[0] > t]
                if not nxt or nxt[0][1] != "djf":          # end of a sweep: log it
                    log.append(f"bar {bar:g}: DJ filter at {got}"
                               + (f" ({late * 1000:.0f} ms late)" if late > 0.1 else ""))
                continue
            row = ui.state().cursor_label() or start_row
            if kind == "clear":
                m8.press("OPTION+SHIFT+PLAY")
                muted.clear(); soloed.clear()
            for tr in payload:
                if kind == "mute" and tr not in muted:
                    _mute_toggle(ui, m8, row, tr, "OPTION+SHIFT"); muted.add(tr)
                elif kind == "unmute" and tr in muted:
                    _mute_toggle(ui, m8, row, tr, "OPTION+SHIFT"); muted.discard(tr)
                elif kind == "solo" and tr not in soloed:
                    _mute_toggle(ui, m8, row, tr, "OPTION+PLAY"); soloed.add(tr)
                elif kind == "unsolo" and tr in soloed:
                    _mute_toggle(ui, m8, row, tr, "OPTION+PLAY"); soloed.discard(tr)
            log.append(f"bar {bar:g}: {kind} {payload or ''}"
                       + (f" ({late * 1000:.0f} ms late)" if late > 0.1 else ""))
        audio, sr = rec.finish()
    finally:
        rec.close()
        # always leave it clean: stop, clear mutes/solos, DJ filter open
        try:
            ui.goto_view("SONG")
            if playing(m8):
                m8.press("PLAY")
            m8.press("OPTION+SHIFT+PLAY")
            if uses_filter:
                ui.goto_view("MIXER")
                ui.set_param("DJF", "80")
                ui.goto_view("SONG")
        except Exception as ex:          # report, don't hide the recording
            log.append(f"cleanup problem: {ex}")
    log.append(f"bar {bars}: stop (mutes cleared{', DJ filter back to 80' if uses_filter else ''})")
    return log, audio, sr


def bar_loudness(audio, sr, bpm, bars):
    """LUFS of each bar: the energy curve of the performance."""
    bar_n = int(_bar_seconds(bpm) * sr)
    out = []
    for b in range(bars):
        seg = audio[b * bar_n:(b + 1) * bar_n]
        if len(seg) < sr * 0.4:
            break
        out.append(ears.lufs(seg, sr))
    return out


def curve_text(values):
    if not values:
        return ""
    lo = max(min(v for v in values if v > -70), -40) if any(v > -70 for v in values) else -40
    hi = max(values)
    blocks = " ▁▂▃▄▅▆▇█"
    s = "".join(blocks[0] if v < lo else blocks[1 + int((v - lo) / max(1e-6, hi - lo) * 7.99)]
                for v in values)
    return f"energy per bar ({lo:.0f}..{hi:.0f} LUFS): {s}"


# ---------------- mix assistant
def mixer_volumes(ui):
    st = ui.goto_view("MIXER")
    for i, r in enumerate(st.rows):
        toks = [t.text for t in r.tokens]
        if len(toks) == 8 and all(len(t) == 2 for t in toks):
            return i, toks
    raise M8UIError("can't find the 8 track volumes on the MIXER page")


def set_volume(ui, row_index, track, value):
    ui.goto(row_index, track - 1)
    return ui.set_value(f"{value:02X}")


def _stop(ui, m8):
    ui.goto_view("SONG")
    if playing(m8):
        m8.press("PLAY")
        time.sleep(0.1)


def _measure(audio, sr):
    peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
    return ears.lufs(audio, sr), 20 * math.log10(max(peak, 1e-9))


def measure_tracks(ui, m8, tracks, seconds, row="00"):
    """Each track soloed, played from song row `row` (restarted every time, so every
    measurement hears the same section). {track: (lufs, peak)}; track 0 = the full mix."""
    res = {}
    try:
        for t in list(tracks) + [0]:
            _stop(ui, m8)
            m8.press("OPTION+SHIFT+PLAY")                  # no mutes/solos
            ui.goto(row, max(0, t - 1))
            if t:
                m8.press("OPTION+PLAY", release_mods_first=True)
            m8.press("SHIFT+PLAY")
            time.sleep(0.3)
            res[t] = _measure(*ears.record(seconds))
    finally:
        _stop(ui, m8)
        m8.press("OPTION+SHIFT+PLAY")
    return res


SILENT_LUFS = -60.0
DB_PER_UNIT = 0.243   # measured on fw 6.6.4: B0->D4 +8.9 dB, E0->7B -24.2, E0->72 -26.5


def volume_for(cur: int, delta_db: float) -> int:
    """The M8's mixer volume is linear in dB: about 0.24 dB per unit (0x10 = ~3.9 dB)."""
    return max(1, min(0xFF, round(cur + delta_db / DB_PER_UNIT)))


def plan(levels: dict, roles: dict, vols: list, anchor: int | None = None,
         tolerance: float = 1.0):
    """levels {track: (lufs, peak)}, roles {track: role}. The anchor track (kick by
    default) keeps its level; the others move towards their role targets."""
    known = {t: r for t, r in roles.items() if r in ROLE_TARGETS and t in levels}
    if not known:
        raise M8UIError(f"no known roles; use: {', '.join(sorted(ROLE_TARGETS))}")
    if anchor is None:
        anchor = next((t for t, r in known.items() if r == "kick"), next(iter(known)))
    if anchor not in known:
        raise M8UIError(f"anchor track {anchor} needs a measured level and a known role "
                        f"({', '.join(sorted(ROLE_TARGETS))})")
    if levels[anchor][0] < SILENT_LUFS:
        raise M8UIError(f"the anchor (track {anchor}, {known[anchor]}) is silent in this section, "
                        "so there is nothing to compare with; no mixer changes. Pick a row where "
                        "it plays, or another anchor.")
    ref = levels[anchor][0] - ROLE_TARGETS[known[anchor]]
    rows = []
    for t in sorted(known):
        want = ref + ROLE_TARGETS[known[t]]
        have = levels[t][0]
        d = want - have
        cur = int(vols[t - 1], 16)
        silent = have < SILENT_LUFS
        new = cur if abs(d) < tolerance or silent else volume_for(cur, d)
        rows.append({"track": t, "role": known[t], "lufs": have, "target": want,
                     "delta": d, "vol": cur, "new_vol": new, "silent": silent})
    return anchor, rows


def plan_text(anchor, rows):
    lines = [f"(anchor: track {anchor}; targets relative to it)",
             "track role       now    target  change  mixer"]
    for r in rows:
        if r.get("silent"):
            lines.append(f"  {r['track']}   {r['role']:<9}  silent in this section (not changed)")
            continue
        mv = f"{r['vol']:02X}" + (f" -> {r['new_vol']:02X}" if r["new_vol"] != r["vol"] else " (ok)")
        lines.append(f"  {r['track']}   {r['role']:<9} {r['lufs']:6.1f} {r['target']:7.1f} "
                     f"{r['delta']:+6.1f} dB  {mv}")
    return "\n".join(lines)
