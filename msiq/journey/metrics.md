# Fidelity progression — `109.Pump It.mp3` (213.09 s)

Measured by rendering each `.msiq` through the exact `tui.py` sine mixer and
comparing to the decoded MP3 (22050 Hz mono).

| Version | Notes | Spectral cosine ↑ | Log-spectral MSE ↓ | Waveform corr ↑ | Envelope corr ↑ | RMS ratio |
|---|---:|---:|---:|---:|---:|---:|
| `pump_it.msiq` | 4,729 | 0.647 | 22.28 | 0.040 | 0.670 | 0.985 |
| `pump_it_daw.msiq` | 54,300 | 0.679 | 12.72 | 0.012 | 0.590 | 0.992 |
| `pump_it_daw_v2.msiq` | 95,850 | 0.869 | 6.18 | 0.798 | 0.887 | 0.996 |
| `pump_it_daw_v3.msiq` | 134,237 | 0.918 | 5.16 | 0.887 | 0.977 | 1.000 |
| `pump_it_daw_v4.msiq` | 315,209 | **0.952** | **3.07** | **0.943** | **0.990** | 1.002 |

3–8 kHz energy ratio: 8.76 (daW) -> 10.16 (v2) -> 3.97 (v3) -> 2.57 (v4).
v4: 196.6 kbps raw ASCII, 63.5 kbps gzipped; all 5 bands within 1.16x of source.

## The `.msiq` format (decoder-defined spec)

- 4 integer columns per line: `start_ms duration_ms freq_hz volume` (3-column lines default vol=100)
- Sample rate 22050 Hz implicit; amplitude quantum `0.003` per vol unit; ±1 clipping
- Decoder law: `0.3 * (vol/100) * sin(2*pi*freq*i/22050)` summed over notes from `start_ms`
- No phase field: phase is encoded implicitly by `start_ms` relative to `freq_hz`
- Integer ms / Hz / vol quantization; phase-coherent onset alignment is the key trick

## Key techniques that produced v4 quality

1. Exact renderer basis (22050-entry sine table; bit-exact C mixer, 25x faster than Python).
2. Band-balanced FFT peak candidates (6 bands, 45–10500 Hz), ±1/±2 Hz offsets, avoid multiples of 1000 Hz.
3. Phase-coherent onset search: 0–16 ms backshift maximizing correlation with residual.
4. 4 staged passes: 100 ms tonal -> 60 ms mid residual -> 30 ms high-band/hi-hats (per-band thresholds) -> 30 ms full-band transients.
5. Damped least-squares amplitude refinement + gentle pruning + global RMS calibration.
