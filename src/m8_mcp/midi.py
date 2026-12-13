"""USB-MIDI to the M8: pattern playback with three sync modes.

free   - play on our own clock.
lead   - send MIDI clock + start/stop; set the M8's MIDI SYNC IN to follow, and the
         M8 song plays in lockstep with the sketch.
follow - wait for the M8 to start (needs M8 MIDI SYNC OUT = clock) and play on its
         clock ticks, so the sketch locks onto the running M8 song.
"""
from __future__ import annotations

import re
import threading
import time

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
PPQN = 24
_out = None
_in = None
_lock = threading.Lock()


def note_num(n) -> int:
    if isinstance(n, (int, float)):
        return int(n)
    m = re.fullmatch(r"([A-Ga-g])([#b]?)-?(-?\d)", str(n).strip())
    if not m:
        raise ValueError(f"bad note '{n}' (e.g. C3, F#2, Bb4 or a MIDI number)")
    base = NOTE_NAMES.index(m.group(1).upper()) + {"#": 1, "b": -1, "": 0}[m.group(2)]
    return (int(m.group(3)) + 1) * 12 + base     # C4 = 60


def out():
    global _out
    if _out is None:
        import mido
        names = [n for n in mido.get_output_names() if "m8" in n.lower()]
        if not names:
            raise RuntimeError(
                "No M8 MIDI output port. Ports seen: " + (", ".join(mido.get_output_names()) or "none")
                + ". The M8's USB MIDI isn't visible to Windows MIDI here: check Device Manager "
                "for an M8 MIDI device, close other apps that may hold it (DAWs, m8c, web "
                "MIDI pages), and replug the M8. Until then use the tracker tools instead.")
        _out = mido.open_output(names[0])
    return _out


def inp():
    global _in
    if _in is None:
        import mido
        names = [n for n in mido.get_input_names() if "m8" in n.lower()]
        if not names:
            raise RuntimeError("No M8 MIDI input. Ports: " + ", ".join(mido.get_input_names()))
        _in = mido.open_input(names[0])
    return _in


def panic():
    import mido
    o = out()
    for ch in range(16):
        o.send(mido.Message("control_change", channel=ch, control=123, value=0))


def cc(ch: int, control: int, value: int):
    import mido
    out().send(mido.Message("control_change", channel=ch - 1, control=control,
                            value=max(0, min(127, value))))


def schedule(events, loops, steps_per_beat=4):
    """-> (list of (tick, kind, msg_args), total_ticks). Ticks are MIDI clock ticks (24 ppqn)."""
    tps = PPQN // steps_per_beat
    bar = steps_per_beat * 4
    end = max(int(e.get("step", 0)) + int(e.get("len", 1)) for e in events)
    length = -(-end // bar) * bar
    ev = []
    for lp in range(max(1, loops)):
        for e in events:
            ch = int(e.get("ch", 1)) - 1
            n = note_num(e["note"])
            v = int(e.get("vel", 100))
            on = (lp * length + int(e.get("step", 0))) * tps
            off = on + max(1, int(e.get("len", 1))) * tps - 1
            ev.append((on, 1, ("note_on", ch, n, v)))
            ev.append((off, 0, ("note_off", ch, n, 0)))
    ev.sort(key=lambda x: (x[0], x[1]))
    return ev, loops * length * tps, length


def play(events, bpm=120.0, loops=2, steps_per_beat=4, sync="free", timeout=10.0):
    import mido
    o = out()
    ev, total_ticks, length = schedule(events, loops, steps_per_beat)
    tick_s = 60 / bpm / PPQN

    def send(args):
        kind, ch, n, v = args
        o.send(mido.Message(kind, channel=ch, note=n, velocity=v))

    with _lock:
        i = 0
        if sync == "follow":
            src = inp()
            for _ in src.iter_pending():
                pass
            t_end = time.time() + timeout
            started = False
            tick = 0
            while time.time() < t_end and not started:
                for m in src.iter_pending():
                    if m.type in ("start", "continue"):
                        started = True
                time.sleep(0.001)
            if not started:
                raise RuntimeError("M8 didn't start within timeout - press PLAY on the M8 (and set "
                                   "MIDI SYNC OUT to clock in the M8 MIDI settings)")
            last = time.time()
            while i < len(ev) and tick <= total_ticks:
                for m in src.iter_pending():
                    if m.type == "clock":
                        while i < len(ev) and ev[i][0] <= tick:
                            send(ev[i][2])
                            i += 1
                        tick += 1
                        last = time.time()
                    elif m.type == "stop":
                        tick = total_ticks + 1
                if time.time() - last > 2:
                    break
                time.sleep(0.0005)
        else:
            t0 = time.perf_counter()
            if sync == "lead":
                o.send(mido.Message("start"))
            for tick in range(total_ticks + 1):
                target = t0 + tick * tick_s
                d = target - time.perf_counter()
                if d > 0:
                    time.sleep(d)
                if sync == "lead":
                    o.send(mido.Message("clock"))
                while i < len(ev) and ev[i][0] <= tick:
                    send(ev[i][2])
                    i += 1
            if sync == "lead":
                o.send(mido.Message("stop"))
        while i < len(ev):          # flush note-offs
            if ev[i][2][0] == "note_off":
                send(ev[i][2])
            i += 1
    return f"Played {len(events)} events x {loops} loops, {length} steps @ {bpm} BPM, sync={sync}"


def duration(events, bpm, loops, steps_per_beat=4):
    _, total_ticks, _ = schedule(events, loops, steps_per_beat)
    return total_ticks * 60 / bpm / PPQN
