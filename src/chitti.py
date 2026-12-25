#!/usr/bin/env python3
import collections
import datetime
import fcntl
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np
import ollama
import sounddevice as sd
from faster_whisper import WhisperModel
from faster_whisper.vad import get_vad_model

from agent import run_agent
from executor import route_command
from system_memory import SystemMemory

ROOT = Path(__file__).resolve().parent.parent
HUD_SCRIPT = ROOT / "src" / "hud.py"
INTRO_WAV = ROOT / "assets" / "chitti_intro.wav"
PIPER_BIN = ROOT / ".venv" / "bin" / "piper"
PIPER_MODEL = ROOT / "assets" / "en_US-ryan-medium.onnx"
CHATS_DIR = ROOT / "chats"

CHAT_MODEL = os.environ.get("CHITTI_CHAT_MODEL", "qwen3.5:4b")

SAMPLE_RATE = 16000
BLOCK_SIZE = 512
IDLE_TIMEOUT = 45.0
SPEECH_END_SILENCE = 1.0
MAX_UTTERANCE_SEC = 20.0
NUM_BARS = 16

VAD_START_PROB = 0.55
VAD_END_PROB = 0.35
VAD_START_HITS = 2

AGENT_TRIGGER_PATTERNS = (
    r"\b(open|launch|close|restart|kill|enable|disable|install|uninstall|update)\b",
    r"\b(click|type|press|scroll|drag|navigate|go\s+to)\b",
    r"\b(start|stop)\s+(the\s+)?(service|daemon|app|server|ollama|wifi|bluetooth|recording|timer|brave|kitty|obsidian)\b",
    r"\bplay\s+.+\b(youtube|video|song|music|track|spotify)\b|\bplay\s+(music|video|youtube)\b",
    r"\b(list|read|show|check|edit|write|create|delete|remove|move|rename|copy)\s+(my\s+|the\s+|this\s+|all\s+)?(files?|folders?|dir(?:ector(?:y|ies))?|windows?|tabs?|processes|apps?|packages|configs?|settings?|notes?|logs?|pdf|document|[\w.~/-]+\.[a-z0-9]{1,6})\b",
    r"\b(delete|remove|move|rename|copy)\b.*\b(file|folder|directory|[\w.~/-]+\.[a-z0-9]{1,6})\b",
    r"\b(delete|remove|move|rename|copy)[a-z0-9_.-]+\.[a-z0-9]{1,6}\b",
    r"\b(find|locate|similar)\b.*\b(file|folder|directory|dot\s+[a-z0-9]{2,4})\b",
    r"\b(home|downloads?|desktop|documents?)\s+(folder|directory)\b",
    r"\b(change|set|modify|switch)\s+(my\s+|the\s+)?(wallpaper|volume|brightness|workspace|window|tab|theme|config|settings?|wifi|bluetooth|audio|display|monitor|screen)\b",
    r"\bsearch\s+(on\s+|in\s+)?(youtube|google|brave|browser|web|files?|folder)\b",
    r"\b(mouse|cursor|keyboard|screenshot|my\s+screen|on\s+screen|windows?|focus|tab|browser|brave|youtube|whatsapp|gemini)\b",
    r"\b(run|execute)\s+(a\s+|the\s+|this\s+|that\s+)?(command|script|bash|shell|tool|it|df|ls|ps|sleep|uptime|free|du|nvidia|pacman|systemctl|ping|grep|find|cat|head|tail|mv|cp|rm|chmod|git|python|ollama)\b",
    r"\b(terminal|bash|fish|shell|sudo|pkexec|systemctl|pacman|paru)\b",
    r"\b(storage|disk|space|ram|vram|cpu|gpu|temp(?:erature)?|uptime|battery|brightness|volume|audio|wifi|bluetooth|network|ip\s+address|processes|service)\b",
    r"\b(remember\s+(that|this|to)|forget\s+(that|this|my)|scan\s+(my\s+)?system|learn\s+(my\s+)?system)\b",
)


def is_agent_request(user_text):
    lower = re.sub(r"[^a-z0-9 ./~_-]+", " ", user_text.lower())
    return any(re.search(pat, lower) for pat in AGENT_TRIGGER_PATTERNS)


