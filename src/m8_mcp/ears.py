"""Listening: capture the M8's USB audio and turn it into numbers and pictures
Claude can reason about. Also loads reference WAVs and compares recordings."""
from __future__ import annotations

import io

import numpy as np

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
BANDS = [("sub <60", 0, 60), ("bass 60-250", 60, 250), ("low-mid 250-2k", 250, 2000),
         ("hi-mid 2k-6k", 2000, 6000), ("air >6k", 6000, 1e9)]
THIRD_OCT = [25 * 2 ** (i / 3) for i in range(31)]          # 25 Hz .. ~20 kHz
LIBRARY: dict[str, dict] = {}                                # label -> features (+audio)


# ------------------------------------------------------------- capture/io --

def find_input(hint: str = "m8"):
    import sounddevice as sd
    best = None
    for i, d in enumerate(sd.query_devices()):
        if hint in d["name"].lower() and d["max_input_channels"] >= 2:
            api = sd.query_hostapis(d["hostapi"])["name"]
            if best is None or "WASAPI" in api:
                best = i
    if best is None:
        raise RuntimeError("No M8 audio input found.\n" + devices())
    return best


def devices() -> str:
    out = []
    try:
        import sounddevice as sd
        out.append("Audio inputs:")
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                out.append(f"  [{i}] {d['name']} ({sd.query_hostapis(d['hostapi'])['name']})")
    except Exception as e:
        out.append(f"audio: {e}")
    try:
        import mido
        out.append("MIDI outputs: " + ", ".join(mido.get_output_names()))
        out.append("MIDI inputs: " + ", ".join(mido.get_input_names()))
    except Exception as e:
        out.append(f"midi: {e}")
    return "\n".join(out)


class Recorder:
    """Background recording from the M8's USB audio. start() returns once audio is
    actually flowing (opening a WASAPI stream can take ~0.5 s), so whatever is played
    after start() is fully captured."""

    def __init__(self, seconds: float, timeout_extra: float = 5.0):
        import threading
        self.seconds, self.timeout_extra = seconds, timeout_extra
        self.chunks, self.got = [], 0
        self.ready, self.done = threading.Event(), threading.Event()
        self.stream = None
        self.sr = 44100

    def _cb(self, indata, frames, t, status):
        self.ready.set()
        if self.got < self.need:
            self.chunks.append(indata.copy())
            self.got += frames
            if self.got >= self.need:
                self.done.set()

    def start(self, ready_timeout: float = 3.0):
        import sounddevice as sd
        dev = find_input()
        self.sr = int(sd.query_devices(dev)["default_samplerate"]) or 44100
        self.need = int(self.seconds * self.sr)
        self.stream = sd.InputStream(device=dev, channels=2, samplerate=self.sr,
                                     dtype="float32", callback=self._cb)
        self.stream.start()
        if not self.ready.wait(ready_timeout):
            self.close()
            raise RuntimeError("M8 audio input opened but delivered nothing - is the M8 "
                               "selected as an input and not held exclusively by another app?")
        return self

    def close(self):
        """Stop and close the stream (idempotent). An abandoned PortAudio stream crashed
        the server later with a native access violation on Windows."""
        st, self.stream = self.stream, None
        if st is not None:
            try:
                st.stop()
            except Exception:
                pass
            try:
                st.close()
            except Exception:
                pass

    def finish(self):
        import time as _t
        t0 = _t.time()
        ok = self.done.wait(self.seconds + self.timeout_extra)
        self.close()
        if not ok and self.got < self.sr * 0.5:
            raise RuntimeError(f"M8 audio delivered {self.got / self.sr:.1f}s of {self.seconds}s "
                               f"in {_t.time() - t0:.0f}s")
        audio = np.concatenate(self.chunks)[:self.need] if self.chunks else np.zeros((0, 2), np.float32)
        return audio, self.sr


def record(seconds: float, timeout_extra: float = 5.0):
    """Record from the M8's USB audio. Never blocks longer than seconds + timeout_extra."""
    rec = Recorder(seconds, timeout_extra).start()
    try:
        return rec.finish()
    finally:
        rec.close()


