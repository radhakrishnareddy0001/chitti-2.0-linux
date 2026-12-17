# Chitti 2.0 (Linux)

Offline, privacy-focused voice assistant and desktop agent for CachyOS / Hyprland (Wayland), built with a GTK4 HUD, local Whisper STT, Piper TTS, `qwen3.5:4b` vision and tool calling, persistent local memory, and a tokenized loopback web Trainer Console.

## Architecture

- **Zero-idle lifecycle:** Ollama starts on loopback (`127.0.0.1:11434`) only while Chitti or the Trainer Console is active, then shuts down when dismissed so VRAM returns to idle (`OLLAMA_KEEP_ALIVE=0`).
- **Dual execution path:** Simple OS commands (wallpaper, audio volume/mute, workspace switch, hardware probes, Polkit-gated screen lock) run through regex routing in `src/executor.py`; open-ended desktop, file, browser, and shell requests route to the bounded agent loop in `src/agent.py`.
- **Single-keybind control:** Pressing `Super + Alt + C` wakes Chitti when idle and sends `SIGTERM` as a kill switch while listening or acting, terminating running child process groups and unloading Ollama.
- **Persistent local memory:** Discovered system facts, learned lessons, proven workflows, and Admin preferences live in `~/.local/state/chitti/system_memory.json` and load into both voice mode and the web Trainer Console.

## Repository Structure

```text
chitti-2.0-linux/
├── config/
│   └── com.chitti.os-control.policy   # Polkit auth_admin policy for screen lock
├── scripts/
│   └── toggle-chitti.sh               # Super + Alt + C launcher and SIGTERM kill switch
├── src/
│   ├── chitti.py                      # Main voice loop, VAD, STT/TTS, Ollama lifecycle, router
│   ├── executor.py                    # Fast-path OS commands and fail-closed pkcheck lock gate
│   ├── agent.py                       # Bounded 12-step qwen3.5:4b tool-calling agent loop
│   ├── desktop_input.py               # Hyprland IPC, grim, wtype, wlrctl, shell, pkexec, backups, audit log
│   ├── system_memory.py               # Persistent OS discovery and memory store (0600 JSON)
│   ├── hud.py                         # GTK4 pill overlay (booting/listening/thinking/speaking/auth/acting)
│   └── trainer.py                     # Local tokenized web chat for testing prompts and editing memory
└── README.md
```

## Features

- **20 agent tools (`src/agent.py`):**
  - *Memory & discovery:* `learn_system`, `remember_fact`, `forget_fact`
  - *Screen & windows:* `list_windows`, `get_active_window`, `get_system_stats`, `take_screenshot`
  - *Files & configs:* `list_dir`, `read_file`, `write_file` (saves timestamped `.bak` backups first)
  - *Shell & admin:* `run_shell` (`/usr/bin/bash -lc` in its own process group), `run_admin_command` (`pkexec /usr/bin/bash -c` via your graphical Polkit agent)
  - *Desktop input:* `switch_workspace`, `focus_window`, `launch_app`, `move_cursor`, `click_at`, `scroll_screen`, `type_text`, `press_key`
- **Hyprland Lua and legacy support:** Detects Lua config mode via `hyprctl status` and uses `hl.dsp.focus` / `hl.dsp.cursor.move` when enabled, with legacy `hyprctl dispatch` fallback.
- **Logical pixel clicking:** Captures focused monitor screenshots via `grim` (JPEG q75, resized to max 1280 px wide) and maps clicks using logical coordinates by default (with an optional `normalized` `0..1000` mode in `DesktopController`).
- **Browser resolution:** `launch_app` resolves `brave-origin`, `brave`, `brave-browser`, `brave-browser-stable`, `brave-origin-stable`, Flatpak `com.brave.Browser`, `kitty`, `obsidian`, `nautilus`/`dolphin`/`thunar`, `libreoffice`, and executables on `PATH`.
- **VRAM budgeting for 6 GB GPUs:** Uses `qwen3.5:4b` with `num_ctx=4096`, `think=False`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, and prunes older screenshots so only the newest capture remains in context.
- **Local Trainer Console (`src/trainer.py`):** Browser UI on `127.0.0.1` for typing prompts without STT noise, inspecting live/past audit traces inline, toggling `READ-ONLY` (default in the UI) vs `LIVE` per message, editing memory entries, viewing the active prompt context meter (`X/2200` chars), and using slash commands (`/teach lesson|workflow|pref`, `/forget`, `/learn`, `/clear`).

## Requirements

- **OS / Compositor:** CachyOS (or Arch-based Linux) running Hyprland on Wayland.
- **System tools:** `grim`, `wtype`, `ollama`, `pipewire` (`pw-play`, `wpctl`), `hyprctl`, `polkit`, and one graphical Polkit authentication agent running in your session (such as `polkit-gnome-authentication-agent-1` or `hyprpolkitagent`).
- **AUR package (for clicking and scrolling):** `wlrctl` (for example `paru -S wlrctl`).
- **Optional:** `caelestia` CLI (wallpaper and lock fast paths), `nvidia-smi` (GPU telemetry).
- **Python environment:** `.venv/` with `numpy`, `ollama`, `sounddevice`, `faster-whisper`, `pillow`, and `piper` (`.venv/bin/piper`), plus system `/usr/bin/python` with GTK4 bindings for `src/hud.py`.
- **Local models and audio assets:** `ollama pull qwen3.5:4b`, Whisper `small.en` (CPU `int8`, auto-fetched by `faster-whisper`), `assets/en_US-ryan-medium.onnx`, and `assets/chitti_intro.wav`.

