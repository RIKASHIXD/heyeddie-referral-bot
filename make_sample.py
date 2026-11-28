"""Generate the short spoken WAV used for Eddie's first import."""

from __future__ import annotations

import os
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "assets" / "sample_speech.wav"

TEXT = (
    "This is a short test recording for Eddie AI. The speaker is describing a simple "
    "interview clip so the transcription pipeline has real speech to work with. "
) * 6


def generate_windows_sapi(out: Path) -> bool:
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.SetOutputToWaveFile($env:EDDIE_SAMPLE_OUT); "
        "$s.Speak($env:EDDIE_SAMPLE_TEXT); "
        "$s.Dispose()"
    )
    env = os.environ.copy()
    env["EDDIE_SAMPLE_OUT"] = str(out)
    env["EDDIE_SAMPLE_TEXT"] = TEXT
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and out.exists() and out.stat().st_size > 10000


def generate_pyttsx3(out: Path) -> bool:
    try:
        import pyttsx3  # type: ignore
    except ImportError:
        return False
    try:
        engine = pyttsx3.init()
        engine.save_to_file(TEXT, str(out))
        engine.runAndWait()
    except Exception:
        return False
    return out.exists() and out.stat().st_size > 10000


def generate_espeak(out: Path) -> bool:
    try:
        result = subprocess.run(
            ["espeak", "-w", str(out), TEXT],
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and out.exists() and out.stat().st_size > 10000


def describe(out: Path) -> None:
    with wave.open(str(out), "rb") as wav:
        seconds = wav.getnframes() / wav.getframerate()
        print(f"wrote {out} ({out.stat().st_size} bytes, {seconds:.1f}s)")


def main() -> None:
    out = OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.stat().st_size > 10000:
        describe(out)
        print("sample already present; delete it to regenerate")
        return

    for generator in (generate_windows_sapi, generate_pyttsx3, generate_espeak):
        if generator(out):
            describe(out)
            return

    print(
        "no text-to-speech engine found. install pyttsx3 (pip install pyttsx3) "
        "or run this on Windows where System.Speech is built in.",
        file=sys.stderr,
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