def load_wav(path: str, max_seconds: float = 60):
    import wave
    try:
        with wave.open(path, "rb") as w:
            sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
            raw = w.readframes(n)
        if sw == 3:      # 24-bit PCM -> int32
            b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
            x = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8)
                 | (b[:, 2].astype(np.int32) << 16))
            x = np.where(x & 0x800000, x - (1 << 24), x).astype(np.float32) / (1 << 23)
        else:
            dt = {1: np.uint8, 2: np.int16, 4: np.int32}[sw]
            x = np.frombuffer(raw, dt).astype(np.float32)
            x = (x - 128) / 128 if sw == 1 else x / np.iinfo(dt).max
        x = x.reshape(-1, ch)
    except wave.Error:   # float WAVs aren't supported by the wave module
        from scipy.io import wavfile
        sr, x = wavfile.read(path)
        x = x.astype(np.float32)
        if x.ndim == 1:
            x = x[:, None]
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    x = x[:, :2]
    if len(x) > max_seconds * sr:      # take the middle chunk
        mid, half = len(x) // 2, int(max_seconds * sr / 2)
        x = x[mid - half: mid + half]
    return x, sr


def save_wav(path, audio: np.ndarray, sr: int):
    """16-bit stereo WAV (stdlib only)."""
    import wave
    x = np.clip(audio[:, :2] if audio.ndim == 2 else np.stack([audio, audio], 1), -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes((x * 32767).astype("<i2").tobytes())


# ---------------------------------------------------------------- helpers --

def _db(x):
    return 20 * np.log10(max(float(x), 1e-9))


def _stft(mono, n=2048, hop=512):
    if len(mono) < n:
        mono = np.pad(mono, (0, n - len(mono)))
    frames = 1 + (len(mono) - n) // hop
    idx = np.arange(n)[None, :] + hop * np.arange(frames)[:, None]
    return np.abs(np.fft.rfft(mono[idx] * np.hanning(n), axis=1))


def _biquad(kind, fc, q, gain_db, sr):
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * fc / sr
    al = np.sin(w0) / (2 * q)
    c = np.cos(w0)
    if kind == "highshelf":
        b = [A * ((A + 1) + (A - 1) * c + 2 * np.sqrt(A) * al),
             -2 * A * ((A - 1) + (A + 1) * c),
             A * ((A + 1) + (A - 1) * c - 2 * np.sqrt(A) * al)]
        a = [(A + 1) - (A - 1) * c + 2 * np.sqrt(A) * al,
             2 * ((A - 1) - (A + 1) * c),
             (A + 1) - (A - 1) * c - 2 * np.sqrt(A) * al]
    else:  # highpass
        b = [(1 + c) / 2, -(1 + c), (1 + c) / 2]
        a = [1 + al, -2 * c, 1 - al]
    return np.array(b) / a[0], np.array(a) / a[0]


def _biquad_response(b, a, freqs, sr):
    z = np.exp(-2j * np.pi * freqs / sr)
    return (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z)


def k_weight(audio: np.ndarray, sr: int) -> np.ndarray:
    """BS.1770 K-weighting (shelf + high-pass) applied in the frequency domain with numpy.
    Avoids scipy, whose BLAS DLL takes minutes to load the first time on some Windows PCs."""
    n = len(audio)
    m = 1 << int(np.ceil(np.log2(n + sr // 2)))       # pad: filters ring out, no wrap-around
    freqs = np.fft.rfftfreq(m, 1 / sr)
    b1, a1 = _biquad("highshelf", 1681.97, 0.7072, 3.9998, sr)
    b2, a2 = _biquad("highpass", 38.135, 0.5003, 0, sr)
    h = _biquad_response(b1, a1, freqs, sr) * _biquad_response(b2, a2, freqs, sr)
    spec = np.fft.rfft(audio, m, axis=0) * h[:, None]
    return np.fft.irfft(spec, m, axis=0)[:n]


def lufs(audio: np.ndarray, sr: int) -> float:
    """Integrated loudness, ITU-R BS.1770-4 (K-weighting, 400 ms gated blocks)."""
    y = k_weight(audio.astype(np.float64), sr)
    blk, hop = int(0.4 * sr), int(0.1 * sr)
    if len(y) < blk:
        return -70.0
    z = np.array([np.mean(y[i:i + blk] ** 2, axis=0).sum() for i in range(0, len(y) - blk + 1, hop)])
    l = -0.691 + 10 * np.log10(z + 1e-12)
    z = z[l > -70]
    if not len(z):
        return -70.0
    rel = -0.691 + 10 * np.log10(z.mean()) - 10
    z2 = z[(-0.691 + 10 * np.log10(z + 1e-12)) > rel]
    return float(-0.691 + 10 * np.log10((z2 if len(z2) else z).mean()))


def _onsets(S, hop_t):
    flux = np.maximum(np.diff(np.log1p(S), axis=0), 0).sum(1)
    flux = flux - np.convolve(flux, np.ones(16) / 16, "same")
    flux = np.maximum(flux, 0)
    if not len(flux):
        return flux, []
    thr = flux.mean() + 1.5 * flux.std()
    on = [i for i in range(1, len(flux) - 1)
          if flux[i] > thr and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]]
    return flux, on


def _tempo(flux, hop_t):
    if len(flux) < 200:
        return None
    ac = np.correlate(flux, flux, "full")[len(flux) - 1:]
    lags = np.arange(len(ac)) * hop_t
    ok = (lags >= 60 / 180) & (lags <= 60 / 70)
    if not ok.any() or ac[ok].max() <= 0:
        return None
    return float(60 / lags[ok][np.argmax(ac[ok])])


def _f0(seg, sr, fmin=25.0, fmax=2000.0):
    """Fundamental of a short segment: strongest spectral peak, corrected to a real
    subharmonic when there is one. Works for pure sines (M8 WAVSYNTH sine has no
    harmonics) as well as harmonic-rich sounds."""
    if len(seg) < 1024:
        return None
    n = 1 << int(np.ceil(np.log2(len(seg) * 8)))     # fine bins for bass pitches
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n))
    freqs = np.fft.rfftfreq(n, 1 / sr)
    sel = (freqs >= fmin) & (freqs <= fmax)
    if not sel.any():
        return None
    k = int(np.argmax(np.where(sel, spec, 0)))
    if spec[k] <= 0 or spec[k] < 8 * np.median(spec[sel]):
        return None
    k2 = int(round(k / 2))                            # louder 2nd harmonic than fundamental?
    if freqs[k2] >= fmin and spec[max(0, k2 - 2):k2 + 3].max() >= 0.3 * spec[k]:
        k = k2 - 2 + int(np.argmax(spec[max(0, k2 - 2):k2 + 3]))
    f = float(freqs[k])
    if 0 < k < len(spec) - 1:                         # parabolic refinement, within the bin
        a_, b_, c_ = (np.log(spec[k - 1] + 1e-12), np.log(spec[k] + 1e-12),
                      np.log(spec[k + 1] + 1e-12))
        d = a_ - 2 * b_ + c_
        if d < -1e-9:
            f += float(np.clip(0.5 * (a_ - c_) / d, -0.5, 0.5)) * (freqs[1] - freqs[0])
    return f


def _level_db(mono, hop, win):
    frames = 1 + (len(mono) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(frames)[:, None]
    return 10 * np.log10(np.mean(mono[idx] ** 2, axis=1) + 1e-12)


def energy_onsets(mono, sr, hop=256, win=1024, rise_db=3.0, min_gap=0.09, floor_db=-50.0):
    """Note starts from level rises: the first frame whose level is rise_db above the
    minimum of the previous 60 ms, back-dated to that minimum (the start of the attack)."""
    if len(mono) < win:
        return []
    db = _level_db(mono, hop, win)
    look = max(1, int(0.06 * sr / hop))
    out, last, armed = [], -1e9, True
    for i in range(look, len(db)):
        seg = db[i - look:i]
        rise = db[i] - seg.min()
        if rise < rise_db * 0.5:
            armed = True                    # re-arm once the level has settled
        if armed and rise >= rise_db and db[i] >= floor_db:
            quiet = np.nonzero(seg <= seg.min() + 1.0)[0]       # latest quiet frame
            start = (i - look + int(quiet[-1])) * hop + win // 2
            if (start - last) / sr >= min_gap:
                out.append(start)
                last = start
            armed = False
    return out


def pitch_track(mono, sr, hop_s=0.03, win_s=0.09):
    """(sample, Hz or None) every hop_s."""
    hop, w = int(hop_s * sr), int(win_s * sr)
    return [(i, _f0(mono[i:i + w], sr)) for i in range(0, max(0, len(mono) - w), hop)]


def note_onsets(mono, sr):
    """All note starts: level rises, pitch changes without a level rise (legato), and a
    note already sounding when the recording begins."""
    on = energy_onsets(mono, sr)
    track = pitch_track(mono, sr)
    cls = [round(12 * np.log2(f / 440)) if f else None for _, f in track]
    for j in range(1, len(track) - 1):
        a, b, c = cls[j - 1], cls[j], cls[j + 1]
        if b is not None and b == c and a is not None and a != b:
            t = track[j][0]
            if all(abs(t - o) > int(0.09 * sr) for o in on):
                on.append(t)
    if len(track) > 2 and cls[0] is not None and cls[0] == cls[1] == cls[2]:
        if all(o > int(0.09 * sr) for o in on):
            on.append(0)
    return sorted(on)


def note_name(f):
    m = int(round(69 + 12 * np.log2(f / 440)))
    return f"{NOTE_NAMES[m % 12]}{m // 12 - 1}"


def notes_heard(mono, sr, onset_samples):
    """Pitch at each note start; '?' when there's no steady pitch (drums, noise, sweeps)."""
    out = []
    for a in onset_samples:
        w = int(0.09 * sr)
        a0 = a + int(0.03 * sr)           # skip the attack transient
        f1 = _f0(mono[a0:a0 + w], sr)
        f2 = _f0(mono[a0 + int(0.045 * sr):a0 + int(0.045 * sr) + w], sr)
        steady = f1 and f2 and abs(12 * np.log2(f1 / f2)) < 0.7
        out.append(note_name(f1) if steady else "?")
    return out


def groove(onset_times: list[float], bpm: float):
    """Timing vs the 16th grid: mean deviation and swing (offbeat 16ths late, % of a 16th)."""
    if len(onset_times) < 6 or not bpm:
        return None
    step = 60 / bpm / 4
    t = np.array(onset_times)
    ph = (t / step) % 1.0
    ang = np.angle(np.mean(np.exp(2j * np.pi * ph)))       # best-fit grid phase
    t0 = (ang / (2 * np.pi)) * step
    rel = (t - t0) / step
    idx = np.round(rel).astype(int)
    dev = (rel - idx) * step * 1000                           # ms
    even = dev[idx % 2 == 0]
    odd = dev[idx % 2 == 1]
    swing = None
    if len(even) >= 3 and len(odd) >= 3:
        swing = float((np.median(odd) - np.median(even)) / (step * 1000) * 100)
    return {"mean_abs_dev_ms": float(np.mean(np.abs(dev))),
            "swing_pct": swing, "n": int(len(t))}


# --------------------------------------------------------------- analysis --

def features(audio: np.ndarray, sr: int, bpm: float | None = None) -> dict:
    if audio.ndim == 1:
        audio = np.stack([audio, audio], 1)
    L, R = audio[:, 0], audio[:, 1]
    mono = (L + R) / 2
    side = (L - R) / 2
    peak, rms = float(np.max(np.abs(audio))), float(np.sqrt(np.mean(mono ** 2)))
    S = _stft(mono)
    freqs = np.fft.rfftfreq(2048, 1 / sr)
    power = (S ** 2).sum(0)
    tot = power.sum() + 1e-12
    bands = {n: float(100 * power[(freqs >= a) & (freqs < b)].sum() / tot) for n, a, b in BANDS}
    third = []
    for f in THIRD_OCT:
        lo, hi = f / 2 ** (1 / 6), f * 2 ** (1 / 6)
        sel = (freqs >= lo) & (freqs < hi)
        third.append(10 * np.log10(power[sel].sum() / tot + 1e-12) if sel.any() else -120.0)
    hop_t = 512 / sr
    flux, on = _onsets(S, hop_t)
    tempo = _tempo(flux, hop_t)
    tonal = (freqs > 55) & (freqs < 4000)
    pcs = np.round(69 + 12 * np.log2(freqs[tonal] / 440)).astype(int) % 12
    chroma = np.bincount(pcs, weights=power[tonal], minlength=12)
    chroma = chroma / (chroma.sum() + 1e-12)
    maj = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
    mnr = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
    if chroma.std() > 1e-9:
        key_score, key = max((float(np.corrcoef(chroma, np.roll(p, k))[0, 1]), f"{NOTE_NAMES[k]} {m}")
                             for k in range(12) for p, m in ((maj, "major"), (mnr, "minor")))
    else:
        key_score, key = 0.0, "-"
    on_e = note_onsets(mono, sr)
    onset_t = [a / sr for a in on_e]
    heard = notes_heard(mono, sr, on_e)
    return {
        "notes": heard,
        "seconds": len(mono) / sr, "sr": sr,
        "lufs": lufs(audio, sr), "peak_db": _db(peak), "rms_db": _db(rms),
        "crest_db": _db(peak) - _db(rms),
        "clip_pct": float(100 * np.mean(np.abs(audio) > 0.999)),
        "silent": rms < 1e-4,
        "bands": bands, "third_oct_db": third,
        "centroid_hz": float((freqs * power).sum() / tot),
        "width": float(np.sqrt(np.mean(side ** 2)) / (rms + 1e-12)),
        "onsets_per_s": len(on_e) / (len(mono) / sr),
        "tempo": tempo,
        "groove": groove(onset_t, bpm or tempo),
        "key": key, "key_conf": float(key_score),
        "top_pitch": [NOTE_NAMES[i] for i in np.argsort(chroma)[::-1][:4]],
        "_S": S, "_freqs": freqs, "_onsets": on, "_onset_t": onset_t, "_hop_t": hop_t,
        "_mono": mono,
    }


def report(f: dict, label: str | None = None) -> str:
    lines = []
    if label:
        lines.append(f"[{label}]")
    if f["silent"]:
        lines.append("SILENCE - nothing audible (playing? muted? instrument volume 0? USB audio?)")
    lines += [
        f"Length {f['seconds']:.1f}s @ {f['sr']} Hz",
        f"Loudness {f['lufs']:.1f} LUFS, peak {f['peak_db']:.1f} dBFS, crest {f['crest_db']:.1f} dB"
        + (f", CLIPPING {f['clip_pct']:.2f}% of samples" if f["clip_pct"] > 0.01 else ""),
        "Balance: " + ", ".join(f"{k} {v:.0f}%" for k, v in f["bands"].items()),
        f"Brightness (centroid) {f['centroid_hz']:.0f} Hz; stereo width {f['width']:.2f}"
        + (" (mono)" if f["width"] < 0.05 else ""),
        f"Onsets {f['onsets_per_s']:.1f}/s" + (f", tempo ~{f['tempo']:.0f} BPM" if f["tempo"] else ""),
    ]
    g = f["groove"]
    if g:
        sw = f", swing {g['swing_pct']:+.0f}% of a 16th" if g["swing_pct"] is not None else ""
        lines.append(f"Timing: hits {g['mean_abs_dev_ms']:.1f} ms off the 16th grid on average{sw}")
    tonal = [n for n in f.get("notes", []) if n != "?"]
    if f.get("notes"):
        lines.append("Notes heard at onsets (standard pitch, C4 = 261.6 Hz): "
                     + " ".join(f["notes"][:32]) + (" ..." if len(f["notes"]) > 32 else ""))
    if tonal:
        pcs = [n.rstrip("-0123456789") for n in f["notes"] if n != "?"]
        lines.append("Melody as pitch classes (compare with the written notes; the M8's "
                     "octave numbers can differ from standard pitch): " + " ".join(pcs[:32]))
    if len({n.rstrip("-0123456789") for n in tonal}) >= 3:       # 3+ pitch classes
        lines.append(f"Key guess {f['key']} ({f['key_conf']:.2f}) - rough, trust the written notes")
    return "\n".join(lines)


def _fig_to_png(fig) -> bytes:
    import matplotlib.pyplot as plt
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=80)
    plt.close(fig)
    return buf.getvalue()


def spectrogram_png(f: dict, title="M8 output") -> bytes:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    S, freqs, hop_t, mono = f["_S"], f["_freqs"], f["_hop_t"], f["_mono"]
    sr = f["sr"]
    t = np.arange(S.shape[0]) * hop_t
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10, 6), sharex=True,
                                 gridspec_kw={"height_ratios": [3, 1]})
    sdb = 20 * np.log10(S.T + 1e-9)
    top = max(float(sdb.max()), 20.0)        # absolute floor: silence stays dark
    a1.pcolormesh(t, freqs, sdb, shading="auto", cmap="magma", vmin=top - 80, vmax=top)
    a1.set_yscale("symlog", linthresh=200)
    a1.set_ylim(30, sr / 2)
    a1.set_ylabel("Hz")
    a1.set_title(f"{title} - spectrogram")
    env = np.sqrt(np.convolve(mono ** 2, np.ones(512) / 512, "same"))[::512][:len(t)]
    a2.plot(t[:len(env)], 20 * np.log10(env + 1e-9), lw=0.8)
    for ot in f.get("_onset_t", []):
        a2.axvline(ot, color="r", lw=0.4, alpha=0.6)
    a2.set_ylim(-70, 0)
    a2.set_ylabel("dBFS")
    a2.set_xlabel("s  (red = onsets)")
    fig.tight_layout()
    return _fig_to_png(fig)


