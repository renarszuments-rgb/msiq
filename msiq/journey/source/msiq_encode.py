"""Phase-coherent audio -> MSIQ encoder (v4-grade synthesis).

Format per line: start_ms duration_ms freq_hz volume
Rendered by tui.py as: 0.3 * (vol/100) * sin(2*pi*freq*i/22050), i from note start.
Because start/duration/freq are integers, every basis value is an exact entry in a
22050-sample sine table -- used here to eliminate trig calls and fit the real
renderer basis directly (phase-coherent matching pursuit + global refinement).
"""
import math, os, subprocess, tempfile, wave
import numpy as np

RATE = 22050
AMP = 0.003                 # 0.3 / 100: renderer amplitude per volume unit
DEFAULT_OUT_DIR = os.path.dirname(os.path.abspath(__file__))  # the msiq folder
PERIOD = RATE               # sin(2*pi*k/RATE) repeats every RATE integer steps
SIN = np.sin(2 * np.pi * np.arange(PERIOD, dtype=np.int64) / RATE)
COS = np.cos(2 * np.pi * np.arange(PERIOD, dtype=np.int64) / RATE)
ROUND = np.round

ALL_BANDS = [(45, 120), (120, 350), (350, 1200),
             (1200, 3500), (3500, 7500), (7500, 10500)]
HI_BANDS = [(1000, 2500), (2500, 5000), (5000, 8000), (8000, 11000)]

PRESETS = {
    'fast': dict(
        A=dict(frame_ms=100, hop_ms=40, K=14, kmax=16, per_band=6, rel_thr=0.004),
        B=dict(frame_ms=60, hop_ms=30, K=7, kmax=12, per_band=4, rel_thr=0.010),
        C=None, D=None,
        refine_before=2, refine_after=0, prune_before=0.08, prune_after=0.0),
    'standard': dict(
        A=dict(frame_ms=100, hop_ms=40, K=20, kmax=24, per_band=9, rel_thr=0.0025),
        B=dict(frame_ms=60, hop_ms=30, K=9, kmax=12, per_band=5, rel_thr=0.008),
        C=dict(frame_ms=30, hop_ms=15, K=8, kmax=8, bands=HI_BANDS, per_band=4,
               rel_thr=0.004, rel_to_band=True, offsets=(0, 1, -1, 2, -2)),
        D=None,
        refine_before=2, refine_after=0, prune_before=0.08, prune_after=0.0),
    'max': dict(
        A=dict(frame_ms=100, hop_ms=40, K=20, kmax=24, per_band=9, rel_thr=0.0025),
        B=dict(frame_ms=60, hop_ms=30, K=9, kmax=12, per_band=5, rel_thr=0.008),
        C=dict(frame_ms=30, hop_ms=15, K=10, kmax=8, bands=HI_BANDS, per_band=5,
               rel_thr=0.003, rel_to_band=True, offsets=(0, 1, -1, 2, -2)),
        D=dict(frame_ms=30, hop_ms=15, K=6, kmax=8, bands=ALL_BANDS,
               per_band=3, rel_thr=0.012),
        refine_before=3, refine_after=2, prune_before=0.08, prune_after=0.12),
}


def basis(f, start_i, length):
    """Exact renderer sine slice for integer frequency f, starting at sample start_i."""
    idx = (f * np.arange(start_i, start_i + length, dtype=np.int64)) % PERIOD
    return SIN[idx]


def render(notes, n_samples):
    """Bit-compatible with tui.py's sine mixer (double precision)."""
    y = np.zeros(n_samples, dtype=np.float64)
    for s, d, f, v in notes:
        st = int(s * RATE / 1000)
        cnt = min(int(d * RATE / 1000), n_samples - st)
        if cnt > 0 and f > 0 and v > 0:
            y[st:st + cnt] += AMP * v * basis(f, 0, cnt)
    return y


def load_audio(path):
    """Decode any ffmpeg-supported audio to mono 22050 Hz float64."""
    with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tf:
        wav_path = tf.name
    try:
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', path,
                        '-ac', '1', '-ar', str(RATE), '-c:a', 'pcm_s16le', wav_path],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with wave.open(wav_path, 'rb') as w:
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data.astype(np.float64) / 32768.0
    finally:
        try:
            os.unlink(wav_path)
        except OSError:
            pass


