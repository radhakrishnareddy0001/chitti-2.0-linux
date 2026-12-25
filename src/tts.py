#!/usr/bin/env python3
import os
import threading
from pathlib import Path

import soundfile as sf
from kokoro_onnx import Kokoro

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
MODELS_DIR = Path(
    os.environ.get("NAVYA_MODELS_DIR", str(Path.home() / ".local" / "share" / "navya" / "models"))
)
STATE_DIR = Path.home() / ".local" / "state" / "navya"
WAKE_IDX_FILE = STATE_DIR / "wake_index"

MODEL_PATH = MODELS_DIR / "kokoro-v1.0.fp16.onnx"
VOICES_PATH = MODELS_DIR / "voices-v1.0.bin"

DEFAULT_VOICE = os.environ.get("NAVYA_VOICE", "bf_emma")
DEFAULT_LANG = os.environ.get("NAVYA_LANG", "en-gb")
DEFAULT_SPEED = float(os.environ.get("NAVYA_TTS_SPEED", "1.0"))

_LOCK = threading.Lock()
_KOKORO = None


def get_kokoro():
    global _KOKORO
    if _KOKORO is not None:
        return _KOKORO
    with _LOCK:
        if _KOKORO is None:
            if not MODEL_PATH.is_file() or not VOICES_PATH.is_file():
                raise FileNotFoundError(
                    f"Missing Kokoro models in {MODELS_DIR}: {MODEL_PATH.name}, {VOICES_PATH.name}"
                )
            _KOKORO = Kokoro(str(MODEL_PATH), str(VOICES_PATH))
    return _KOKORO


def preload_tts_async():
    t = threading.Thread(target=get_kokoro, name="kokoro-preload", daemon=True)
    t.start()
    return t


def synthesize_to_wav(text, wav_path, voice=None, speed=None, lang=None):
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return False
    kokoro = get_kokoro()
    samples, sr = kokoro.create(
        clean,
        voice=voice or DEFAULT_VOICE,
        speed=DEFAULT_SPEED if speed is None else float(speed),
        lang=lang or DEFAULT_LANG,
    )
    sf.write(str(wav_path), samples, sr, subtype="PCM_16")
    return True


def pick_wake_wav():
    clips = sorted(ASSETS_DIR.glob("navya_wake_*.wav"))
    if not clips:
        return ASSETS_DIR / "chitti_intro.wav"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    idx = -1
    try:
        idx = int(WAKE_IDX_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        idx = -1
    idx = (idx + 1) % len(clips)
    try:
        WAKE_IDX_FILE.write_text(str(idx), encoding="utf-8")
    except OSError:
        pass
    return clips[idx]
