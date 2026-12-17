An offline, privacy-first desktop voice assistant for Arch / CachyOS running **Hyprland** and **Caelestia Shell**. Designed for low-VRAM GPUs (6 GB VRAM) with a **0 MB idle RAM/VRAM footprint** — Chitti boots on hotkey press and completely tears down Ollama and the HUD after 10 seconds of silence or a second keypress.

## Features

- **100% Offline Voice Pipeline:** Faster-Whisper (`small.en`, CPU `int8`) + Silero VAD for noise-robust speech detection, Ollama local LLM, and Piper TTS (`en_US-ryan-medium`) for dynamic replies.
- **Zero-Idle Architecture:** Launches `ollama serve` on demand with Flash Attention and `q8_0` KV cache (`OLLAMA_KEEP_ALIVE=0`), then terminates cleanly when dismissed.
- **Caelestia-Synced Wayland HUD:** Custom GTK4 + `gtk4-layer-shell` overlay that reads live Material You colors from `~/.local/state/caelestia/scheme.json`, featuring an elongating status pill, 16-bar real-time FFT audio visualizer, and an animated behind-the-pill caption card.
- **Deterministic OS Control:** Whitelisted Python command router (`src/executor.py`) executes desktop actions directly with zero shell injection (`shell=False`) and zero LLM hallucination.
- **Zero-Trust Polkit Gate:** Privileged actions like locking the screen enforce fresh system authentication (`pkcheck` + `auth_admin` via `hyprpolkitagent`) with no password caching.
- **Custom Intro Audio & Local History:** Plays an optional local `assets/chitti_intro.wav` clip over PipeWire while warming up Ollama and Whisper in parallel, and rotates the last 5 conversations locally in `chats/`.

## Project Structure

```text
chitti-2.0-linux/
├── config/Modelfile          # Custom Ollama system prompt and parameters
├── scripts/
│   ├── test_voice.py         # Quick PipeWire mic + Faster-Whisper test
│   └── toggle-chitti.sh      # Single-instance hotkey toggle launcher
└── src/
    ├── hud.py                # System-Python GTK4 Layer Shell overlay
    ├── executor.py           # Whitelisted OS control & Polkit gate
    └── chitti.py             # Main Silero VAD + Ollama + Piper loop
