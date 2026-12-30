"""msiq-cmus: a cmus-style player built exclusively for the .msiq format.

Original legacy player preserved as tui_legacy.py; render(path) keeps the exact
same signature and bit-identical output, backed by a compiled C sine mixer.
"""
import collections, ctypes, curses, glob, hashlib, json, math, os, signal, subprocess, sys, time, wave
import numpy as np

RATE = 22050
AMP = 0.003
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.expanduser('~/.cache/msiq_cmus')
META_CACHE = os.path.join(CACHE_DIR, 'meta.json')
DIRS_FILE = os.path.expanduser('~/.msiq_library_dirs')
OUT_WAV = os.path.abspath('out.wav')

# ---------------------------------------------------------------------------
# Fast bit-exact renderer: embedded C compiled once, NumPy fallback otherwise.
# ---------------------------------------------------------------------------
C_SOURCE = r'''
#include <stdint.h>
#include <stdlib.h>
#include <math.h>
#define RATE 22050
static double SIN[RATE];
static int ready = 0;
void render_notes(const int32_t *notes, int32_t n, int32_t *out, int32_t n_samples) {
    if (!ready) {
        for (int i = 0; i < RATE; i++) SIN[i] = sin(2.0 * 3.14159265358979323846 * i / RATE);
        ready = 1;
    }
    double *buf = (double *)calloc((size_t)n_samples, sizeof(double));
    if (!buf) return;
    for (int32_t k = 0; k < n; k++) {
        const int32_t s = notes[4*k], d = notes[4*k+1], f = notes[4*k+2], v = notes[4*k+3];
        int32_t st = (int32_t)((int64_t)s * RATE / 1000);
        int32_t cnt = (int32_t)((int64_t)d * RATE / 1000);
        if (st < 0) { cnt += st; st = 0; }
        if (cnt <= 0 || st >= n_samples || f <= 0 || v <= 0) continue;
        if (cnt > n_samples - st) cnt = n_samples - st;
        const double amp = 0.3 * (v / 100.0);
        int64_t idx = 0;
        double *dst = buf + st;
        for (int32_t j = 0; j < cnt; j++) {
            dst[j] += amp * SIN[idx];
            idx += f;
            if (idx >= RATE) idx %= RATE;
        }
    }
    for (int32_t i = 0; i < n_samples; i++) {
        double x = buf[i];
        if (x > 1.0) x = 1.0; else if (x < -1.0) x = -1.0;
        out[i] = (int32_t)(x * 32767.0);
    }
    free(buf);
}
'''

_LIB = None
_SIN_TABLE = None


def _get_lib():
    global _LIB
    if _LIB is not None:
        return _LIB
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tag = hashlib.sha1(C_SOURCE.encode()).hexdigest()[:12]
        so = os.path.join(CACHE_DIR, 'render_' + tag + '.so')
        c = os.path.join(CACHE_DIR, 'render_' + tag + '.c')
        if not os.path.exists(so):
            with open(c, 'w') as fh:
                fh.write(C_SOURCE)
            subprocess.run(['gcc', '-O3', '-shared', '-fPIC', '-o', so, c, '-lm'],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                os.unlink(c)
            except OSError:
                pass
        lib = ctypes.CDLL(so)
        lib.render_notes.argtypes = [ctypes.POINTER(ctypes.c_int32), ctypes.c_int32,
                                     ctypes.POINTER(ctypes.c_int32), ctypes.c_int32]
        _LIB = lib
    except Exception:
        _LIB = False
    return _LIB


def _write_wav(pcm, path=OUT_WAV):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.astype('<i2', copy=False).tobytes() if pcm.dtype != np.int16
                      else pcm.tobytes())


