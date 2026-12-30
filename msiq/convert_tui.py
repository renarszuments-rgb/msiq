"""Interactive / CLI audio -> MSIQ converter with v4-grade synthesis.

Usage:
  python3 convert_tui.py                       # curses TUI
  python3 convert_tui.py <file-or-folder> ...  # CLI batch conversion
    [--preset fast|standard|max] [--out DIR] [--workers N] [--overwrite]

Output defaults to the msiq folder itself (flat), so tui.py sees every converted song.
"""
import argparse, curses, os, queue, subprocess, sys, threading, time
from multiprocessing import Pool

import msiq_encode as me

PRESET_ORDER = ['fast', 'standard', 'max']


def worker(task):
    src, dst, preset, overwrite = task
    t0 = time.time()
    try:
        dst, n, secs = me.encode_file(src, dst, preset, overwrite)
        return dict(src=src, dst=dst, notes=n, secs=secs or (time.time() - t0), error=None)
    except Exception as e:
        return dict(src=src, dst=dst, notes=0, secs=time.time() - t0, error=str(e))


def build_tasks(paths, out_dir, overwrite):
    tasks = []
    target = out_dir or me.DEFAULT_OUT_DIR
    for p in paths:
        tasks.extend(me.discover(os.path.expanduser(p), target, overwrite))
    return tasks


