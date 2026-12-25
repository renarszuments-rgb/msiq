import subprocess, sys, wave
import numpy as np

subprocess.run(["ffmpeg","-y","-v","error","-i",sys.argv[1],"-ac","1","-ar","22050","temp.wav"], check=True)
w = wave.open("temp.wav")
rate = w.getframerate()
data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float)

win = int(rate * 0.1)  # 50ms
notes = []
for i in range(0, len(data) - win, win):
    chunk = data[i:i+win]
    rms = np.sqrt(np.mean(chunk**2))
    vol = min(100, int(rms / 80))
    if rms < 150:
        freq = 0
    else:
        spec = np.abs(np.fft.rfft(chunk * np.hanning(win)))
        freqs = np.fft.rfftfreq(win, 1/rate)
        spec[(freqs < 50) | (freqs > 2000)] = 0
        freq = freqs[np.argmax(spec)]
        # snap to nearest musical note
        midi = round(69 + 12 * np.log2(freq / 440))
        freq = round(440 * 2 ** ((midi - 69) / 12))
    start = int(i * 1000 / rate)
    if notes and notes[-1][2] == freq:
        notes[-1][1] += 100
    else:
        notes.append([start, 100, int(freq), vol])

with open(sys.argv[2], "w") as f:
    for s, d, fr, v  in notes:
        if fr > 0:
            f.write(f"{s} {d} {fr} {v}\n")
print(f"wrote {sys.argv[2]}")