def load_notes(path):
    """Load a .msiq file into an (N, 4) int32 array; 3-column lines default vol=100."""
    with open(path, 'rb') as fh:
        raw = fh.read()
    n_lines = raw.count(b'\n') + (1 if raw and not raw.endswith(b'\n') else 0)
    try:
        flat = np.fromstring(raw, sep=' ', dtype=np.int64)
        if len(flat) == 4 * n_lines:
            return flat.reshape(-1, 4).astype(np.int32)
        if len(flat) == 3 * n_lines and n_lines:
            out = np.empty((n_lines, 4), dtype=np.int32)
            out[:, :3] = flat.reshape(-1, 3)
            out[:, 3] = 100
            return out
    except (ValueError, TypeError):
        pass
    rows = []
    with open(path) as fh:
        for line in fh:
            p = line.split()
            if len(p) == 3:
                p.append('100')
            if len(p) == 4:
                try:
                    rows.append((int(p[0]), int(p[1]), int(p[2]), int(p[3])))
                except ValueError:
                    continue
    if not rows:
        return np.empty((0, 4), dtype=np.int32)
    return np.array(rows, dtype=np.int32)


def render_pcm(notes_arr, n_samples):
    """Render notes to int16 PCM, bit-identical to the legacy tui.py."""
    out = np.empty(n_samples, dtype=np.int32)
    if len(notes_arr) == 0:
        out.fill(0)
        return out.astype('<i2')
    lib = _get_lib()
    if lib:
        lib.render_notes(notes_arr.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)),
                         len(notes_arr),
                         out.ctypes.data_as(ctypes.POINTER(ctypes.c_int32)), n_samples)
    else:
        global _SIN_TABLE
        if _SIN_TABLE is None:
            _SIN_TABLE = np.sin(2 * np.pi * np.arange(RATE) / RATE)
        buf = np.zeros(n_samples, dtype=np.float64)
        for s, d, f, v in notes_arr:
            st = int(s * RATE / 1000)
            cnt = min(int(d * RATE / 1000), n_samples - st)
            if cnt <= 0 or f <= 0 or v <= 0:
                continue
            buf[st:st + cnt] += AMP * v * _SIN_TABLE[(f * np.arange(cnt)) % RATE]
        np.clip(buf, -1, 1, out=buf)
        out[:] = (buf * 32767).astype(np.int32)
    return out.astype('<i2')


def render(path):
    """Backward-compatible API: writes out.wav, returns (notes, duration_ms)."""
    notes = load_notes(path)
    total = int(max((int(r[0]) + int(r[1]) for r in notes), default=0))
    n_samples = int(total * RATE / 1000)
    _write_wav(render_pcm(notes, n_samples))
    return [tuple(int(x) for x in r) for r in notes], total


# ---------------------------------------------------------------------------
# Metadata cache + playback engine
# ---------------------------------------------------------------------------
def load_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as fh:
            json.dump(obj, fh)
    except OSError:
        pass


