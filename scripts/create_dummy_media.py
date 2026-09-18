"""
scripts/create_dummy_media.py

Create deterministic media files for stub providers.

The synthetic voice fixture is generated with the Python standard library
and is intentionally non-human. FFmpeg is required only for the silent WAV
and black-video fixtures.
"""

import math
import struct
import subprocess
import wave
from pathlib import Path


def create_silent_wav(output_path: Path, duration: int = 5):
    """Create a silent WAV file using ffmpeg."""
    cmd = [
        "ffmpeg",
        "-f", "lavfi",
        "-i", "anullsrc=r=44100:cl=mono",
        "-t", str(duration),
        "-acodec", "pcm_s16le",
        str(output_path),
        "-y",  # Overwrite existing file
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    print(f"Created silent WAV: {output_path}")


def create_synthetic_voice_wav(output_path: Path, duration: int = 5) -> None:
    """Create audible, speech-like test audio without recording a person.

    A deterministic series of voiced syllable envelopes combines a changing
    fundamental with two simple formants. It is deliberately synthetic: the
    fixture is only meant to exercise media validation and muxing offline.
    """
    sample_rate = 22_050
    syllables = [
        (0.10, 0.70, 118.0, 620.0, 1_120.0),
        (0.85, 1.45, 142.0, 760.0, 1_360.0),
        (1.60, 2.25, 126.0, 540.0, 1_020.0),
        (2.45, 3.05, 154.0, 820.0, 1_480.0),
        (3.20, 3.85, 132.0, 680.0, 1_240.0),
        (4.00, 4.75, 146.0, 740.0, 1_410.0),
    ]
    frames = bytearray()
    total_samples = sample_rate * duration

    for index in range(total_samples):
        t = index / sample_rate
        sample = 0.0
        for start, end, fundamental, formant_1, formant_2 in syllables:
            if not start <= t < end:
                continue
            local_t = t - start
            syllable_duration = end - start
            attack = min(1.0, local_t / 0.04)
            release = min(1.0, (syllable_duration - local_t) / 0.08)
            envelope = max(0.0, min(attack, release))
            pitch = fundamental * (1.0 + 0.035 * math.sin(2.0 * math.pi * 2.2 * local_t))
            voiced = (
                0.55 * math.sin(2.0 * math.pi * pitch * local_t)
                + 0.20 * math.sin(2.0 * math.pi * 2.0 * pitch * local_t)
                + 0.12 * math.sin(2.0 * math.pi * formant_1 * local_t)
                + 0.08 * math.sin(2.0 * math.pi * formant_2 * local_t)
            )
            sample = 0.38 * envelope * voiced
            break
        pcm_value = max(-32_767, min(32_767, int(sample * 32_767)))
        frames.extend(struct.pack("<h", pcm_value))

    with wave.open(str(output_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(frames)
    print(f"Created test-only synthetic voice WAV: {output_path}")


def create_black_mp4(output_path: Path, duration: int = 5):
    """Create a black screen MP4 file using ffmpeg."""
    cmd = [
        "ffmpeg",
        "-f", "lavfi",
        "-i", f"color=c=black:s=1920x1080:d={duration}:r=30",
        "-c:v", "libx264",
        "-t", str(duration),
        "-pix_fmt", "yuv420p",
        str(output_path),
        "-y",  # Overwrite existing file
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    print(f"Created black MP4: {output_path}")


def main():
    """Create all dummy media files."""
    # Ensure fixtures directory exists
    fixtures_dir = Path(__file__).parent.parent / "fixtures" / "stubs"
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    # Create silent WAV
    wav_path = fixtures_dir / "silent_5s.wav"
    if not wav_path.exists():
        create_silent_wav(wav_path, duration=5)
    else:
        print(f"WAV already exists: {wav_path}")

    synthetic_voice_path = fixtures_dir / "synthetic_voice_test_5s.wav"
    create_synthetic_voice_wav(synthetic_voice_path, duration=5)

    # Create black MP4
    mp4_path = fixtures_dir / "black_5s.mp4"
    if not mp4_path.exists():
        create_black_mp4(mp4_path, duration=5)
    else:
        print(f"MP4 already exists: {mp4_path}")

    print("\nDummy media files created successfully!")
    print(f"  - {wav_path} ({wav_path.stat().st_size} bytes)")
    print(f"  - {synthetic_voice_path} ({synthetic_voice_path.stat().st_size} bytes, test-only)")
    print(f"  - {mp4_path} ({mp4_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
