# Navya (Cachy Linux)

Offline, privacy-focused voice assistant and desktop agent for CachyOS / Hyprland (Wayland), built with a split-layer GTK4 liquid-drop glass HUD (`navya-hud` + `navya-glow`), local Whisper STT, Kokoro-ONNX (`bf_emma`), `qwen3.5:4b` vision and tool calling, persistent local memory, and a tokenized loopback web Trainer Console.

## Demo

> Live demo on CachyOS / Hyprland showing the native GTK4 Wayland HUD, real-time terminal transcript, local Ollama Q&A, Kokoro-ONNX (`bf_emma`) TTS, and fast browser routing — 100% offline.

https://github.com/user-attachments/assets/9e93c123-8a27-46ad-8e76-c83cce93b13b

## Architecture

- **Zero-idle lifecycle:** Ollama starts on loopback (`127.0.0.1:11434`) only while Navya or the Trainer Console is active, then shuts down when dismissed so VRAM returns to idle (`OLLAMA_KEEP_ALIVE=0`).
- **Layered execution path:** Deterministic voice fast paths in `src/navya.py` handle presentation mode (`stay awake` / `auto sleep`) and quick site launches (`open YouTube`, `open WhatsApp`, `open Gemini`) in Brave Origin; OS commands (wallpaper, audio volume/mute, workspace switch, hardware probes, Polkit-gated screen lock) run through regex routing in `src/executor.py`; open-ended desktop, file, browser, and shell requests route to the bounded agent loop in `src/agent.py`.
- **Single-keybind control:** Pressing `Super + Alt + C` wakes Navya when idle and sends `SIGTERM` as a kill switch while listening or acting, terminating running child process groups and unloading Ollama.
- **Persistent local memory:** Discovered system facts, learned lessons, proven workflows, and Admin preferences live in `~/.local/state/navya/system_memory.json` and load into both voice mode and the web Trainer Console.

## Repository Structure

```text
navya-linux/
├── config/
│   └── com.navya.os-control.policy   # Polkit auth_admin policy for screen lock
├── scripts/
│   ├── build-release-sh.sh            # Builds self-extracting navya-<tag>.sh release bundles
│   ├── test_voice.py                  # Quick microphone / STT smoke test
│   └── toggle-navya.sh               # Super + Alt + C launcher and SIGTERM kill switch
├── src/
│   ├── navya.py                      # Main voice loop, VAD, STT/TTS, Ollama lifecycle, router
│   ├── executor.py                    # Fast-path OS commands and fail-closed pkcheck lock gate
│   ├── agent.py                       # Bounded 12-step qwen3.5:4b tool-calling agent loop
│   ├── desktop_input.py               # Hyprland IPC, grim, wtype, wlrctl, shell, pkexec, backups, audit log
│   ├── system_memory.py               # Persistent OS discovery and memory store (0600 JSON)
│   ├── hud.py                         # Split-layer GTK4 liquid-drop glass HUD (navya-hud) + perimeter glow (navya-glow)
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
- **Browser reuse & verified tabs:** `launch_app` focuses existing Brave Origin windows instead of spawning duplicates, opens URLs as well as `youtube`, `whatsapp`, and `gemini` as new tabs with 4-second Hyprland title verification, and resolves `brave-origin`, `brave`, `brave-browser`, `brave-browser-stable`, `brave-origin-stable`, Flatpak `com.brave.Browser`, `kitty`, `obsidian`, `nautilus`/`dolphin`/`thunar`, `libreoffice`, and executables on `PATH`. `focus_window` checks window class before title so terminal titles never steal focus.
- **Presentation mode & fast-path voice commands:** Voice mode stays awake for `IDLE_TIMEOUT = 45.0` seconds by default and supports spoken `stay awake` / `presentation mode` / `auto sleep` toggles, plus deterministic `open YouTube`, `open WhatsApp`, and `open Gemini` shortcuts with Hyprland Lua focus dispatch and spoken confirmation.
- **VRAM budgeting for 6 GB GPUs:** Uses `qwen3.5:4b` with `num_ctx=4096`, `think=False`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`, and prunes older screenshots so only the newest capture remains in context.
- **Local Trainer Console (`src/trainer.py`):** Browser UI on `127.0.0.1` for typing prompts without STT noise, inspecting live/past audit traces inline, toggling `READ-ONLY` (default in the UI) vs `LIVE` per message, editing memory entries, viewing the active prompt context meter (`X/2200` chars), and using slash commands (`/teach lesson|workflow|pref`, `/forget`, `/learn`, `/clear`).

