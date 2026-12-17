# Chitti 2.0 (Linux)

A security-focused, 100% offline desktop voice assistant for Arch / CachyOS running **Hyprland** and **Caelestia Shell**. Built for low-VRAM GPUs (6 GB VRAM) with a **0 MB idle RAM/VRAM footprint** — Chitti boots on hotkey press and completely terminates Ollama and the HUD after 10 seconds of silence or a second keypress.

## Features

- **100% Offline & Zero Telemetry:** Every stage—Silero VAD speech detection, Faster-Whisper (`small.en`, CPU `int8`), local Ollama inference (`127.0.0.1`), and Piper TTS (`en_US-ryan-medium`)—runs strictly on-device. Your voice, transcripts, and prompts never touch external servers or cloud APIs.
- **Zero-Trust Polkit Gate:** Privileged OS actions (such as locking the screen) enforce fresh system authentication via `pkcheck` and `hyprpolkitagent` using an `auth_admin` policy with zero credential caching.
- **Injection-Resistant OS Execution:** System actions run through a deterministic, allowlisted Python router (`src/executor.py`) using argument arrays (`shell=False`)—eliminating shell injection vectors and preventing the LLM from hallucinating arbitrary commands.
- **Minimal Attack Surface & Data Hygiene:** Ollama is spawned on demand with Flash Attention and `q8_0` KV cache (`OLLAMA_KEEP_ALIVE=0`) and terminated completely when idle. Chat logs rotate locally to the last 5 sessions (`chats/`), and strict `.gitignore` rules keep conversation history, local models, and audio assets out of version control.
- **Caelestia-Synced Wayland HUD:** Custom GTK4 + `gtk4-layer-shell` overlay that reads live Material You colors from `~/.local/state/caelestia/scheme.json`, featuring an elongating status pill, 16-bar real-time FFT audio visualizer, and an animated behind-the-pill caption card.
- **Instant Wake-Up Audio:** Plays an optional local `assets/chitti_intro.wav` clip over PipeWire while warming up Ollama and Whisper in parallel.

## Project Structure

```text
chitti-2.0-linux/
├── config/Modelfile          # Custom Ollama system prompt and parameters
├── scripts/
│   ├── test_voice.py         # Quick PipeWire mic + Faster-Whisper test
│   └── toggle-chitti.sh      # Single-instance hotkey toggle launcher
└── src/
    ├── hud.py                # System-Python GTK4 Layer Shell overlay
    ├── executor.py           # Allowlisted OS control & Polkit gate
    └── chitti.py             # Main Silero VAD + Ollama + Piper loop
```

## Supported Voice Commands

| Command Example | Action |
| :--- | :--- |
| "Change my wallpaper" / "Random wallpaper" | Switches wallpaper via `caelestia wallpaper` |
| "Volume up / down" / "Set volume to 50" | Adjusts PipeWire sink volume via `wpctl` |
| "Mute" / "Unmute" | Toggles PipeWire audio mute |
| "Switch to workspace 2" | Dispatches Hyprland workspace change via `hyprctl` |
| "Check GPU temp and RAM" | Reads live `nvidia-smi` telemetry and `/proc/meminfo` |
| "Lock my screen" | Prompts `hyprpolkitagent` password, then locks Caelestia |
| "Goodbye" / "Go to sleep" | Ends session and frees all RAM/VRAM |

## Setup

### 1. System Dependencies (Arch / CachyOS)

```bash
sudo pacman -S --needed python-gobject gtk4-layer-shell pipewire wireplumber ffmpeg uv ollama hyprpolkitagent
```

### 2. Python Environment & Models

```bash
uv venv --python 3.12
uv pip install faster-whisper piper-tts sounddevice numpy ollama pydantic
.venv/bin/python -m piper.download_voices --data-dir assets en_US-ryan-medium
ollama create chitti-2.0 -f config/Modelfile
```

*(Optional: place a short WAV clip at `assets/chitti_intro.wav` for instant wake-up audio. Audio clips, `.onnx` voices, `.venv/`, and `chats/` are ignored by Git.)*

### 3. Polkit Policy & Hyprland Hotkey

Install `/usr/share/polkit-1/actions/com.chitti.os-control.policy` with action ID `com.chitti.os-control.lock` (`auth_admin`), then bind `scripts/toggle-chitti.sh` to `SUPER + ALT + C` in `~/.config/caelestia/hypr-user.lua` with a `chitti-hud` blur layer rule.

## Usage

Press **Super + Alt + C** to wake Chitti 2.0 from any workspace, or run manually:

```bash
.venv/bin/python src/chitti.py
```

Press **Super + Alt + C** again (or stay quiet for 10 seconds) to shut down cleanly.
