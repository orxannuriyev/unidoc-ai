"""Procedural score + SFX for the UniDocAI pitch (165 s, 48 kHz stereo). Deterministic (seeded).
Music supports a live speaker: soft pads, low energy, no melody competing with speech."""
import numpy as np, wave, sys
SR = 48000; DUR = 165.0; N = int(SR * DUR)
rng = np.random.default_rng(20261202)
t = np.arange(N) / SR
L = np.zeros(N); R = np.zeros(N)

def note(m): return 440.0 * 2 ** ((m - 69) / 12)
def env_adsr(n, a, r):
    e = np.ones(n); ai = int(a * SR); ri = int(r * SR)
    if ai: e[:ai] = np.linspace(0, 1, ai) ** 2
    if ri: e[-ri:] *= np.linspace(1, 0, ri) ** 1.5
    return e
def lp(x, fc):
    a = np.exp(-2 * np.pi * fc / SR); y = np.empty_like(x); s = 0.0
    for i in range(len(x)): s = (1 - a) * x[i] + a * s; y[i] = s
    return y
def lp_fast(x, fc, passes=2):
    # cheap smoothing via cumulative moving average (vectorised) approximating a low-pass
    w = max(1, int(SR / fc / 2))
    for _ in range(passes):
        c = np.cumsum(np.insert(x, 0, 0.0)); x = (c[w:] - c[:-w]) / w; x = np.concatenate([x, np.zeros(w - 1)])
    return x
def add(sig, start, gain=1.0, pan=0.0):
    i = int(start * SR); j = min(N, i + len(sig)); s = sig[: j - i] * gain
    L[i:j] += s * np.sqrt((1 - pan) / 2) * 1.414; R[i:j] += s * np.sqrt((1 + pan) / 2) * 1.414

def pad(chord, start, dur, gain, bright=0.25):
    n = int(dur * SR); tt = np.arange(n) / SR; sig = np.zeros(n)
    for k, m in enumerate(chord):
        f = note(m)
        for d in (-0.06, 0.0, 0.07):
            ff = f * 2 ** (d / 12)
            sig += np.sin(2 * np.pi * ff * tt + k) + bright * np.sin(2 * np.pi * 2 * ff * tt) * 0.5 + bright * 0.25 * np.sin(2 * np.pi * 3 * ff * tt)
    sig /= (len(chord) * 3)
    sig *= env_adsr(n, min(1.8, dur * 0.4), min(2.2, dur * 0.45))
    add(sig, start, gain, -0.15); add(sig * 0.9, start + 0.013, gain, 0.15)

def bass(m, start, dur, gain):
    n = int(dur * SR); tt = np.arange(n) / SR
    sig = np.sin(2 * np.pi * note(m) * tt) + 0.2 * np.sin(2 * np.pi * 2 * note(m) * tt)
    add(sig * env_adsr(n, 0.4, 0.8), start, gain)

def pulse(start, end, period, m, gain):
    x = start
    while x < end:
        n = int(0.5 * SR); tt = np.arange(n) / SR
        f = note(m) * (1 + 0.6 * np.exp(-tt * 30))
        s = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 9)
        add(s, x, gain); x += period

def pluck(m, start, gain, pan=0.0):
    n = int(1.2 * SR); tt = np.arange(n) / SR
    s = (np.sin(2 * np.pi * note(m) * tt) + 0.3 * np.sin(2 * np.pi * 2 * note(m) * tt)) * np.exp(-tt * 4.5)
    s *= env_adsr(n, 0.004, 0.2); add(s, start, gain, pan)

def noise(n): return rng.standard_normal(n)
def whoosh(start, dur=0.7, gain=0.18, up=True):
    n = int(dur * SR); x = noise(n); tt = np.linspace(0, 1, n)
    shape = np.sin(np.pi * tt) ** 2 if up else np.exp(-tt * 4)
    lo = lp_fast(x, 1800); hi = x - lp_fast(x, 400)
    s = (0.6 * lo + 0.4 * lp_fast(hi, 5000)) * shape
    add(s / (np.abs(s).max() + 1e-9), start - dur * 0.6, gain, 0.2 if up else -0.2)
def tick(start, gain=0.05, f=2400):
    n = int(0.03 * SR); tt = np.arange(n) / SR
    s = np.sin(2 * np.pi * f * tt) * np.exp(-tt * 260) + 0.4 * noise(n) * np.exp(-tt * 400)
    add(s, start, gain)
def click(start, gain=0.16):
    n = int(0.05 * SR); tt = np.arange(n) / SR
    s = (np.sin(2 * np.pi * 1800 * tt) * 0.6 + np.sin(2 * np.pi * 900 * tt)) * np.exp(-tt * 140)
    add(s, start, gain)