### Liquid-Drop HUD & Perimeter Glow

- **Split Wayland layers (`src/hud.py`):** Renders two independent `gtk4-layer-shell` surfaces — `navya-hud` (blurred liquid-glass pill and caption card) and `navya-glow` (unblurred, click-through fullscreen perimeter border) — with `no_anim = true` in Hyprland so frame-clock physics drive every motion.
- **Frame-clock liquid physics:** Synced to `Gdk.FrameClock` for smooth drop-in and collapse animations, including edge pinch, teardrop fall, vertical cushion bounce, squash-and-stretch deformation, jelly curvature wobble, splash beads, and edge ripples.
- **Liquid-glass Cairo styling:** Layered with a Fresnel rim highlight, top specular sheen, drifting internal caustics, and subtle chromatic edge fringes.
- **Rotating perimeter border glow:** Draws a continuous 360-degree rotating color ribbon around the screen frame with a transient spawn bloom on wake and a join pulse as the drop settles.
- **Edge & color customization:** Configure the spawn edge via `NAVYA_HUD_EDGE`, customize border color palettes via `NAVYA_GLOW_PALETTE` (or live `palette` stdin commands), and hide or restore overlays on demand via `hide_overlay` / `show_overlay`.

## Voice Engine & Naturalness (Kokoro-ONNX)

Navya upgrades from Piper to **Kokoro-ONNX** (`kokoro-v1.0.fp16.onnx`, 156 MB FP16) using the **`bf_emma`** (crisp British English) voice profile:

- **Natural, Expressive Speech:** Smooth intonation, realistic phrasing, and warm cadence instead of flat or robotic offline TTS—running 100% locally on CPU.
- **Zero-Lag Startup:** The ONNX model preloads asynchronously in the background while Ollama initializes.
- **Round-Robin Wake Rotation:** Cycles sequentially through pre-rendered `bf_emma` wake clips (*"Go ahead, Admin."*, *"Listening, Admin."*, *"Ready, Admin."*) tracked in `~/.local/state/navya/wake_index` so prompts never repeat back-to-back.
- **Customisable Voice & Speed:** Override `NAVYA_VOICE`, `NAVYA_LANG`, `NAVYA_TTS_SPEED`, or `NAVYA_MODELS_DIR` via environment variables (place `kokoro-v1.0.fp16.onnx` and `voices-v1.0.bin` in `~/.local/share/navya/models/`).

## Security & Guardrails (v0.6.0)

- **3-Tier Shell Execution:** Safe read-only probes (`df`, `free`, `ls`, `ps`, `uptime`, `nvidia-smi`) auto-run; destructive commands (`rm`, `dd`, `shred`, `wipefs`, `fdisk`, `parted`, `find -delete`) and secret paths (`~/.ssh`, `~/.gnupg`, browser profiles, keyrings) are hard-blocked; all other commands require fail-closed **Zenity** confirmation (Cancel focused by default, 30s timeout).
- **Bubblewrap Sandbox Mode:** Set `NAVYA_BWRAP_TEST=1` to run shell commands inside an isolated `bwrap` namespace (`~/navya-sandbox`, read-only `/`, unshared network, hidden secret dirs).
- **Kill Switch & Audit Trail:** `Super + Alt + C` cleanly terminates active sessions and child process groups; every agent step is logged to `~/Downloads/navya_agent_audit.log`.

## Requirements

- **OS / Compositor:** CachyOS (or Arch-based Linux) running Hyprland on Wayland.
- **System tools:** `grim`, `wtype`, `ollama`, `pipewire` (`pw-play`, `wpctl`), `hyprctl`, `polkit`, and one graphical Polkit authentication agent running in your session (such as `polkit-gnome-authentication-agent-1` or `hyprpolkitagent`).
- **AUR package (for clicking and scrolling):** `wlrctl` (for example `paru -S wlrctl`).
- **Optional:** `caelestia` CLI (wallpaper and lock fast paths), `nvidia-smi` (GPU telemetry).
- **Python environment:** `.venv/` with `numpy`, `ollama`, `sounddevice`, `faster-whisper`, `pillow`, and `piper` (`.venv/bin/piper`), plus system `/usr/bin/python` with `gtk4`, `gtk4-layer-shell`, `python-gobject`, and `python-cairo` for `src/hud.py`.
- **Local models and audio assets:** `ollama pull qwen3.5:4b`, Whisper `small.en` (CPU `int8`, auto-fetched by `faster-whisper`), `assets/en_US-ryan-medium.onnx`, and `assets/navya_wake_1.wav`.