def fmt_time(sec):
    if sec is None or sec < 0 or sec > 1e7:
        return '--:--'
    sec = int(sec)
    return '%d:%02d' % (sec // 60, sec % 60) if sec < 3600 else \
           '%d:%02d:%02d' % (sec // 3600, sec % 3600 // 60, sec % 60)


def fmt_size(n):
    for unit in ('B', 'K', 'M', 'G'):
        if n < 1024 or unit == 'G':
            return '%.0f%s' % (n, unit) if unit == 'B' else '%.1f%s' % (n, unit)
        n /= 1024.0


def fmt_count(n):
    if n >= 1_000_000:
        return '%.1fM' % (n / 1e6)
    if n >= 10000:
        return '%.0fk' % (n / 1000)
    return str(n)


class Engine:
    """Playback controller around pw-play with SIGSTOP/SIGCONT pause."""

    def __init__(self):
        self.proc = None
        self.pcm = None
        self.levels = None
        self.path = None
        self.meta = None
        self.state = 'stopped'      # playing | paused | stopped
        self.anchor_pos = 0.0
        self.anchor_time = 0.0
        self.volume = 75
        self.muted = False
        self.on_end = None
        self.error = ''
        self.cache = collections.OrderedDict()
        self.metas = load_json(META_CACHE, {})
        self._meta_dirty = False

    def meta_for(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = os.path.abspath(path)
        sig = [st.st_mtime_ns, st.st_size]
        cached = self.metas.get(key)
        if cached and cached.get('sig') == sig:
            return cached['info']
        try:
            arr = load_notes(path)
        except OSError:
            return None
        if len(arr):
            total_ms = int(np.max(arr[:, 0] + arr[:, 1]))
            info = dict(duration_ms=total_ms, notes=len(arr),
                        minf=int(arr[:, 2].min()), maxf=int(arr[:, 2].max()))
        else:
            info = dict(duration_ms=0, notes=0, minf=0, maxf=0)
        self.metas[key] = dict(sig=sig, info=info)
        self._meta_dirty = True
        return info

    def flush_meta(self):
        if self._meta_dirty:
            save_json(META_CACHE, self.metas)
            self._meta_dirty = False

    @property
    def total_s(self):
        return (self.meta or {}).get('duration_ms', 0) / 1000.0

    def current_pos(self):
        if self.state == 'playing' and self.pcm is not None:
            return min(self.total_s, self.anchor_pos + (time.monotonic() - self.anchor_time))
        return self.anchor_pos

    def _kill(self):
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            try:
                p.kill()
                p.wait(timeout=1.0)
            except Exception:
                pass

    def _spawn(self):
        self._kill()
        if self.pcm is None:
            return
        pos = self.anchor_pos
        start = int(pos * RATE)
        if start >= len(self.pcm):
            start = max(0, len(self.pcm) - 1)
            pos = start / RATE
            self.anchor_pos = pos
        _write_wav(self.pcm[start:])
        vol = 0.0 if self.muted else self.volume / 100.0
        try:
            self.proc = subprocess.Popen(
                ['pw-play', '--volume=%.4f' % max(0.0001, vol), OUT_WAV],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.anchor_time = time.monotonic()
            self.state = 'playing'
            self.error = ''
        except OSError as e:
            self.state = 'stopped'
            self.error = 'pw-play unavailable: %s' % e

    def load(self, path, autoplay=True):
        if not path or not os.path.isfile(path):
            return
        info = self.meta_for(path)
        if info is None:
            self.error = 'cannot read ' + str(path)
            return
        key = os.path.abspath(path)
        if key in self.cache:
            pcm, levels = self.cache[key]
            self.cache.move_to_end(key)
        else:
            arr = load_notes(path)
            n_samples = int(info['duration_ms'] * RATE / 1000)
            pcm = render_pcm(arr, n_samples)
            sec = max(1, int(math.ceil(len(pcm) / RATE)))
            # per-second RMS for the mini level bar
            padded = np.zeros(sec * RATE, dtype=np.float64)
            padded[:len(pcm)] = pcm.astype(np.float64) / 32768.0
            chunk = padded.reshape(sec, RATE)
            levels = np.sqrt(np.mean(chunk * chunk, axis=1))
            if levels.max() > 0:
                levels = levels / levels.max()
            self.cache[key] = (pcm, levels)
            while len(self.cache) > 6:
                self.cache.popitem(last=False)
        self._kill()
        self.path = path
        self.meta = info
        self.pcm = pcm
        self.levels = levels
        self.anchor_pos = 0.0
        if autoplay:
            self._spawn()
        else:
            self.state = 'stopped'

    def play_pause(self):
        if self.pcm is None:
            return
        if self.state == 'playing':
            self.anchor_pos = self.current_pos()
            self.state = 'paused'
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.send_signal(signal.SIGSTOP)
                except Exception:
                    pass
        elif self.state == 'paused':
            self.anchor_time = time.monotonic()
            self.state = 'playing'
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.send_signal(signal.SIGCONT)
                except Exception:
                    self._spawn()
            else:
                self._spawn()
        else:
            self.anchor_pos = 0.0
            self._spawn()

    def seek(self, seconds, absolute=False):
        if self.pcm is None:
            return
        target = seconds if absolute else self.current_pos() + seconds
        self.anchor_pos = max(0.0, min(self.total_s - 0.05, target))
        if self.state == 'playing':
            self._spawn()
        elif self.state == 'paused':
            self._kill()
            self.state = 'stopped'

    def set_volume(self, val):
        self.volume = max(0, min(100, int(val)))
        self.muted = False
        if self.state == 'playing':
            self.anchor_pos = self.current_pos()
            self._spawn()

    def toggle_mute(self):
        self.muted = not self.muted
        if self.state == 'playing':
            self.anchor_pos = self.current_pos()
            self._spawn()

    def tick(self):
        if self.state == 'playing' and self.proc is not None and self.proc.poll() is not None:
            self.proc = None
            self.anchor_pos = self.total_s
            self.state = 'stopped'
            if self.on_end:
                self.on_end()


# ---------------------------------------------------------------------------
# cmus-style curses interface
# ---------------------------------------------------------------------------
try:
    '─▶❚■·'.encode()
    UTF8 = True
except UnicodeEncodeError:
    UTF8 = False
PLAY_GLYPH = '▶' if UTF8 else '>'
PAUSE_GLYPH = '❚❚' if UTF8 else '||'
STOP_GLYPH = '■' if UTF8 else '#'
LINE_GLYPH = '─' if UTF8 else '-'
DOT_GLYPH = '·' if UTF8 else '.'
BLOCKS = ' .:-=+*#%@'


class App:
    def __init__(self, scr):
        self.scr = scr
        self.dirs = [HERE] + [d for d in load_json(DIRS_FILE, []) if os.path.isdir(d)]
        if HERE not in self.dirs:
            self.dirs.insert(0, HERE)
        self.view = 'library'
        self.sel = 0
        self.top = 0
        self.browser_dir = HERE
        self.browser_sel = 0
        self.browser_top = 0
        self.filter = ''
        self.searching = False
        self.queue = []
        self.q_sel = 0
        self.sort_key = 'name'
        self.sort_rev = False
        self.repeat = 0          # 0 off, 1 all, 2 one
        self.shuffle = False
        self.engine = Engine()
        self.engine.on_end = self.next_track
        self.msg = ''
        self.msg_until = 0.0
        self.library = []
        self.scan_library()
        self.refresh_browser()

    def flash(self, text):
        self.msg = text
        self.msg_until = time.monotonic() + 2.5

    # -- collection management ------------------------------------------------
    def scan_library(self):
        found = set()
        for d in self.dirs:
            for p in glob.glob(os.path.join(d, '*.msiq')):
                if os.path.isfile(p):
                    found.add(os.path.abspath(p))
        self.library = sorted(found, key=lambda p: os.path.basename(p).lower())
        self.sort_library()

    def sort_library(self):
        key = self.sort_key
        if key == 'name':
            self.library.sort(key=lambda p: os.path.basename(p).lower(), reverse=self.sort_rev)
        else:
            def k(p):
                m = self.engine.meta_for(p) or {}
                if key == 'dur':
                    return m.get('duration_ms', 0)
                if key == 'notes':
                    return m.get('notes', 0)
                try:
                    return os.path.getsize(p)
                except OSError:
                    return 0
            self.library.sort(key=k, reverse=self.sort_rev)

    def visible(self):
        if self.view == 'library':
            items = self.library
            if self.filter:
                f = self.filter.lower()
                items = [p for p in items if f in os.path.basename(p).lower()]
            return items
        if self.view == 'queue':
            return self.queue
        return [it for it in self.browser_items()]

    def browser_items(self):
        out = [('dir', '..', os.path.dirname(self.browser_dir))]
        try:
            names = sorted(os.listdir(self.browser_dir), key=str.lower)
        except OSError:
            return out
        for name in names:
            if name.startswith('.'):
                continue
            p = os.path.join(self.browser_dir, name)
            if os.path.isdir(p):
                out.append(('dir', name + '/', p))
            elif name.lower().endswith('.msiq'):
                out.append(('file', name, p))
        return out

    def refresh_browser(self):
        self.browser_sel = max(0, min(self.browser_sel, max(0, len(self.browser_items()) - 1)))

    def cur_items(self):
        return self.visible()

    # -- playback -------------------------------------------------------------
    def play_index(self, idx):
        items = self.cur_items()
        if not items or idx < 0 or idx >= len(items):
            return
        path = items[idx][2] if self.view == 'browser' else items[idx]
        self.engine.load(path, autoplay=True)
        self.flash('loading ' + os.path.basename(path))

    def next_track(self):
        if self.repeat == 2 and self.engine.path:
            self.engine.load(self.engine.path, autoplay=True)
            return
        if self.queue:
            path = self.queue.pop(0)
            self.engine.load(path, autoplay=True)
            return
        items = self.library
        if not items:
            self.engine.state = 'stopped'
            return
        if self.shuffle and len(items) > 1:
            import random
            choices = [p for p in items if p != self.engine.path] or items
            path = random.choice(choices)
        elif self.engine.path in items:
            i = (items.index(self.engine.path) + 1) % len(items)
            if not self.repeat and i == 0:
                self.engine.state = 'stopped'
                return
            path = items[i]
        else:
            path = items[0]
        self.engine.load(path, autoplay=True)

    def prev_track(self):
        if self.engine.pcm is not None and self.engine.current_pos() > 3.0:
            self.engine.seek(0, absolute=True)
            return
        items = self.library
        if not items:
            return
        if self.engine.path in items:
            i = (items.index(self.engine.path) - 1) % len(items)
            path = items[i]
        else:
            path = items[0]
        self.engine.load(path, autoplay=True)

    # -- drawing --------------------------------------------------------------
    def put(self, y, x, s, attr=0):
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and 0 <= x < w:
            try:
                self.scr.addstr(y, x, s[:max(0, w - x - 1)], attr)
            except (curses.error, UnicodeEncodeError):
                pass

    def bar(self, frac, width):
        filled = max(0, min(width, int(round(frac * width))))
        return '=' * filled + '-' * (width - filled)

    def draw(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        if h < 8 or w < 30:
            self.put(0, 0, 'terminal too small', 0)
            scr.refresh()
            return

        eng = self.engine
        view_names = {'library': 'LIBRARY', 'browser': 'BROWSER', 'queue': 'QUEUE'}
        # header
        scr.attron(curses.color_pair(1) | curses.A_BOLD)
        self.put(0, 0, ' ' * (w - 1))
        scr.attroff(curses.color_pair(1) | curses.A_BOLD)
        self.put(0, 1, 'msiq-cmus', curses.color_pair(1) | curses.A_BOLD)
        self.put(0, 12, '[%s]' % view_names[self.view], curses.color_pair(1) | curses.A_BOLD)
        hdr = '  %s  |  %d tracks  |  sort:%s%s  rep:%s  shuf:%s' % (
            HERE if self.view == 'library' else self.browser_dir,
            len(self.library), self.sort_key, 'v' if self.sort_rev else '^',
            ('off', 'all', 'one')[self.repeat], 'on' if self.shuffle else 'off')
        self.put(0, 24, hdr[:w - 25], curses.color_pair(1))

        body_h = h - 5
        body_y = 2

        if self.view == 'library':
            self.draw_list(body_y, body_h, w)
        elif self.view == 'queue':
            self.draw_queue(body_y, body_h, w)
        else:
            self.draw_browser(body_y, body_h, w)

        # separator
        self.put(h - 4, 0, LINE_GLYPH * (w - 1), curses.color_pair(5))

        # mini level/waveform bar with playhead
        if eng.levels is not None and eng.total_s > 0:
            width = max(4, w - 4)
            play_i = int(eng.current_pos() / eng.total_s * width)
            n = len(eng.levels)
            line = []
            for i in range(width):
                lv = eng.levels[min(n - 1, int(i / width * n))]
                ch = BLOCKS[min(len(BLOCKS) - 1, int(lv * (len(BLOCKS) - 1) + 0.5))]
                line.append(ch)
            self.put(h - 3, 2, ''.join(line[:width]), curses.color_pair(5))
            if 0 <= play_i < width:
                self.put(h - 3, 2 + play_i, '|', curses.color_pair(7) | curses.A_BOLD)
        else:
            self.put(h - 3, 2, DOT_GLYPH * max(0, w - 4), curses.color_pair(5))

        # status bar
        scr.attron(curses.color_pair(4) | curses.A_BOLD)
        self.put(h - 2, 0, ' ' * (w - 1))
        scr.attroff(curses.color_pair(4) | curses.A_BOLD)
        st = {'playing': PLAY_GLYPH + ' PLAYING',
              'paused': PAUSE_GLYPH + ' PAUSED',
              'stopped': STOP_GLYPH + ' STOPPED'}[eng.state]
        title = os.path.splitext(os.path.basename(eng.path))[0] if eng.path else '(none)'
        pos_s = eng.current_pos()
        self.put(h - 2, 1, st, curses.color_pair(4) | curses.A_BOLD)
        self.put(h - 2, 12, title[:max(8, w - 58)], curses.color_pair(4) | curses.A_BOLD)
        right = '%s/%s' % (fmt_time(pos_s), fmt_time(eng.total_s))
        vol = 'vol:%3d%%' % (0 if eng.muted else eng.volume)
        self.put(h - 2, max(13, w - 41), right, curses.color_pair(4))
        pb_w = max(6, min(16, w - 52))
        self.put(h - 2, max(13, w - 41) + len(right) + 2,
                 '[' + self.bar(pos_s / eng.total_s if eng.total_s else 0, pb_w) + ']',
                 curses.color_pair(8))
        self.put(h - 2, w - 11, vol, curses.color_pair(4))

        # hint / message line
        if self.searching:
            self.put(h - 1, 1, '/ ' + self.filter + '_', curses.color_pair(7) | curses.A_BOLD)
            self.put(h - 1, min(w - 26, 3 + len(self.filter) + 3),
                     '(Enter=keep, Esc=clear)', curses.color_pair(5))
        elif self.msg and time.monotonic() < self.msg_until:
            self.put(h - 1, 1, self.msg[:w - 2], curses.color_pair(7) | curses.A_BOLD)
        elif eng.error:
            self.put(h - 1, 1, eng.error[:w - 2], curses.color_pair(6))
        else:
            hint = ('j/k move  Enter play  Space pause  n/p next/prev  h/l seek  +/- vol  '
                    '/ search  1/2/3 view  a add/enqueue  r repeat  R shuffle  q quit')
            if self.filter:
                hint = 'filter: "%s" (Esc clear)  |  ' % self.filter + hint
            self.put(h - 1, 1, hint[:w - 2], curses.color_pair(5))
        scr.refresh()

    def draw_list(self, y, height, w):
        items = self.visible()
        tw = max(12, w - 46)
        self.put(y, 1, (' %s%3s  %s  %s  %s  %s  %s' % (
            ' ', '#', 'TITLE'.ljust(tw), 'DUR'.rjust(5), 'NOTES'.rjust(7),
            'SIZE'.rjust(6), 'FREQ'.rjust(11))), curses.color_pair(5) | curses.A_BOLD)
        if not items:
            self.put(y + 2, 3, '(empty library - point this player at .msiq files with 2 browser)',
                     curses.color_pair(5))
            return
        self.sel = max(0, min(self.sel, len(items) - 1))
        if self.sel < self.top:
            self.top = self.sel
        if self.sel >= self.top + height - 1:
            self.top = self.sel - height + 2
        rows = min(height - 1, len(items) - self.top)
        for r in range(rows):
            i = self.top + r
            path = items[i]
            meta = self.engine.meta_for(path) or {}
            playing = os.path.abspath(path) == os.path.abspath(self.engine.path or '')
            marker = PLAY_GLYPH if playing else ('>' if i == self.sel else ' ')
            name = os.path.splitext(os.path.basename(path))[0]
            dur = fmt_time(meta.get('duration_ms', 0) / 1000)
            notes = fmt_count(meta.get('notes', 0))
            try:
                size = fmt_size(os.path.getsize(path))
            except OSError:
                size = '?'
            freq = '%d-%d' % (meta.get('minf', 0), meta.get('maxf', 0)) if meta else '?'
            line = ' %s%3d  %s  %s  %s  %s  %s' % (
                marker, i + 1, name[:tw].ljust(tw), dur.rjust(5), notes.rjust(7),
                size.rjust(6), freq.rjust(11))
            attr = 0
            if i == self.sel:
                attr = curses.color_pair(2) | curses.A_BOLD
            elif playing:
                attr = curses.color_pair(3) | curses.A_BOLD
            self.put(y + 1 + r, 1, line[:w - 2], attr)

    def draw_queue(self, y, height, w):
        self.put(y, 1, '  #  QUEUED TRACKS', curses.color_pair(5) | curses.A_BOLD)
        if not self.queue:
            self.put(y + 2, 3, '(queue empty - select a track in LIBRARY and press a)',
                     curses.color_pair(5))
            return
        for r, path in enumerate(self.queue[:height - 1]):
            marker = '>' if r == self.q_sel else ' '
            self.put(y + 1 + r, 1, ' %s%3d  %s' % (marker, r + 1,
                     os.path.basename(path)[:w - 10]),
                     curses.color_pair(2) | curses.A_BOLD if r == self.q_sel else 0)

    def draw_browser(self, y, height, w):
        items = self.browser_items()
        self.put(y, 1, ('  ' + self.browser_dir[:w - 4]), curses.color_pair(5) | curses.A_BOLD)
        self.browser_sel = max(0, min(self.browser_sel, len(items) - 1))
        if self.browser_sel < self.browser_top:
            self.browser_top = self.browser_sel
        if self.browser_sel >= self.browser_top + height - 2:
            self.browser_top = self.browser_sel - height + 3
        for r in range(min(height - 2, len(items) - self.browser_top)):
            i = self.browser_top + r
            kind, name, path = items[i]
            attr = curses.color_pair(2) | curses.A_BOLD if i == self.browser_sel else (
                   curses.color_pair(3) if kind == 'dir' else 0)
            self.put(y + 1 + r, 1, ('> ' if i == self.browser_sel else '  ') +
                     (name[:w - 5]), attr)
        self.put(y + height - 1, 1, 'Enter open/play  a add folder to library  u up',
                 curses.color_pair(5))

    # -- input -----------------------------------------------------------------
    def move(self, d):
        if self.view == 'browser':
            items = self.browser_items()
            self.browser_sel = max(0, min(len(items) - 1, self.browser_sel + d))
        elif self.view == 'queue':
            self.q_sel = max(0, min(len(self.queue) - 1, self.q_sel + d))
        else:
            items = self.visible()
            self.sel = max(0, min(len(items) - 1, self.sel + d))

    def handle_key(self, ch):
        eng = self.engine
        if self.searching:
            if ch in (10, 13, 27):
                self.searching = False
                if ch == 27:
                    self.filter = ''
                    self.sel = 0
            elif ch in (8, 127):
                self.filter = self.filter[:-1]
                self.sel = 0
            elif ch == 21:
                self.filter = ''
            elif 32 <= ch < 127:
                self.filter += chr(ch)
                self.sel = 0
            return True

        if ch == ord('q') or ch == ord('Q'):
            eng._kill()
            eng.flush_meta()
            return False
        if ch in (10, 13):
            if self.view == 'browser':
                items = self.browser_items()
                if items and self.browser_sel < len(items):
                    kind, name, path = items[self.browser_sel]
                    if kind == 'dir':
                        self.browser_dir = path
                        self.browser_sel = self.browser_top = 0
                    else:
                        eng.load(path, autoplay=True)
                        self.flash('playing ' + name)
            elif self.view == 'queue':
                if self.q_sel < len(self.queue):
                    eng.load(self.queue[self.q_sel], autoplay=True)
            else:
                self.play_index(self.sel)
        elif ch == ord(' '):
            if eng.pcm is None:
                self.play_index(self.sel)
            else:
                eng.play_pause()
        elif ch == ord('n'):
            self.next_track()
        elif ch in (ord('p'), ord('b')):
            self.prev_track()
        elif ch == ord('h') or ch == curses.KEY_LEFT:
            eng.seek(-5)
        elif ch == ord('l') or ch == curses.KEY_RIGHT:
            eng.seek(5)
        elif ch == ord('H'):
            eng.seek(-30)
        elif ch == ord('L'):
            eng.seek(30)
        elif ch in (ord('+'), ord('=')):
            eng.set_volume(eng.volume + 5)
        elif ch in (ord('-'), ord('_')):
            eng.set_volume(eng.volume - 5)
        elif ch == ord('m'):
            eng.toggle_mute()
        elif ch in (ord('j'), curses.KEY_DOWN):
            self.move(1)
        elif ch in (ord('k'), curses.KEY_UP):
            self.move(-1)
        elif ch in (ord('g'), curses.KEY_HOME):
            self.sel = self.browser_sel = self.q_sel = self.top = self.browser_top = 0
        elif ch in (ord('G'), curses.KEY_END):
            n = max(0, len(self.cur_items()) - 1)
            if self.view == 'browser':
                self.browser_sel = n
            elif self.view == 'queue':
                self.q_sel = n
            else:
                self.sel = n
        elif ch == curses.KEY_PPAGE:
            self.move(-max(1, self.scr.getmaxyx()[0] - 7))
        elif ch == curses.KEY_NPAGE:
            self.move(max(1, self.scr.getmaxyx()[0] - 7))
        elif ch == ord('/'):
            self.searching = True
            self.filter = ''
            self.sel = 0
            if self.view != 'library':
                self.view = 'library'
        elif ch == 27:
            self.filter = ''
            self.sel = 0
        elif ch == ord('\t') or ch in (ord('1'), ord('2'), ord('3')):
            order = ['library', 'browser', 'queue']
            if ch == ord('\t'):
                self.view = order[(order.index(self.view) + 1) % 3]
            else:
                self.view = order[int(chr(ch)) - 1]
            self.sel = 0
        elif ch == ord('a'):
            if self.view == 'library':
                items = self.visible()
                if items and self.sel < len(items):
                    self.queue.append(items[self.sel])
                    self.flash('queued ' + os.path.basename(items[self.sel]))
            elif self.view == 'browser':
                d = os.path.abspath(self.browser_dir)
                if d not in self.dirs:
                    self.dirs.append(d)
                    save_json(DIRS_FILE, self.dirs[1:])
                    self.scan_library()
                    self.flash('added folder to library: ' + d)
                else:
                    self.flash('folder already in library')
        elif ch == ord('e') and self.view == 'library':
            items = self.visible()
            if items and self.sel < len(items):
                self.queue.append(items[self.sel])
                self.flash('queued ' + os.path.basename(items[self.sel]))
        elif ch == ord('c') and self.view == 'queue':
            self.queue.clear()
            self.q_sel = 0
        elif ch == ord('u'):
            if self.view == 'browser':
                self.browser_dir = os.path.dirname(self.browser_dir)
            else:
                self.scan_library()
                self.flash('library refreshed')
        elif ch == ord('s') and self.view == 'library':
            keys = ['name', 'dur', 'notes', 'size']
            i = keys.index(self.sort_key)
            if self.sort_rev:
                self.sort_rev = False
                self.sort_key = keys[(i + 1) % len(keys)]
            else:
                self.sort_rev = True
            self.sort_library()
            self.sel = 0
        elif ch == ord('r'):
            self.repeat = (self.repeat + 1) % 3
            self.flash('repeat: ' + ('off', 'all', 'one')[self.repeat])
        elif ch == ord('R'):
            self.shuffle = not self.shuffle
            self.flash('shuffle: ' + ('on' if self.shuffle else 'off'))
        return True


def main(scr):
    curses.curs_set(0)
    curses.use_default_colors()
    curses.start_color()
    curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(3, curses.COLOR_GREEN, -1)
    curses.init_pair(4, curses.COLOR_WHITE, curses.COLOR_BLUE)
    curses.init_pair(5, curses.COLOR_CYAN, -1)
    curses.init_pair(6, curses.COLOR_RED, -1)
    curses.init_pair(7, curses.COLOR_YELLOW, -1)
    curses.init_pair(8, curses.COLOR_GREEN, curses.COLOR_BLUE)
    scr.timeout(100)
    app = App(scr)
    while True:
        app.engine.tick()
        app.draw()
        ch = scr.getch()
        if ch == -1:
            continue
        if ch == curses.KEY_RESIZE:
            continue
        if not app.handle_key(ch):
            break


if __name__ == '__main__':
    curses.wrapper(main)