def get_runtime_dir():
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        candidate = Path(xdg) / "chitti-2.0"
    else:
        candidate = Path.home() / ".local" / "state" / "chitti"

    if candidate.is_symlink():
        raise RuntimeError(f"Refusing symlink runtime directory: {candidate}")
    candidate.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(candidate)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise RuntimeError(f"Unsafe runtime directory ownership or type: {candidate}")
    os.chmod(candidate, 0o700)
    return candidate


def resolve_input_device():
    override = os.environ.get("CHITTI_MIC_DEVICE")
    if override is not None and override.strip() != "":
        return int(override) if override.isdigit() else override
    devices = sd.query_devices()
    for preferred in ("pipewire", "default"):
        for idx, dev in enumerate(devices):
            if dev["max_input_channels"] > 0 and dev["name"].lower() == preferred:
                return idx
    return None


def compute_fft_bars(chunk, sample_rate, gain=14.0):
    if chunk.size == 0:
        return [0.06] * NUM_BARS
    mono = chunk[:, 0] if chunk.ndim > 1 else chunk
    windowed = mono * np.hanning(len(mono))
    spectrum = np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(len(mono), d=1.0 / sample_rate)
    band_edges = np.geomspace(80.0, min(4200.0, sample_rate / 2.0), NUM_BARS + 1)
    bars = []
    for i in range(NUM_BARS):
        mask = (freqs >= band_edges[i]) & (freqs < band_edges[i + 1])
        val = float(np.mean(spectrum[mask])) if np.any(mask) else 0.0
        level = min(1.0, max(0.06, np.log1p(val * gain) / 2.0))
        bars.append(round(level, 3))
    return bars


