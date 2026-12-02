#!/usr/bin/env python3
"""Original, deterministic soft camera-mechanism audio; no external samples.
soft_shutter() returns calibrated dual-mono float32 audio.
Use once per selected photo arrival; reduce under speech and omit quiet memories.
"""
import numpy as np
from scipy import signal

SR = 48000
VARIANTS = {
    "spring": {"duration": .198, "peak_dbfs": -20., "seed": 1202,
               "strokes": [[.003, 1., .0018, .011, 320., 2850.],
                           [.061, .72, .0025, .017, 390., 2450.]],
               "body": .13},
    "leaf": {"duration": .158, "peak_dbfs": -21.5, "seed": 1203,
             "strokes": [[.003, 1., .0016, .0075, 470., 3000.],
                         [.044, .60, .0022, .011, 520., 2650.]],
             "body": .065},
}


def soft_shutter(sr=SR, variant="spring", peak_dbfs=None):
    """Two unequal rounded contacts with tiny damped casing vibrations.

    No long air envelope, sub-bass thump, pure pitched UI tone, or sharp
    full-band impulse. Mono-compatible; adjust gain only at the mix event.
    """
    p = VARIANTS[variant]
    rng = np.random.default_rng(p["seed"])
    x = np.zeros(round(p["duration"] * sr), dtype=np.float64)
    for t0, gain, attack, decay, hp, lp in p["strokes"]:
        i = round(t0 * sr)
        t = np.arange(len(x) - i) / sr
        noise = signal.sosfilt(signal.butter(2, [hp, lp], btype="bandpass", fs=sr, output="sos"), rng.standard_normal(len(t)))
        envelope = (1. - np.exp(-t / attack)) ** 2 * np.exp(-t / decay)
        x[i:] += gain * envelope * noise
        # Small inharmonic modes add a mechanism, rather than a tuned click.
        for freq, weight, damping in [(471., 1., .009), (863., .62, .006), (1537., .24, .004)]:
            body_env = (1. - np.exp(-t / .0015)) * np.exp(-t / damping)
            x[i:] += gain * p["body"] * weight * body_env * np.sin(2. * np.pi * freq * t)
    x = signal.sosfilt(signal.butter(2, 180., btype="highpass", fs=sr, output="sos"), x)
    x = signal.sosfilt(signal.butter(2, 3300., btype="lowpass", fs=sr, output="sos"), x)
    edge = max(2, round(.002 * sr))
    x[:edge] *= np.sin(np.linspace(0., np.pi / 2., edge)) ** 2
    x[-edge:] *= np.cos(np.linspace(0., np.pi / 2., edge)) ** 2
    level = p["peak_dbfs"] if peak_dbfs is None else peak_dbfs
    x *= 10. ** (level / 20.) / max(1e-12, np.max(np.abs(x)))
    return np.repeat(x.astype(np.float32)[:, None], 2, axis=1)