def analyze(audio, sr, label=None, bpm=None, store=True):
    f = features(audio, sr, bpm)
    if store and label:
        LIBRARY[label] = f
    LIBRARY["last"] = f
    return report(f, label), spectrogram_png(f, label or "M8 output")


def compare(a: str, b: str):
    if a not in LIBRARY or b not in LIBRARY:
        raise RuntimeError(f"unknown label(s); have: {', '.join(LIBRARY)}")
    fa, fb = LIBRARY[a], LIBRARY[b]
    lines = [f"{b} vs {a}:",
             f"Loudness {fb['lufs'] - fa['lufs']:+.1f} LU, peak {fb['peak_db'] - fa['peak_db']:+.1f} dB, "
             f"crest {fb['crest_db'] - fa['crest_db']:+.1f} dB",
             "Balance: " + ", ".join(f"{k} {fb['bands'][k] - fa['bands'][k]:+.0f} pts" for k in fa["bands"]),
             f"Brightness {fb['centroid_hz'] - fa['centroid_hz']:+.0f} Hz, width {fb['width'] - fa['width']:+.2f}, "
             f"onsets {fb['onsets_per_s'] - fa['onsets_per_s']:+.1f}/s"]
    da, db = np.array(fa["third_oct_db"]), np.array(fb["third_oct_db"])
    diff = db - da
    big = [(THIRD_OCT[i], diff[i]) for i in np.argsort(-np.abs(diff))[:4] if abs(diff[i]) > 2]
    if big:
        lines.append("Biggest spectral differences: " +
                     ", ".join(f"{f:.0f} Hz {d:+.1f} dB" for f, d in sorted(big)))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.semilogx(THIRD_OCT, da, label=a, lw=2)
    ax.semilogx(THIRD_OCT, db, label=b, lw=2)
    ax.set_xlabel("Hz")
    ax.set_ylabel("dB (relative, 1/3 octave)")
    ax.set_ylim(max(-60, min(da.min(), db.min()) - 3), max(da.max(), db.max()) + 3)
    ax.grid(alpha=0.3, which="both")
    ax.legend()
    ax.set_title("Spectral balance comparison")
    fig.tight_layout()
    return "\n".join(lines), _fig_to_png(fig)
