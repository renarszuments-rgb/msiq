import curses, glob, math, struct, subprocess, time, wave
import numpy as np

def render(path):
    notes = []
    for line in open(path):
        p = line.split()
        if len(p) == 3:p.append("100")
        if len(p) == 4:
           notes.append(tuple(map(int, p)))
    total = max((s + d for s, d, f, v in notes), default=0)
    rate = 22050
    frames = np.zeros(int(total * rate / 1000), dtype=np.float64)
    for start, dur, freq, vol in notes:
        pos = int(start * rate / 1000)
        count = min(int(dur * rate / 1000), len(frames) - pos)
        if count > 0 and freq > 0 and vol > 0:
            i = np.arange(count)
            frames[pos:pos + count] += 0.3 * (vol / 100) * np.sin(2 * math.pi * freq * i / rate)
    samples = np.clip(frames, -1, 1)
    with wave.open("out.wav", "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((samples * 32767).astype("<i2").tobytes())
    return notes, total

def main(scr):
    curses.curs_set(0)
    files = sorted(glob.glob("*.msiq"))
    sel = 0
    while True:
        scr.clear()
        scr.addstr(0, 0, "MSIQ TEST PROTOFORMAT PLAYER  (arrows, Enter=play, q=quit)")
        for i, f in enumerate(files):
            scr.addstr(i + 2, 2, ("|>-<|" if i == sel else " ") + f)
        scr.refresh()
        key = scr.getch()
        if key == ord("q"):
            break
        if key == curses.KEY_UP:
            sel = max(0, sel - 1)
        if key == curses.KEY_DOWN:
            sel = min(len(files) - 1, sel + 1)
        if key in (10, 13) and files:
            notes, total = render(files[sel])
            subprocess.Popen(["pw-play", "out.wav"])
            t0 = time.time()
            while time.time() - t0 < total / 1000:
                done = int(30 * (time.time() - t0) * 1000 / total)
                scr.addstr(len(files) + 3, 2, f"Playing {files[sel]}  {len(notes)} notes")
                scr.addstr(len(files) + 4, 2, "[" + "#" * done + "-" * (30 - done) + "]")
                scr.refresh()
                time.sleep(0.05)

if __name__ == "__main__":
    curses.wrapper(main)