## Setup

1. Install the Polkit policy for screen locking:
```fish
   sudo install -m 644 config/com.chitti.os-control.policy /usr/share/polkit-1/actions/com.chitti.os-control.policy
```
2. Mark entry scripts executable:
```fish
   chmod +x scripts/toggle-chitti.sh src/chitti.py src/trainer.py
```
3. Bind `Super + Alt + C` in your Hyprland / Caelestia user config to execute `scripts/toggle-chitti.sh`.
4. Pull the model while a temporary loopback Ollama instance is running:
```fish
   bash -c "OLLAMA_HOST=127.0.0.1:11434 ollama serve >/dev/null 2>&1 & srv=\$!; trap \"kill \$srv 2>/dev/null; wait \$srv 2>/dev/null\" EXIT; for i in \$(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 0.2; done; ollama pull qwen3.5:4b"
```

## Usage

- **Voice mode (full access by default):** Press `Super + Alt + C` to launch Chitti; press `Super + Alt + C` again to abort and shut down.
- **Voice mode (read-only dry-run):**
```fish
  CHITTI_AGENT_READONLY=1 .venv/bin/python src/chitti.py
```
- **Local Trainer Console (defaults to read-only per turn):**
```fish
  .venv/bin/python src/trainer.py
```
  Open the printed tokenized `[http://127.0.0.1:8765/?token=](http://127.0.0.1:8765/?token=)...` URL (the browser strips the token from the address bar after loading). Press `Ctrl + C` in the terminal to stop the server and shut down Ollama if the trainer started it.

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `CHITTI_AGENT_READONLY` | `0` (in `src/agent.py`) | Set to `1` for dry-run logging without executing actions (Trainer UI overrides per message and defaults to read-only). |
| `CHITTI_AGENT_MODEL` | `qwen3.5:4b` | Ollama model used by `src/agent.py`. |
| `CHITTI_CHAT_MODEL` | `qwen3.5:4b` | Ollama model used for non-agent voice chat turns. |
| `CHITTI_MIC_DEVICE` | auto (`pipewire`/`default`) | Optional `sounddevice` input device index or name. |
| `CHITTI_TRAINER_PORT` | `8765` | Local loopback port for `src/trainer.py`. |

## Security & Safety

- **Full-access caveat:** Enabling `run_shell`, `write_file`, and `pkexec` gives a 4B local model direct power to alter files, run commands, or trigger root auth prompts. Indirect prompt injection inside webpages, screenshots, or window titles remains a real risk—review `~/Downloads/chitti_agent_audit.log` and use `Super + Alt + C` (or **Stop Run**) to abort unexpected loops.
- **Runtime isolation:** `$XDG_RUNTIME_DIR/chitti-2.0/` is created `0700` with owner and non-symlink checks, holding `chitti.lock` (`fcntl` exclusive lock), `runtime.log`, `ollama.log`, and `agent_screen.jpg` (`0600`).
- **Polkit separation:** Privileged actions (`run_admin_command` via `pkexec`, screen lock via fail-closed `pkcheck` reading `/proc/self/stat`) prompt through the session graphical Polkit agent; passwords are not stored or passed by the model.
- **Synthetic input blocklist:** `move_cursor`, `click_at`, `scroll_screen`, `type_text`, and `press_key` refuse input while focus is on `hyprpolkitagent`, `polkit`, `bitwarden`, `keepass`, `pinentry`, `hyprlock`, `swaylock`, or `caelestia-lock`.
- **Automatic config backups:** `write_file` copies any existing regular target file to `~/.local/state/chitti/backups/` (`0600`, timestamped `.bak`) before overwriting.
- **Trainer Console hardening:** Loopback-only bind (`127.0.0.1`), random per-session token checked with `hmac.compare_digest`, `Host` and `Origin` validation, `Cache-Control: no-store`, `Content-Security-Policy`, and `textContent`-only DOM rendering.

## Local Data & Audit Log

All mutable state stays outside this Git repository:

- **Audit log:** `~/Downloads/chitti_agent_audit.log` (`0600`, `O_NOFOLLOW`, basic regex redaction for `password`/`token`/`secret`/`api_key`/`otp`/`pin` assignments).
- **System memory:** `~/.local/state/chitti/system_memory.json` (`0600` inside `0700` directory). Retains up to 40 lessons (last 8 injected), 25 workflows (last 6 injected), and 25 preferences (last 6 injected), capped at 2,200 characters per prompt.
- **File backups:** `~/.local/state/chitti/backups/` (`0700` directory, `0600` `.bak` files).
- **Recent voice chat transcripts:** `chats/` (`0700`, keeps last 5 `0600` JSON files; keep excluded from Git).

## Known Limitations

- **English-only speech pipeline:** `qwen3.5:4b` supports multilingual text, but `faster-whisper` (`small.en`) and Piper (`en_US-ryan-medium`) currently expect English (use Romanized Tenglish rather than Telugu script until swapping to multilingual Whisper and a Telugu Piper voice).
- **Hardcoded idle timeout:** Voice mode sleeps after `IDLE_TIMEOUT = 10.0` seconds of silence regardless of memory preferences.
- **Small vision model accuracy:** `qwen3.5:4b` handles coarse targets reasonably well, though small UI controls can miss and the agent runs up to `MAX_STEPS = 12` per request.
- **One Polkit agent per session:** Keep only one graphical Polkit agent running (for example `polkit-gnome-authentication-agent-1` or `hyprpolkitagent`), as launching a second typically conflicts.