def fmt_time(sec):
    if sec < 0 or sec > 1e7:
        return '--:--:--'
    sec = int(sec)
    return '%02d:%02d:%02d' % (sec // 3600, sec % 3600 // 60, sec % 60)


def fmt_name(path, maxlen=44):
    s = os.path.basename(path)
    return s if len(s) <= maxlen else s[:maxlen - 1] + '~'


def edit_line(scr, y, x, initial='', maxlen=200):
    """Simple inline line editor: printable chars, backspace, arrows, Ctrl+U, Enter, Esc."""
    curses.curs_set(1)
    buf = list(initial)
    pos = len(buf)
    while True:
        scr.move(y, x + pos)
        scr.clrtoeol()
        scr.addstr(y, x, ''.join(buf)[:maxlen])
        scr.move(y, x + pos)
        scr.refresh()
        ch = scr.getch()
        if ch in (10, 13):
            curses.curs_set(0)
            return ''.join(buf)
        if ch == 27:
            curses.curs_set(0)
            return None
        if ch in (8, 127):
            if pos > 0:
                del buf[pos - 1]
                pos -= 1
        elif ch == 21:  # Ctrl+U
            buf, pos = [], 0
        elif ch == curses.KEY_LEFT:
            pos = max(0, pos - 1)
        elif ch == curses.KEY_RIGHT:
            pos = min(len(buf), pos + 1)
        elif ch == curses.KEY_HOME:
            pos = 0
        elif ch == curses.KEY_END:
            pos = len(buf)
        elif 32 <= ch < 127:
            if len(buf) < maxlen:
                buf.insert(pos, chr(ch))
                pos += 1


def draw_setup(scr, state, status=''):
    scr.clear()
    h, w = scr.getmaxyx()
    scr.addstr(1, 2, 'MSIQ CONVERTER  -  v4-grade phase-coherent encoder', curses.A_BOLD)
    scr.addstr(2, 2, 'Enter a file or folder; each audio file becomes a matching .msiq file.')
    scr.addstr(3, 2, 'Presets: fast (quick) | standard (balanced) | max (v4 quality, slow)')
    scr.addstr(4, 2, 'Default output: the msiq folder itself (change Output dir to override).')
    rows = [
        ('Source path', state['path'], 'text'),
        ('Preset', state['preset'], 'choice'),
        ('Output dir', state['out'], 'text'),
        ('Workers', str(state['workers']), 'workers'),
        ('Overwrite', 'yes' if state['overwrite'] else 'no', 'bool'),
    ]
    for i, (label, val, kind) in enumerate(rows):
        y = 5 + i * 2
        mark = '|>-<|' if state['sel'] == i else '     '
        scr.addstr(y, 2, mark)
        scr.addstr(y, 8, label.ljust(14))
        if kind == 'choice':
            scr.addstr(y, 24, '< ' + val + ' >', curses.A_BOLD if state['sel'] == i else curses.A_NORMAL)
            scr.addstr(y, 24 + len(val) + 6, '(Left/Right to change)')
        elif kind == 'workers':
            scr.addstr(y, 24, '< ' + val + ' >', curses.A_BOLD if state['sel'] == i else curses.A_NORMAL)
            scr.addstr(y, 33, '(1-3 recommended)')
        elif kind == 'bool':
            scr.addstr(y, 24, '< ' + val + ' >', curses.A_BOLD if state['sel'] == i else curses.A_NORMAL)
        else:
            shown = val if val else '(empty - press Enter to type)'
            scr.addstr(y, 24, shown[:max(10, w - 28)],
                       curses.A_UNDERLINE if state['sel'] == i else curses.A_NORMAL)
    y0 = 5 + len(rows) * 2
    scr.addstr(y0, 8, '[ START CONVERSION ]', curses.A_REVERSE if state['sel'] == len(rows) else curses.A_NORMAL)
    scr.addstr(y0 + 2, 8, 'Up/Down select, Left/Right change, Enter edit/start, q quit')
    if status:
        scr.addstr(y0 + 4, 8, status[:w - 10], curses.A_BOLD)
    scr.refresh()


def setup_screen(scr, default_path=''):
    state = dict(path=default_path, preset='standard', out=me.DEFAULT_OUT_DIR,
                 workers=2, overwrite=False, sel=0)
    while True:
        draw_setup(scr, state)
        ch = scr.getch()
        nfields = 6
        if ch == ord('q'):
            return None
        if ch == curses.KEY_UP:
            state['sel'] = (state['sel'] - 1) % nfields
        elif ch == curses.KEY_DOWN:
            state['sel'] = (state['sel'] + 1) % nfields
        elif ch in (curses.KEY_LEFT, curses.KEY_RIGHT):
            d = 1 if ch == curses.KEY_RIGHT else -1
            if state['sel'] == 1:
                i = PRESET_ORDER.index(state['preset'])
                state['preset'] = PRESET_ORDER[(i + d) % len(PRESET_ORDER)]
            elif state['sel'] == 3:
                state['workers'] = max(1, min(8, state['workers'] + d))
            elif state['sel'] == 4:
                state['overwrite'] = not state['overwrite']
        elif ch in (10, 13):
            s = state['sel']
            if s == 0:
                val = edit_line(scr, 5, 24, state['path'])
                if val is not None:
                    state['path'] = os.path.expanduser(val.strip())
            elif s == 2:
                val = edit_line(scr, 9, 24, state['out'])
                if val is not None:
                    state['out'] = os.path.expanduser(val.strip())
            elif s == 5:
                if not state['path']:
                    draw_setup(scr, state, 'Please enter a source file or folder first.')
                    continue
                return state


def put(scr, y, x, text, attr=0):
    h, w = scr.getmaxyx()
    if 0 <= y < h - 1 and 0 <= x < w - 1:
        scr.addstr(y, x, text[:max(0, w - x - 1)], attr)


def available_mb():
    try:
        with open('/proc/meminfo') as fh:
            for line in fh:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return 1024.0


def probe_seconds(path):
    try:
        out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
                                       'format=duration', '-of', 'default=nw=1:nk=1', path],
                                      stderr=subprocess.DEVNULL, timeout=10)
        return float(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def safe_workers(tasks, requested, preset):
    """Cap parallel workers so long audio files cannot exhaust RAM."""
    mb_per_min = {'fast': 15.0, 'standard': 28.0, 'max': 48.0}[preset]
    longest_min = 0.0
    for src, _ in tasks:
        longest_min = max(longest_min, probe_seconds(src) / 60.0)
    peak_job_mb = 120.0 + mb_per_min * longest_min
    cap = max(1, int((available_mb() * 0.7) / peak_job_mb))
    return max(1, min(requested, cap)), cap


def draw_progress(scr, tasks, results, t_start, log, done_flag, cancelled=False,
                  workers=1, note=''):
    scr.clear()
    h, w = scr.getmaxyx()
    put(scr, 1, 2, 'MSIQ CONVERSION', curses.A_BOLD)
    put(scr, 2, 2, f"files={len(tasks)}  done={len(results)}  "
                   f"skipped={sum(1 for r in results if r['notes'] < 0)}  "
                   f"failed={sum(1 for r in results if r['error'])}  "
                   f"workers={workers}  elapsed={fmt_time(time.time() - t_start)}")
    width = min(max(10, w - 6), 60)
    frac = len(results) / max(1, len(tasks))
    bar = int(width * frac)
    put(scr, 4, 2, '[' + '#' * bar + '-' * (width - bar) + f'] {int(frac * 100)}%')
    if not done_flag and not cancelled:
        if results:
            avg = (time.time() - t_start) / len(results)
            msg = f"ETA {fmt_time(avg * (len(tasks) - len(results)))}"
        else:
            msg = 'ETA calculating...'
        put(scr, 5, 2, msg + f'  |  {note}')
    elif done_flag:
        put(scr, 5, 2, 'FINISHED' + (' (cancelled)' if cancelled else ''), curses.A_BOLD)
    put(scr, 7, 2, 'Recent:')
    for i, line in enumerate(log[-max(1, h - 10):]):
        put(scr, 8 + i, 2, line)
    put(scr, h - 2, 2, 'q = cancel / quit' if not done_flag else 'q = quit', curses.A_REVERSE)
    scr.refresh()


def run_tui(scr, state):
    scr.timeout(150)
    curses.curs_set(0)
    try:
        tasks = build_tasks([state['path']], state['out'] or None, state['overwrite'])
    except OSError as e:
        draw_setup(scr, state, f'Cannot read path: {e}')
        scr.getch()
        return
    if not tasks:
        draw_setup(scr, state, 'No audio files to convert (all targets already exist).')
        scr.getch()
        return
    workers, cap = safe_workers(tasks, state['workers'], state['preset'])
    scr.clear()
    put(scr, 2, 2, f"Found {len(tasks)} files. Starting {workers} worker(s) "
                   f"(preset={state['preset']}, memory cap={cap})...")
    put(scr, 3, 2, 'Press q to cancel at any time.')
    scr.refresh()

    t_start = time.time()
    results, log = [], []
    active = {s for s, _ in tasks}  # pending sources
    done_flag = cancelled = False
    q = queue.Queue()

    def feed():
        try:
            for r in pool.imap_unordered(worker,
                                         [(s, d, state['preset'], state['overwrite']) for s, d in tasks]):
                q.put(r)
        finally:
            q.put(None)

    pool = Pool(processes=workers)
    feeder = threading.Thread(target=feed, daemon=True)
    feeder.start()
    try:
        while True:
            try:
                r = q.get_nowait()
            except queue.Empty:
                r = 'wait'
            if r is None:
                done_flag = True
                break
            if r != 'wait':
                active.discard(r['src'])
                results.append(r)
                if r['error']:
                    log.append(f"ERR  {fmt_name(r['src'])} : {r['error'][:90]}")
                elif r['notes'] < 0:
                    log.append(f"SKIP {fmt_name(r['src'])}")
                else:
                    log.append(f"OK   {fmt_name(r['src'])} -> {fmt_name(r['dst'])}  "
                               f"{r['notes']} notes  {r['secs']:.0f}s")
            ch = scr.getch()
            if ch == ord('q'):
                cancelled = True
                break
            note = ('pending: ' + ', '.join(fmt_name(s, 22) for s in list(sorted(active))[:2])) if active else ''
            draw_progress(scr, tasks, results, t_start, log, False, False, workers, note)
        if cancelled or not done_flag:
            pool.terminate()
        else:
            feeder.join(timeout=10.0)
            pool.close()
        try:
            pool.join()
        except ValueError:
            pool.terminate()
            pool.join()
        if cancelled or not done_flag:
            done_dst = {r['dst'] for r in results}
            for _, dst in tasks:
                if dst not in done_dst:
                    try:
                        os.unlink(dst + '.part')
                    except OSError:
                        pass
    except Exception:
        pool.terminate()
        pool.join()
        raise
    finally:
        draw_progress(scr, tasks, results, t_start, log, True, cancelled, workers)
        while True:
            ch = scr.getch()
            if ch in (ord('q'), 27, 10, 13):
                break


def run_cli(paths, preset, out_dir, workers, overwrite):
    tasks = build_tasks(paths, out_dir, overwrite)
    print(f'Found {len(tasks)} files to convert (preset={preset}, workers={workers}, '
          f'output={out_dir or me.DEFAULT_OUT_DIR})', flush=True)
    if not tasks:
        return
    t_start = time.time()
    ok = skipped = failed = 0
    with Pool(processes=workers) as pool:
        for i, r in enumerate(pool.imap_unordered(worker,
                              [(s, d, preset, overwrite) for s, d in tasks]), 1):
            if r['error']:
                failed += 1
                print(f"[{i}/{len(tasks)}] ERR  {r['src']}: {r['error']}", flush=True)
            elif r['notes'] < 0:
                skipped += 1
            else:
                ok += 1
                print(f"[{i}/{len(tasks)}] OK   {fmt_name(r['src'])} -> {r['dst']} "
                      f"({r['notes']} notes, {r['secs']:.0f}s)", flush=True)
    print(f'Done: {ok} converted, {skipped} skipped, {failed} failed, '
          f'elapsed {fmt_time(time.time() - t_start)}', flush=True)


def main():
    ap = argparse.ArgumentParser(description='Convert audio files/folders to MSIQ.')
    ap.add_argument('paths', nargs='*', help='audio file(s) or folder(s)')
    ap.add_argument('--preset', choices=PRESET_ORDER, default='standard')
    ap.add_argument('--out', default=None,
                    help='output directory (default: the msiq folder containing this script)')
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--overwrite', action='store_true')
    args = ap.parse_args()
    if args.paths:
        run_cli(args.paths, args.preset, os.path.expanduser(args.out) if args.out else None,
                max(1, args.workers), args.overwrite)
    else:
        curses.wrapper(lambda scr: (lambda st: run_tui(scr, st) if st else None)(setup_screen(scr)))


if __name__ == '__main__':
    main()