def candidates(r, L, bands=ALL_BANDS, per_band=5, rel_thr=0.008,
               rel_to_band=False, offsets=(0, 1, -1)):
    spec = np.abs(np.fft.rfft(r * np.hanning(L), n=8192))
    freqs = np.fft.rfftfreq(8192, 1 / RATE)
    spec[(freqs < 45) | (freqs > 11000)] = 0
    gmax = spec.max() + 1e-12
    out = []
    for lo, hi in bands:
        sel = np.where((freqs >= lo) & (freqs < hi))[0]
        if len(sel) == 0:
            continue
        bmax = spec[sel].max() + 1e-12
        thr = (bmax if rel_to_band else gmax) * rel_thr
        order = sel[np.argsort(spec[sel])[::-1]]
        picked = 0
        for idx in order:
            if spec[idx] < thr:
                break
            if idx > 0 and spec[idx - 1] > spec[idx]:
                continue
            if idx + 1 < len(spec) and spec[idx + 1] > spec[idx]:
                continue
            fi = int(round(freqs[idx]))
            for off in offsets:
                f0 = fi + off
                if 45 <= f0 <= 11000 and f0 % 1000 != 0:
                    out.append(f0)
            picked += 1
            if picked >= per_band:
                break
    return np.array(sorted(set(out)), dtype=np.int64)


def fit_stage(x, res, cfg):
    """Phase-coherent matching pursuit. Subtracts fitted notes from res in place."""
    frame_ms = cfg['frame_ms']
    hop_ms = cfg['hop_ms']
    K = cfg['K']
    kmax = cfg['kmax']
    bands = cfg.get('bands', ALL_BANDS)
    per_band = cfg['per_band']
    rel_thr = cfg['rel_thr']
    rel_to_band = cfg.get('rel_to_band', False)
    offsets = cfg.get('offsets', (0, 1, -1))

    N = len(x)
    step = int(hop_ms * RATE / 1000)
    L = int(frame_ms * RATE / 1000)
    j = np.arange(L, dtype=np.int64)
    notes = []
    for p in range(0, N - L + 1, step):
        t_ms = int(p * 1000 / RATE)
        cands = candidates(res[p:p + L], L, bands, per_band, rel_thr, rel_to_band, offsets)
        if len(cands) == 0:
            continue
        idx_mat = (cands[:, None] * j[None, :]) % PERIOD
        S, C = SIN[idx_mat], COS[idx_mat]
        A, B = S @ res[p:p + L], C @ res[p:p + L]
        ks = np.arange(0, min(kmax, t_ms) + 1, dtype=np.int64)
        sts = np.array([int((t_ms - k) * RATE / 1000) for k in ks], dtype=np.int64)
        df = p - sts
        phase_idx = (cands[:, None] * df[None, :]) % PERIOD
        cp, sp = COS[phase_idx], SIN[phase_idx]
        norm2 = L / 2.0
        for _ in range(K):
            proj = A[:, None] * cp + B[:, None] * sp
            flat = int(np.argmax(proj))
            fi, ki = divmod(flat, len(ks))
            amp = proj[fi, ki] / norm2
            if amp <= 0:
                break
            f = int(cands[fi])
            s = t_ms - int(ks[ki])
            st = int(sts[ki])
            d = t_ms + frame_ms - s
            cnt = min(int(d * RATE / 1000), N - st)
            if cnt <= 0:
                break
            v = int(round(amp / AMP))
            if v < 1:
                break
            bas = basis(f, 0, cnt)
            notes.append((s, d, f, v))
            res[st:st + cnt] -= AMP * v * bas
            off = int(df[ki])
            if off >= 0 and off + L <= cnt:
                A -= (AMP * v) * (S @ bas[off:off + L])
                B -= (AMP * v) * (C @ bas[off:off + L])
            else:
                A, B = S @ res[p:p + L], C @ res[p:p + L]
    return notes


def merge_contiguous(notes):
    by = {}
    for s, d, f, v in notes:
        by.setdefault((s, f), []).append((d, v))
    out = []
    for (s, f), lst in by.items():
        out.append((s, max(x[0] for x in lst), f, sum(x[1] for x in lst)))
    out.sort()
    return out


def refine_amplitudes(notes, res, passes=2, damp=0.7, max_rel=0.6):
    """Damped coordinate descent on the exact renderer basis, updating res in place."""
    N = len(res)
    cur = list(notes)
    for _ in range(passes):
        out = []
        for s, d, f, v in cur:
            st = int(s * RATE / 1000)
            cnt = min(int(d * RATE / 1000), N - st)
            if cnt <= 0:
                continue
            b = AMP * basis(f, 0, cnt)
            denom = float(b @ b)
            dv = float(res[st:st + cnt] @ b) / denom if denom > 0 else 0.0
            dv = max(-max_rel * v, min(max_rel * v, dv * damp))
            v2 = max(1, int(round(v + dv)))
            if v2 != v:
                res[st:st + cnt] -= (v2 - v) * b
            out.append((s, d, f, v2))
        cur = out
    return cur


def prune(notes, frac):
    if not frac or not notes:
        return notes
    scored = sorted((v * math.sqrt(d), (s, d, f, v)) for s, d, f, v in notes)
    return [n for _, n in scored[int(len(scored) * frac):]]