## Setup

### Option A: Single-File Release Wrapper (`.sh`)

Download `navya-v0.6.0.sh` and `navya-v0.6.0.sh.sha256` from the GitHub Releases page:

```fish
chmod +x navya-v0.6.0.sh
sha256sum -c navya-v0.6.0.sh.sha256
./navya-v0.6.0.sh
```

Useful wrapper flags: `--install` (default, installs to `~/.local/share/navya-linux` and `~/.local/bin`), `--run`, `--demo-hud`, `--check`, `--print-hypr`, `--dir <path>`, `--extract-only`, and `--uninstall`.

### Option B: From Source

1. Install the Polkit policy for screen locking:
```fish
   sudo install -m 644 config/com.navya.os-control.policy /usr/share/polkit-1/actions/com.navya.os-control.policy
```
2. Mark entry scripts executable:
```fish
   chmod +x scripts/toggle-navya.sh scripts/build-release-sh.sh src/navya.py src/hud.py src/trainer.py
```
3. Add the layer rules and `Super + Alt + C` bind to `~/.config/caelestia/hypr-user.lua` (adjust the path if installed outside `~/Projects/navya-linux`), then run `hyprctl reload && hyprctl configerrors`:
```lua
   hl.layer_rule({
       match = { namespace = "navya-hud" },
       blur = true,
       ignore_alpha = 0.2,
       no_anim = true,
   })

   hl.layer_rule({
       match = { namespace = "navya-glow" },
       blur = false,
       no_anim = true,
   })

   hl.bind(
       "SUPER + ALT + C",
       hl.dsp.exec_cmd(os.getenv("HOME") .. "/Projects/navya-linux/scripts/toggle-navya.sh"),
       { description = "Toggle Navya Voice Assistant" }
   )
```
4. Pull the model while a temporary loopback Ollama instance is running:
```fish
   bash -c "OLLAMA_HOST=127.0.0.1:11434 ollama serve >/dev/null 2>&1 & srv=\$!; trap \"kill \$srv 2>/dev/null; wait \$srv 2>/dev/null\" EXIT; for i in \$(seq 1 30); do ollama list >/dev/null 2>&1 && break; sleep 0.2; done; ollama pull qwen3.5:4b"
```

## Usage

- **Voice mode (full access by default):** Press `Super + Alt + C` to launch Navya; press `Super + Alt + C` again to abort and shut down.
  - *Built-in voice controls:* Say `stay awake` or `presentation mode` to pause the 45-second idle timeout (`auto sleep` to resume), `open YouTube` / `open WhatsApp` / `open Gemini` for verified new tabs in Brave Origin, and `go to sleep` or `goodbye` to exit cleanly.
- **HUD physics demo (no Ollama or mic needed):**
```fish
  /usr/bin/python src/hud.py --demo
```
- **Voice mode (read-only dry-run):**
```fish
  NAVYA_AGENT_READONLY=1 .venv/bin/python src/navya.py
```
- **Local Trainer Console (defaults to read-only per turn):**
```fish
  .venv/bin/python src/trainer.py
```
  Open the printed tokenized `http://127.0.0.1:8765/?token=...` URL (the browser strips the token from the address bar after loading). Press `Ctrl + C` in the terminal to stop the server and shut down Ollama if the trainer started it.

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `NAVYA_AGENT_READONLY` | `0` (in `src/agent.py`) | Set to `1` for dry-run logging without executing actions (Trainer UI overrides per message and defaults to read-only). |
| `NAVYA_AGENT_MODEL` | `qwen3.5:4b` | Ollama model used by `src/agent.py`. |
| `NAVYA_CHAT_MODEL` | `qwen3.5:4b` | Ollama model used for non-agent voice chat turns. |
| `NAVYA_MIC_DEVICE` | auto (`pipewire`/`default`) | Optional `sounddevice` input device index or name. |
| `NAVYA_TRAINER_PORT` | `8765` | Local loopback port for `src/trainer.py`. |
| `NAVYA_HOME` | auto-detected | Overrides the project directory used by `scripts/toggle-navya.sh` and installed launchers. |
| `NAVYA_HUD_EDGE` | `top` | Screen edge where the liquid-drop HUD spawns. |
| `NAVYA_GLOW_PALETTE` | default neon | Optional color palette preset for the `navya-glow` perimeter ribbon. |

