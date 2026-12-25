import subprocess, sys, wave
import numpy as np

subprocess.run(["ffmpeg","-y","-v","error","-i",sys.argv[1],"-ac","1","-ar","22050","temp.wav"], check=True)
w = wave.open("temp.wav")
rate = w.getframerate()
data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float)
win = int(rate * 0.1)
active = {}  # freq -> [start, vol]
done = []

def close(freq, end):
    start, vol = active.pop(freq)
    done.append([start, end - start, freq, vol])

for i in range(0, len(data) - win, win):
    chunk = data[i:i+win]
    start = int(i * 1000 / rate)
    rms = np.sqrt(np.mean(chunk**2))
    vol = min(100, int(rms / 80))
    found = []
    if rms >= 100:
        spec = np.abs(np.fft.rfft(chunk * np.hanning(win)))
        freqs = np.fft.rfftfreq(win, 1/rate)
        spec[(freqs < 50) | (freqs > 2000)] = 0
        first_mag = None
        for _ in range(4):
            idx = np.argmax(spec)
            if first_mag is None: first_mag = spec[idx]
            if spec[idx] < first_mag * 0.35: break
            midi = round(69 + 12 * np.log2(freqs[idx] / 440))
            freq = round(440 * 2 ** ((midi - 69) / 12))
            found.append((freq, max(10, int(vol * spec[idx] / first_mag))))
            # erase this note + its harmonics
            for m in [midi, midi+12, midi+19, midi+24]:
                f = 440 * 2 ** ((m - 69) / 12)
                spec[(freqs > f*0.94) & (freqs < f*1.06)] = 0
    found_freqs = [f for f, v in found]
    for freq in list(active):
        if freq not in [f for f, v in found]:
            close(freq, start)
    for freq, v in found:
        if freq not in active:
            active[freq] = [start, v]

end = int(len(data) * 1000 / rate)
for freq in list(active): close(freq, end)
done.sort()
with open(sys.argv[2], "w") as f:
    for s, d, fr, v in done:
        if d >= 100:
            f.write(f"{s} {d} {fr} {v}\n")
print("created", sys.argv[2])