def calibrate(notes, x):
    """Single global loudness gain, matching rendered RMS to source."""
    y = render(notes, len(x))
    rms_x = float(np.sqrt(np.mean(x ** 2)))
    rms_y = float(np.sqrt(np.mean(y ** 2)))
    if rms_y <= 1e-12:
        return notes
    k = rms_x / rms_y
    return sorted((s, d, f, max(1, int(round(v * k)))) for s, d, f, v in notes)


def encode_audio(x, preset='max', total_ms=None):
    """Core conversion: float64 mono 22050 Hz audio -> list of (s, d, f, v)."""
    cfg = PRESETS[preset]
    N = len(x)
    if total_ms is None:
        total_ms = int(round(N * 1000 / RATE))
    res = x.copy()

    def clip(notes):
        return [(int(s), min(int(d), total_ms - int(s)), int(f), int(v))
                for s, d, f, v in notes
                if 0 <= s < total_ms and min(d, total_ms - s) > 0]

    n1 = clip(fit_stage(x, res, cfg['A']))
    n2 = clip(fit_stage(x, res, cfg['B']))
    notes = merge_contiguous([n for n in (n1 + n2) if n[3] >= 2])
    if cfg['C']:
        n3 = clip(fit_stage(x, res, cfg['C']))
        notes = merge_contiguous(notes + [n for n in n3 if n[3] >= 2])
    if cfg['refine_before']:
        notes = refine_amplitudes(notes, res, passes=cfg['refine_before'])
    if cfg['prune_before']:
        notes = prune(notes, cfg['prune_before'])
        y = render(notes, N)
        res[:] = x - y
        notes = calibrate(notes, x)
        res[:] = x - render(notes, N)
    if cfg['D']:
        n4 = clip(fit_stage(x, res, cfg['D']))
        notes = merge_contiguous(notes + [n for n in n4 if n[3] >= 2])
    if cfg['refine_after']:
        notes = refine_amplitudes(notes, res, passes=cfg['refine_after'])
    if cfg['prune_after']:
        notes = prune(notes, cfg['prune_after'])
    return calibrate(notes, x)


def encode_file(src, dst=None, preset='max', overwrite=False):
    """Convert one audio file to .msiq. Returns (dst, notes_count, seconds)."""
    import time
    t0 = time.time()
    if dst is None:
        dst = os.path.join(DEFAULT_OUT_DIR, os.path.splitext(os.path.basename(src))[0] + '.msiq')
    if os.path.exists(dst) and not overwrite:
        return dst, -1, 0.0
    parent = os.path.dirname(os.path.abspath(dst))
    os.makedirs(parent, exist_ok=True)
    x = load_audio(src)
    if len(x) < int(0.2 * RATE):
        raise ValueError('audio too short or empty')
    notes = encode_audio(x, preset)
    tmp = dst + '.part'
    with open(tmp, 'w') as fh:
        for s, d, f, v in notes:
            fh.write(f"{s} {d} {f} {v}\n")
    os.replace(tmp, dst)
    return dst, len(notes), time.time() - t0


AUDIO_EXTS = {'.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wma', '.aiff', '.aif'}


def discover(path, out_dir=None, overwrite=False):
    """Return list of (src, dst) for a file or folder (recursive, sorted, skips existing).

    Default output is the msiq folder itself (flat, so tui.py sees every song).
    A custom --out directory preserves the source's relative subfolder structure.
    """
    out_dir = os.path.abspath(out_dir or DEFAULT_OUT_DIR)
    flat = (out_dir == DEFAULT_OUT_DIR)
    if os.path.isfile(path):
        src = path
        dst = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + '.msiq')
        return [(src, dst)] if (overwrite or not os.path.exists(dst)) else []
    items = []
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            if name.startswith('.'):
                continue
            src = os.path.join(root, name)
            base, ext = os.path.splitext(name)
            if ext.lower() not in AUDIO_EXTS:
                continue
            if os.path.getsize(src) == 0:
                continue
            rel = os.path.relpath(src, path)
            stem = os.path.splitext(rel if not flat else name)[0]
            dst = os.path.join(out_dir, stem + '.msiq')
            if overwrite or not os.path.exists(dst):
                items.append((src, dst))
    # resolve case-insensitive output collisions
    seen = set()
    unique = []
    for src, dst in items:
        key = dst.lower()
        if key in seen:
            stem = os.path.splitext(dst)[0]
            i = 2
            while f"{stem}_{i}.msiq".lower() in seen:
                i += 1
            dst = f"{stem}_{i}.msiq"
            key = dst.lower()
        seen.add(key)
        unique.append((src, dst))
    return unique
