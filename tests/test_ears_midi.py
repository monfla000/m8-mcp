import numpy as np
from m8_mcp import ears, midi


def tone(f, amp, sec=5, sr=48000):
    t = np.arange(int(sec * sr)) / sr
    x = amp * np.sin(2 * np.pi * f * t)
    return np.stack([x, x], 1).astype(np.float32), sr


def test_lufs_reference():
    a, sr = tone(997, 0.1)
    assert abs(ears.lufs(a, sr) - (-20.0)) < 0.3
    a, sr = tone(997, 1.0)
    assert abs(ears.lufs(a, sr) - 0.0) < 0.3


def test_groove_swing():
    bpm = 120
    step = 60 / bpm / 4
    on = []
    for i in range(32):
        on.append(i * step + (0.25 * step if i % 2 else 0))
    g = ears.groove(on, bpm)
    assert 20 < g["swing_pct"] < 30
    g2 = ears.groove([i * step for i in range(32)], bpm)
    assert abs(g2["swing_pct"]) < 2 and g2["mean_abs_dev_ms"] < 1


def kick_loop(sr=44100, bpm=120, sec=8):
    x = np.zeros(int(sec * sr))
    for b in np.arange(0, sec, 60 / bpm):
        i = int(b * sr); n = min(len(x) - i, int(0.25 * sr)); tt = np.arange(n) / sr
        x[i:i + n] += 0.8 * np.sin(2 * np.pi * (50 + 100 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 12)
    return np.stack([x, x], 1).astype(np.float32), sr


def test_analyze_compare():
    a, sr = kick_loop()
    rep, png = ears.analyze(a, sr, "kick", bpm=120)
    assert "tempo ~120" in rep and png[:4] == b"\x89PNG"
    t = np.arange(len(a)) / sr
    hat = 0.05 * np.random.default_rng(0).standard_normal(len(a)) * (np.sin(2 * np.pi * 4 * t) > 0.9)
    b = a + np.stack([hat, hat], 1).astype(np.float32)
    ears.analyze(b, sr, "kick+hat", bpm=120)
    rep, png = ears.compare("kick", "kick+hat")
    assert "Brightness +" in rep and png[:4] == b"\x89PNG"


def test_wav_roundtrip(tmp_path):
    from scipy.io import wavfile
    a, sr = kick_loop(sec=3)
    p = tmp_path / "ref.wav"
    wavfile.write(p, sr, (a * 32767).astype(np.int16))
    x, sr2 = ears.load_wav(str(p))
    assert sr2 == sr and x.shape == a.shape and abs(x.max() - a.max()) < 1e-3


def test_midi_schedule():
    ev, total, length = midi.schedule([{"ch": 1, "step": 0, "note": "C2", "len": 2},
                                       {"ch": 2, "step": 4, "note": 45}], loops=2)
    assert length == 16 and total == 2 * 16 * 6
    ons = [(t, a) for t, k, a in ev if k == 1]
    assert ons[0] == (0, ("note_on", 0, 36, 100))
    assert (24, ("note_on", 1, 45, 100)) in ons
    assert (96, ("note_on", 0, 36, 100)) in ons
    assert midi.note_num("C4") == 60 and midi.note_num("C-4") == 60 and midi.note_num("Bb3") == 58


def test_notes_heard_on_bassline():
    sr = 44100
    notes = [("C2", 65.41), ("D#2", 77.78), ("G2", 98.0), ("A#2", 116.54)]
    x = np.zeros(int(sr * 2.4))
    for i, (_, f) in enumerate(notes):
        a = int((0.25 + i * 0.5) * sr)
        t = np.arange(int(0.45 * sr)) / sr
        tone = sum(np.sin(2 * np.pi * f * h * t) / h for h in (1, 2, 3, 4))
        x[a:a + len(t)] += 0.3 * tone * np.exp(-t * 12)        # plucked: decays to ~0
    f = ears.features(np.stack([x, x], 1).astype(np.float32), sr)
    assert f["notes"] == [n for n, _ in notes]


def test_record_never_hangs(monkeypatch):
    import sys, types, time
    class Dead:                                   # an input stream that never delivers audio
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def start(self): pass
        def stop(self): pass
        def close(self): pass
    fake_sd = types.SimpleNamespace(
        InputStream=Dead,
        query_devices=lambda d=None: {"default_samplerate": 44100, "name": "M8", "max_input_channels": 2,
                                      "hostapi": 0} if d is not None else [],
        query_hostapis=lambda i: {"name": "WASAPI"})
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    monkeypatch.setattr(ears, "find_input", lambda hint="m8": 0)
    t = time.time()
    import pytest
    with pytest.raises(RuntimeError, match="delivered nothing"):
        ears.Recorder(0.5).start(ready_timeout=0.5)
    assert time.time() - t < 3


def test_kick_is_unpitched():
    sr = 48000
    x = np.zeros(sr * 3)
    for k in range(6):
        a = int((0.2 + k * 0.45) * sr)
        t = np.arange(int(0.3 * sr)) / sr
        x[a:a + len(t)] += 0.3 * np.sin(2 * np.pi * (45 + 120 * np.exp(-t * 25)) * t) * np.exp(-t * 9)
    f = ears.features(np.stack([x, x], 1).astype(np.float32), sr)
    # a sweeping kick has no steady pitch; at most the odd hit's settled body gets a name
    assert f["notes"] and f["notes"].count("?") >= 2 * len(f["notes"]) / 3, f["notes"]


def test_silence_spectrogram_is_dark():
    import io
    from PIL import Image as PILImage
    f = ears.features(np.zeros((48000 * 2, 2), np.float32), 48000)
    img = PILImage.open(io.BytesIO(ears.spectrogram_png(f))).convert("L")
    w, h = img.size
    assert np.asarray(img.crop((w // 4, h // 8, 3 * w // 4, h // 2))).mean() < 60


def test_listening_never_imports_scipy():
    """scipy's BLAS DLL took ~2 minutes to load on first use on a real Windows PC."""
    import subprocess, sys, textwrap
    code = textwrap.dedent("""
        import sys, numpy as np
        from m8_mcp import ears
        t = np.arange(48000 * 3) / 48000
        x = (0.1 * np.sin(2 * np.pi * 110 * t)).astype(np.float32)
        rep, png = ears.analyze(np.stack([x, x], 1), 48000, "t")
        assert 'scipy' not in sys.modules, [m for m in sys.modules if m.startswith('scipy')][:5]
        print("ok")
    """)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.stdout.strip() == "ok", r.stderr[-800:]


def test_save_wav_roundtrip(tmp_path):
    a, sr = kick_loop(sec=2)
    ears.save_wav(tmp_path / "r.wav", a, sr)
    x, sr2 = ears.load_wav(str(tmp_path / "r.wav"))
    assert sr2 == sr and x.shape == a.shape and np.abs(x - a).max() < 1e-3


def test_real_m8_wavsynth_melody():
    """Recorded from a real M8 (fw 6.6.2): phrase C-3 E-3 D#3 G-3 G-3 A#3 on a WAVSYNTH sine
    with ~8 Hz sidebands. Sounds two octaves below standard naming (C-3 = 32.7 Hz)."""
    from pathlib import Path
    x, sr = ears.load_wav(str(Path(__file__).parent / "fixtures" / "real-wavsynth-phrase.wav"))
    f = ears.features(x, sr, 124)
    pcs = [n.rstrip("-0123456789") for n in f["notes"]]
    want = ["C", "E", "D#", "G", "G", "A#"]
    # the recording starts mid-phrase, so accept any rotation of the written melody
    rots = [want[i:] + want[:i] for i in range(6)]
    assert any(pcs[j:j + 6] == r for r in rots for j in range(len(pcs) - 5)), f["notes"]
    assert 6 <= len(f["notes"]) <= 9                 # no false onsets from the sidebands


def test_real_m8_keyjazz_octaves():
    """Real M8 keyjazz 36/48/60/72 on a sine WAVSYNTH, back to back; the recording starts
    mid-way through the first note and the notes are separated by only tiny level dips."""
    from pathlib import Path
    x, sr = ears.load_wav(str(Path(__file__).parent / "fixtures" / "real-keyjazz-octaves.wav"))
    f = ears.features(x, sr)
    assert f["notes"] == ["C2", "C3", "C4", "C5"], f["notes"]
    assert "Key guess" not in ears.report(f)          # one pitch class, no key
    t = f["_onset_t"]
    for got, true in zip(t[1:], [0.23, 0.97, 1.66]):     # real note changes
        assert abs(got - true) < 0.05, t
