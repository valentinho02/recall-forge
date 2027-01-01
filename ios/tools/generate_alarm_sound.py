"""Regenerate the original bundled siren (requires ffmpeg for CAF conversion)."""
import math
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
target = Path(__file__).resolve().parents[1] / "RecallForge" / "RecallForgeAlarm.caf"
rate = 22050
duration = 6.3
with tempfile.TemporaryDirectory() as tmp:
    source = Path(tmp) / "alarm.wav"
    phase = 0.0
    samples = []
    for i in range(round(rate * duration)):
        t = i / rate
        pos = t % 1.05
        pulse = min(2, int(pos / .34))
        local = pos - .34 * pulse
        hi, lo = (1450, 850) if pulse == 1 else (850, 1450)
        freq = hi + (lo - hi) * min(local / .245, 1.0)
        phase += 2 * math.pi * freq / rate
        envelope = max(0.0, min(1.0, local / .015, (.255 - local) / .020))
        # Odd harmonics give the sound presence without clipping, with a
        # controlled attack and a comfortable digital headroom.
        value = envelope * .80 * (math.sin(phase) + .28 * math.sin(3 * phase) + .12 * math.sin(5 * phase)) / 1.4
        samples.append(value)
    scale = .74 / max(map(abs, samples))
    raw = b"".join(struct.pack("<h", round(v * scale * 32767)) for v in samples)
    with wave.open(str(source), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate); f.writeframes(raw)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
                    "-c:a", "adpcm_ima_qt", str(target)], check=True)
print(target)
