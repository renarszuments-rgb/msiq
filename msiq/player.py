import math, struct, wave, sys

notes = []
for line in open (sys.argv[1]):
    start, duration, freq=map(int, line.split())
    notes.append((start, duration, freq))

sample_rate = 44100
total_ms = max(s + d for s, d, f in notes)
samples = [0.0] * int(sample_rate * total_ms / 1000)

for start, duration, freq in notes:
    start_i = int(sample_rate * start / 1000)
    count = int(sample_rate * duration / 1000)
    for i in range(count):
        t = i / sample_rate
        samples[start_i + i] += 0.5 * math.sin(2 * math.pi * freq * t)

with wave.open("out.wav", "w") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(sample_rate)
    for s in samples:
        w.writeframes(struct.pack("<h", int(s * 32767)))

print ("wrote out.wav")