def impact(start, gain=0.5):
    n = int(2.5 * SR); tt = np.arange(n) / SR
    f = 55 * (1 + 1.5 * np.exp(-tt * 18))
    s = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-tt * 2.2)
    s += 0.25 * lp_fast(noise(n), 900) * np.exp(-tt * 6)
    add(s, start, gain)
def riser(end, dur=2.5, gain=0.12):
    n = int(dur * SR); tt = np.linspace(0, 1, n); x = noise(n)
    s = (x - lp_fast(x, 300)) * tt ** 2.5
    s = lp_fast(s, 3000)
    add(s / (np.abs(s).max() + 1e-9), end - dur, gain)

# ---- harmony plan (bar = 4 beats @ 84 bpm = 2.857 s)
BAR = 60 / 84 * 4
Am = [57, 60, 64]; F = [53, 57, 60]; C = [48, 55, 64]; G = [50, 55, 59]; Dm = [50, 53, 57]; Em = [52, 55, 59]
# S1 hook 0-13: dark drone + heartbeat pulse
pad([45, 52, 57], 0, 13.4, 0.20, bright=0.1)
pulse(1.0, 12.6, 60 / 84 * 2, 33, 0.20)
impact(0.95, 0.55)
riser(13.0, 2.6, 0.10)
# S2 problem 13-36: minor, restrained
x = 13.0; seq = [Am, F, Am, Em]
i = 0
while x < 36.0:
    ch = seq[i % 4]; pad(ch, x, BAR * 2 + 0.6, 0.17, 0.15); bass(ch[0] - 12, x, BAR * 2, 0.10); x += BAR * 2; i += 1
for k in range(int((36 - 13.5) / (60 / 84))): tick(13.5 + k * 60 / 84, 0.018, 3200)
# S3 solution 36-48: lift to major
x = 36.0; seq = [C, G, Am, F]; i = 0
while x < 48.0:
    ch = seq[i % 4]; pad(ch, x, BAR + 0.8, 0.18, 0.3); bass(ch[0] - 12, x, BAR, 0.10)
    for b in range(4): pluck(ch[b % 3] + 12, x + b * BAR / 4, 0.045, -0.3 + 0.2 * b)
    x += BAR; i += 1
# S4-S6 demo/tech/proof 48-150: steady, light, supportive
x = 48.0; seq = [C, Am, F, G]; i = 0
while x < 150.0:
    ch = seq[i % 4]; pad(ch, x, BAR + 0.8, 0.15, 0.25); bass(ch[0] - 12, x, BAR, 0.08)
    for b in range(8):
        if b % 2 == 0 or x > 106: pluck(ch[(b * 2) % 3] + 24, x + b * BAR / 8, 0.022 if x < 106 else 0.026, 0.4 * np.sin(b))
    x += BAR; i += 1
# S7 close 150-165: resolve, bigger chord, final impact on the mark (157.7)
pad(F, 150, BAR * 2 + 0.5, 0.17, 0.3); pad(G, 150 + BAR * 2, 157.7 - (150 + BAR * 2) + 0.3, 0.17, 0.3)
riser(157.7, 2.4, 0.11)
impact(157.7, 0.45)
pad([48, 55, 60, 64, 67], 157.7, 7.3, 0.24, 0.35); bass(36, 157.7, 7.3, 0.12)
for b, m in enumerate([72, 76, 79, 84]): pluck(m, 157.9 + b * 0.18, 0.05, -0.3 + 0.2 * b)

# ---- SFX on visible actions
for c in [13, 36, 48, 106, 129, 150]: whoosh(c, 0.8, 0.16)
for c in [25.2, 117.6, 157.3]: whoosh(c, 0.6, 0.10, up=False)   # in-scene swaps (s2 cards, s5 table, s7 close)
for k in range(5): tick(9.3 + k * 0.12, 0.05, 1600)                  # file chips land
for k in range(28): tick(48.47 + k * 0.085 + 0.004 * ((k * 7) % 5), 0.03, 2600)  # typing
for c in [52.9, 68.24, 71.6, 85.7]: click(c, 0.14)                    # cursor clicks in demo
for k in range(3): tick(43.2 + k * 0.18, 0.04, 1500)                   # Sual/Cavab/Sübut pills

mix = np.stack([L, R], axis=1)
# gentle master: fade in/out, soft clip
mix[: int(0.05 * SR)] *= np.linspace(0, 1, int(0.05 * SR))[:, None]
mix[-int(1.5 * SR):] *= np.linspace(1, 0, int(1.5 * SR))[:, None] ** 1.5
mix = np.tanh(mix * 1.2) / 1.2
mix /= np.abs(mix).max() / 0.8
out = (mix * 32767).astype(np.int16)
with wave.open(sys.argv[1], "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR); w.writeframes(out.tobytes())
print("ok", out.shape)