## Security & Safety

- **Full-access caveat:** Enabling `run_shell`, `write_file`, and `pkexec` gives a 4B local model direct power to alter files, run commands, or trigger root auth prompts. Indirect prompt injection inside webpages, screenshots, or window titles remains a real risk—review `~/Downloads/navya_agent_audit.log` and use `Super + Alt + C` (or **Stop Run**) to abort unexpected loops.
- **Runtime isolation:** `$XDG_RUNTIME_DIR/navya/` is created `0700` with owner and non-symlink checks, holding `navya.lock` (`fcntl` exclusive lock), `runtime.log`, `ollama.log`, and `agent_screen.jpg` (`0600`).
- **Polkit separation:** Privileged actions (`run_admin_command` via `pkexec`, screen lock via fail-closed `pkcheck` reading `/proc/self/stat`) prompt through the session graphical Polkit agent; passwords are not stored or passed by the model.
- **Synthetic input blocklist:** `move_cursor`, `click_at`, `scroll_screen`, `type_text`, and `press_key` refuse input while focus is on `hyprpolkitagent`, `polkit`, `bitwarden`, `keepass`, `pinentry`, `hyprlock`, `swaylock`, or `caelestia-lock`.
- **Automatic config backups:** `write_file` copies any existing regular target file to `~/.local/state/navya/backups/` (`0600`, timestamped `.bak`) before overwriting.
- **Trainer Console hardening:** Loopback-only bind (`127.0.0.1`), random per-session token checked with `hmac.compare_digest`, `Host` and `Origin` validation, `Cache-Control: no-store`, `Content-Security-Policy`, and `textContent`-only DOM rendering.

## Local Data & Audit Log

All mutable state stays outside this Git repository:

- **Audit log:** `~/Downloads/navya_agent_audit.log` (`0600`, `O_NOFOLLOW`, basic regex redaction for `password`/`token`/`secret`/`api_key`/`otp`/`pin` assignments).
- **System memory:** `~/.local/state/navya/system_memory.json` (`0600` inside `0700` directory). Retains up to 40 lessons (last 8 injected), 25 workflows (last 6 injected), and 25 preferences (last 6 injected), capped at 2,200 characters per prompt.
- **File backups:** `~/.local/state/navya/backups/` (`0700` directory, `0600` `.bak` files).
- **Recent voice chat transcripts:** `chats/` (`0700`, keeps last 5 `0600` JSON files; keep excluded from Git).

## Known Limitations

- **English-only speech pipeline:** `qwen3.5:4b` supports multilingual text, but `faster-whisper` (`small.en`) and Kokoro-ONNX (`en_US-ryan-medium`) currently expect English (use Romanized Tenglish rather than Telugu script until swapping to multilingual Whisper and a Telugu Kokoro-ONNX voice).
- **Default idle timeout:** Voice mode sleeps after `IDLE_TIMEOUT = 45.0` seconds of silence unless paused with `stay awake` / `presentation mode` (changing the numeric default requires editing `IDLE_TIMEOUT` in `src/navya.py`).
- **Small vision model accuracy:** `qwen3.5:4b` handles coarse targets reasonably well, though small UI controls can miss and the agent runs up to `MAX_STEPS = 12` per request.
- **One Polkit agent per session:** Keep only one graphical Polkit agent running (for example `polkit-gnome-authentication-agent-1` or `hyprpolkitagent`), as launching a second typically conflicts.

## License

Copyright © 2026 Radha Krishna Reddy. **All Rights Reserved.**

This repository is public for portfolio, demonstration, and evaluation purposes. Unauthorized copying, redistribution, or commercial use without prior written permission is prohibited.

Interested in suggesting improvements or contributing? Feel free to open an Issue or submit a Pull Request on GitHub.