class HudBridge:
    def __init__(self):
        self.proc = subprocess.Popen(
            ["/usr/bin/python", str(HUD_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

    def send(self, state=None, label=None, bars=None, caption=None):
        if self.proc.poll() is not None or self.proc.stdin is None:
            return
        payload = {}
        if state is not None:
            payload["state"] = state
        if label is not None:
            payload["label"] = label
        if bars is not None:
            payload["bars"] = bars
        if caption is not None:
            payload["caption"] = caption
        try:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
        except BrokenPipeError:
            pass

    def close(self):
        if self.proc.poll() is not None:
            return
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.proc.terminate()


def ollama_ready():
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=0.5) as r:
            return r.status == 200
    except Exception:
        return False


def start_ollama(runtime_dir):
    if ollama_ready():
        return None
    env = os.environ.copy()
    env.update(
        {
            "OLLAMA_HOST": "127.0.0.1:11434",
            "OLLAMA_FLASH_ATTENTION": "1",
            "OLLAMA_KV_CACHE_TYPE": "q8_0",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_KEEP_ALIVE": "0",
        }
    )
    log_path = runtime_dir / "ollama.log"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    log_fd = os.open(log_path, flags, 0o600)
    try:
        proc = subprocess.Popen(
            ["ollama", "serve"],
            env=env,
            stdout=log_fd,
            stderr=subprocess.STDOUT,
        )
    finally:
        os.close(log_fd)
    for _ in range(40):
        if ollama_ready():
            break
        time.sleep(0.15)
    return proc


def stop_ollama(proc):
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=4.0)
    except subprocess.TimeoutExpired:
        proc.kill()


def save_chat_history(messages):
    if not messages:
        return
    CHATS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(CHATS_DIR, 0o700)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = CHATS_DIR / f"chat_{ts}.json"
    payload = json.dumps({"timestamp": ts, "messages": messages}, indent=2).encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(out, flags, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(payload)
    saved = sorted(CHATS_DIR.glob("chat_*.json"))
    for old in saved[:-5]:
        old.unlink(missing_ok=True)


def listen_for_speech(hud, idle_deadline, input_device, vad_model):
    pre_roll = collections.deque(maxlen=18)
    vad_ring = collections.deque(maxlen=16)
    recorded = []
    speaking = False
    speech_hits = 0
    speech_prob = 0.0
    speech_start = 0.0
    silence_start = None
    last_hud_push = 0.0
    block_idx = 0

    hud.send(state="listening", label="Listening for Admin", bars=[0.06] * NUM_BARS, caption="")
    print(f"[mic] ready (Silero VAD) | device={input_device}", flush=True)

    with sd.InputStream(
        device=input_device,
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="float32",
        blocksize=BLOCK_SIZE,
    ) as stream:
        while True:
            data, _ = stream.read(BLOCK_SIZE)
            mono = data[:, 0].copy()
            now = time.monotonic()
            block_idx += 1

            vad_ring.append(mono)
            if len(vad_ring) == 16 and block_idx % 2 == 0:
                window = np.concatenate(vad_ring).astype(np.float32)
                probs = np.ravel(vad_model(window))
                speech_prob = float(np.max(probs[-2:])) if probs.size else 0.0

            if now - last_hud_push >= 0.04:
                if speaking or speech_prob >= 0.25:
                    bars = compute_fft_bars(mono, SAMPLE_RATE, gain=15.0)
                else:
                    bars = [0.06] * NUM_BARS
                hud.send(state="listening", label="Listening for Admin", bars=bars)
                last_hud_push = now

            if not speaking:
                pre_roll.append(mono)
                if speech_prob >= VAD_START_PROB:
                    speech_hits += 1
                    if speech_hits >= VAD_START_HITS:
                        speaking = True
                        speech_start = now
                        silence_start = None
                        recorded.extend(pre_roll)
                        print(f"[mic] speech started (vad={speech_prob:.2f})", flush=True)
                else:
                    speech_hits = 0
                    if now >= idle_deadline:
                        print("[mic] idle timeout", flush=True)
                        return None
            else:
                recorded.append(mono)
                if speech_prob >= VAD_END_PROB:
                    silence_start = None
                else:
                    if silence_start is None:
                        silence_start = now
                    elif now - silence_start >= SPEECH_END_SILENCE:
                        print(f"[mic] speech ended (vad={speech_prob:.2f})", flush=True)
                        break
                if now - speech_start >= MAX_UTTERANCE_SEC:
                    print("[mic] max utterance reached", flush=True)
                    break

    if not recorded:
        return None
    audio = np.concatenate(recorded)
    peak = float(np.max(np.abs(audio)))
    if peak > 1e-4:
        audio = (audio / peak) * 0.9
    return audio


def clean_reply_for_speech(text):
    cleaned = re.sub(r"<think>.*?</think>", "", str(text or ""), flags=re.DOTALL)
    cleaned = re.sub(r"[*_`#]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def ask_chitti(client, messages):
    mem_ctx = SystemMemory().render_context()
    system_msg = {
        "role": "system",
        "content": (
            "You are Chitti 2.0, Admin personal offline Linux voice assistant on CachyOS Hyprland. "
            "Address the user as Admin and reply concisely in 1 to 3 spoken sentences. "
            "You are currently in CHAT-ONLY mode with ZERO tools and NO access to files, terminal, or screen. "
            "NEVER claim you scanned, checked, found, opened, moved, or deleted anything. "
            "If Admin asks for a file or system action, say only that no tool ran and ask them to restate the command.\n\n"
            + mem_ctx
        ),
    }
    try:
        resp = client.chat(
            model=CHAT_MODEL,
            messages=[system_msg] + messages,
            think=False,
            options={"num_ctx": 8192},
        )
    except TypeError:
        resp = client.chat(
            model=CHAT_MODEL,
            messages=[system_msg] + messages,
            options={"num_ctx": 8192},
        )
    content = resp["message"]["content"] if isinstance(resp, dict) else resp.message.content
    return clean_reply_for_speech(content)


def speak_with_captions(hud, text, runtime_dir):
    if not text:
        return
    with tempfile.NamedTemporaryFile(suffix=".wav", dir=runtime_dir, delete=False) as tmp:
        wav_path = tmp.name
    try:
        subprocess.run(
            [str(PIPER_BIN), "-m", str(PIPER_MODEL), "-f", wav_path],
            input=text.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        with wave.open(wav_path, "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            raw = wf.readframes(wf.getnframes())
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if ch > 1:
            audio = audio.reshape(-1, ch)
        total = len(audio)
        if total == 0:
            return

        words = text.split()
        chunk_len = 1024
        with sd.OutputStream(samplerate=sr, channels=ch, dtype="float32") as out:
            for start in range(0, total, chunk_len):
                block = audio[start : start + chunk_len]
                progress = min(1.0, (start + chunk_len) / total)
                shown_count = max(1, int(len(words) * progress))
                caption = " ".join(words[:shown_count])
                bars = compute_fft_bars(block, sr, gain=2.8)
                hud.send(state="speaking", label="Chitti 2.0", bars=bars, caption=caption)
                out.write(block)
        time.sleep(0.35)
    finally:
        Path(wav_path).unlink(missing_ok=True)


def acquire_lock(runtime_dir):
    lock_path = runtime_dir / "chitti.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        print("Chitti 2.0 is already running.")
        sys.exit(0)
    os.ftruncate(fd, 0)
    os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
    os.fsync(fd)
    return fd


def main():
    runtime_dir = get_runtime_dir()
    lock_fd = acquire_lock(runtime_dir)
    hud = None
    ollama_proc = None
    messages = []
    stop_event = threading.Event()

    def handle_signal(signum, frame):
        stop_event.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_signal)

    try:
        input_device = resolve_input_device()
        hud = HudBridge()
        hud.send(state="booting", label="Chitti 2.0")

        intro_proc = None
        if INTRO_WAV.exists():
            intro_proc = subprocess.Popen(
                ["pw-play", str(INTRO_WAV)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        ollama_proc = start_ollama(runtime_dir)
        vad_model = get_vad_model()
        whisper = WhisperModel("small.en", device="cpu", compute_type="int8")
        client = ollama.Client(host="http://127.0.0.1:11434")

        if intro_proc is not None:
            intro_proc.wait()
            time.sleep(0.3)

        stay_awake = False
        idle_deadline = time.monotonic() + IDLE_TIMEOUT
        while not stop_event.is_set():
            audio = listen_for_speech(hud, (time.monotonic() + 86400.0) if stay_awake else idle_deadline, input_device, vad_model)
            if audio is None:
                break

            hud.send(state="thinking", label="Thinking...", caption="")
            segments, _ = whisper.transcribe(
                audio,
                beam_size=1,
                initial_prompt="Chitti, Admin, Brave Origin, YouTube, WhatsApp, Gemini, stay awake, Hyprland, Caelestia, CachyOS, Kitty, workspace, screenshot, settings, pacman, systemctl, remember.",
                condition_on_previous_text=False,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500, "threshold": 0.5},
            )
            user_text = " ".join(seg.text.strip() for seg in segments).strip()

            if not user_text:
                print("[whisper] no speech recognized", flush=True)
                if (not stay_awake) and (time.monotonic() >= idle_deadline):
                    break
                continue

            print(f"Admin: {user_text}", flush=True)
            normalized = re.sub(r"[^a-z ]+", "", user_text.lower()).strip()
            _cmd_clean = normalized.strip()
            for _pfx in ("hey chitti ", "chitti ", "please "):
                if _cmd_clean.startswith(_pfx):
                    _cmd_clean = _cmd_clean[len(_pfx):].strip()
            if _cmd_clean in (
                "stay awake",
                "don't go to sleep",
                "dont go to sleep",
                "do not go to sleep",
                "never sleep",
                "keep listening",
                "stay listening",
                "disable sleep",
                "disable timeout",
                "no timeout",
                "presentation mode",
                "demo mode",
            ):
                stay_awake = True
                idle_deadline = time.monotonic() + IDLE_TIMEOUT
                print("[Chitti] stay_awake=True (idle timeout paused)", flush=True)
                speak_with_captions(hud, "Staying awake, Admin.", runtime_dir)
                continue
            if _cmd_clean in ("resume timeout", "enable timeout", "auto sleep", "normal sleep"):
                stay_awake = False
                idle_deadline = time.monotonic() + IDLE_TIMEOUT
                print("[Chitti] stay_awake=False (idle timeout active)", flush=True)
                speak_with_captions(hud, "Auto sleep resumed, Admin.", runtime_dir)
                continue
            _quick_sites = {
                "open youtube": ("YouTube", "https://www.youtube.com", "youtube"),
                "open up youtube": ("YouTube", "https://www.youtube.com", "youtube"),
                "launch youtube": ("YouTube", "https://www.youtube.com", "youtube"),
                "go to youtube": ("YouTube", "https://www.youtube.com", "youtube"),
                "open yt": ("YouTube", "https://www.youtube.com", "youtube"),
                "open youtube in brave": ("YouTube", "https://www.youtube.com", "youtube"),
                "open youtube in brave origin": ("YouTube", "https://www.youtube.com", "youtube"),
                "open whatsapp": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open up whatsapp": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "launch whatsapp": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "go to whatsapp": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open whatsapp web": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open whatsapp in brave": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open whatsapp in brave origin": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open whats app": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open up whats app": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "launch whats app": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "go to whats app": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open whats app web": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open what's app": ("WhatsApp", "https://web.whatsapp.com", "whatsapp"),
                "open gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "open up gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "launch gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "go to gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "open google gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "launch google gemini": ("Gemini", "https://gemini.google.com", "gemini"),
                "open gemini in brave": ("Gemini", "https://gemini.google.com", "gemini"),
                "open gemini in brave origin": ("Gemini", "https://gemini.google.com", "gemini"),
            }
            if _cmd_clean in _quick_sites:
                import json as _json, shutil as _shutil, subprocess as _subprocess
                _label, _url, _kw = _quick_sites[_cmd_clean]
                _b = _shutil.which("brave-origin") or _shutil.which("brave")
                if _b:
                    _subprocess.Popen([_b, _url], stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL, start_new_session=True)
                    _dl = time.monotonic() + 4.0
                    _addr = ""
                    while time.monotonic() < _dl:
                        _p = _subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=3)
                        if _p.returncode == 0:
                            _cs = [c for c in _json.loads(_p.stdout) if "brave" in str(c.get("class") or "").lower() or "brave" in str(c.get("initialClass") or "").lower()]
                            if _cs:
                                _hits = [c for c in _cs if _kw in str(c.get("title") or "").lower()]
                                _addr = (_hits[0] if _hits else _cs[0]).get("address", "")
                                if _hits:
                                    break
                        time.sleep(0.25)
                    _reply_msg = f"Could not verify {_label} opened in Brave Origin, Admin."
                    if _addr:
                        if re.fullmatch(r"0x[0-9a-fA-F]+", _addr):
                            _lua_focus = "hl.dsp.focus({ window = " + _json.dumps("address:" + _addr) + " })"
                            _fres = _subprocess.run(["hyprctl", "dispatch", _lua_focus], capture_output=True, text=True, timeout=3)
                            _fout = (_fres.stdout or _fres.stderr or "").strip()
                            if _fres.returncode == 0 and "error" not in _fout.lower() and "not found" not in _fout.lower():
                                _reply_msg = f"Opened {_label} in Brave Origin, Admin."
                            else:
                                _reply_msg = f"Opened {_label} in Brave Origin, but focus returned: {_fout or _fres.returncode}."
                        else:
                            _reply_msg = f"Opened {_label} in Brave Origin, Admin."
                    print(f"[Chitti] Fast-opened {_label} in {_b} (addr={_addr or None})", flush=True)
                    messages.append({"role": "user", "content": user_text})
                    messages.append({"role": "assistant", "content": _reply_msg})
                    speak_with_captions(hud, _reply_msg, runtime_dir)
                else:
                    print("[Chitti] ERROR: brave-origin/brave not found in PATH", flush=True)
                idle_deadline = time.monotonic() + IDLE_TIMEOUT
                continue
            if normalized in ("bye", "goodbye", "exit", "sleep", "close", "shutdown chitti", "go to sleep"):
                speak_with_captions(hud, "Standing by, Admin.", runtime_dir)
                break

            action, direct_reply = route_command(user_text, hud)
            if action is not None:
                print(f"Chitti [OS]: {direct_reply}", flush=True)
                messages.append({"role": "user", "content": user_text})
                messages.append({"role": "assistant", "content": direct_reply})
                speak_with_captions(hud, direct_reply, runtime_dir)
                if action == "exit":
                    break
                idle_deadline = time.monotonic() + IDLE_TIMEOUT
                continue

            if is_agent_request(user_text):
                print(f"Chitti [Agent]: {user_text}", flush=True)
                reply = run_agent(client, user_text, hud, runtime_dir, stop_event, history=messages)
                print(f"Chitti [Agent Reply]: {reply}", flush=True)
                if stop_event.is_set():
                    break
            else:
                reply = ask_chitti(client, messages + [{"role": "user", "content": user_text}])
                print(f"Chitti: {reply}", flush=True)

            messages.append({"role": "user", "content": user_text})
            messages.append({"role": "assistant", "content": reply})

            speak_with_captions(hud, reply, runtime_dir)
            idle_deadline = time.monotonic() + IDLE_TIMEOUT

    except KeyboardInterrupt:
        pass
    finally:
        save_chat_history(messages)
        if hud is not None:
            hud.close()
        stop_ollama(ollama_proc)
        if lock_fd is not None:
            try:
                os.ftruncate(lock_fd, 0)
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)


if __name__ == "__main__":
    main()
