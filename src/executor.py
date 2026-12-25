#!/usr/bin/env python3
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
WORD_TO_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def run_cmd(args, timeout=10):
    try:
        return subprocess.run(
            args,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def get_pkcheck_process_arg():
    pid = os.getpid()
    uid = os.getuid()
    try:
        stat_data = Path("/proc/self/stat").read_text(encoding="utf-8")
        after_comm = stat_data.rsplit(")", 1)[1].split()
        start_time = after_comm[19]
        if not start_time.isdigit():
            return None
        return f"{pid},{start_time},{uid}"
    except Exception:
        return None


def authorize_polkit(action_id, hud, prompt_text):
    proc_arg = get_pkcheck_process_arg()
    if proc_arg is None:
        return False
    hud.send(state="auth", label="Admin Auth...", caption=prompt_text)
    res = run_cmd(
        [
            "pkcheck",
            "--action-id",
            action_id,
            "--process",
            proc_arg,
            "--allow-user-interaction",
        ],
        timeout=60,
    )
    return res.returncode == 0


def find_wallpapers():
    candidates = []
    for folder in (
        Path.home() / "Pictures" / "Wallpapers",
        Path.home() / "Wallpapers",
    ):
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.is_file() and path.suffix.lower() in IMAGE_EXTS:
                    candidates.append(path)
    return candidates


def change_random_wallpaper():
    if not shutil.which("caelestia"):
        return False, "Caelestia CLI was not found on this system, Admin."

    res = run_cmd(["caelestia", "wallpaper", "-r"], timeout=12)
    if res.returncode == 0:
        return True, "Wallpaper changed to a random image, Admin."

    walls = find_wallpapers()
    if not walls:
        return False, "I could not find any wallpapers in Pictures/Wallpapers or Wallpapers, Admin."

    chosen = random.choice(walls)
    res2 = run_cmd(["caelestia", "wallpaper", "-f", str(chosen)], timeout=12)
    if res2.returncode == 0:
        return True, f"Wallpaper updated to {chosen.stem}, Admin."

    err = (res2.stderr or res.stderr or "unknown error").strip().splitlines()
    reason = err[-1] if err else "unknown error"
    return False, f"Wallpaper change failed, Admin. {reason}"


def set_volume(percent):
    clamped = max(0, min(100, int(percent)))
    res = run_cmd(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{clamped}%"])
    if res.returncode == 0:
        return True, f"Volume set to {clamped} percent, Admin."
    return False, "I could not adjust the audio volume, Admin."


def adjust_volume(delta):
    sign = "+" if delta > 0 else "-"
    step = abs(int(delta))
    res = run_cmd(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{step}%{sign}"])
    if res.returncode == 0:
        direction = "increased" if delta > 0 else "decreased"
        return True, f"Volume {direction} by {step} percent, Admin."
    return False, "I could not adjust the audio volume, Admin."


def set_mute(muted):
    flag = "1" if muted else "0"
    res = run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag])
    if res.returncode == 0:
        return True, ("Audio muted, Admin." if muted else "Audio unmuted, Admin.")
    return False, "I could not change mute state, Admin."


def switch_workspace(num):
    res = run_cmd(["hyprctl", "dispatch", "workspace", str(num)])
    if res.returncode == 0:
        return True, f"Switched to workspace {num}, Admin."
    return False, f"I could not switch to workspace {num}, Admin."


def get_system_stats():
    parts = []
    gpu = run_cmd(
        [
            "nvidia-smi",
            "--query-gpu=temperature.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits",
        ]
    )
    if gpu.returncode == 0 and gpu.stdout.strip():
        vals = [v.strip() for v in gpu.stdout.strip().splitlines()[0].split(",")]
        if len(vals) == 3:
            parts.append(f"RTX 3050 is at {vals[0]} degrees Celsius using {vals[1]} of {vals[2]} megabytes of VRAM")

    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, rest = line.split(":", 1)
            mem[key] = int(rest.strip().split()[0])
        total_gb = mem["MemTotal"] / (1024 * 1024)
        used_gb = (mem["MemTotal"] - mem["MemAvailable"]) / (1024 * 1024)
        parts.append(f"RAM usage is {used_gb:.1f} of {total_gb:.1f} gigabytes")
    except Exception:
        pass

    if not parts:
        return False, "I could not read your hardware stats right now, Admin."
    return True, "Admin, " + " and ".join(parts) + "."


def lock_screen_gated(hud):
    ok = authorize_polkit(
        "com.chitti.os-control.lock",
        hud,
        "Enter your system password to lock the screen.",
    )
    if not ok:
        return "reply", "Authorization denied, Admin. Screen was not locked."

    if shutil.which("caelestia"):
        res = run_cmd(["caelestia", "shell", "lock", "lock"])
        if res.returncode == 0:
            return "exit", "Locking your screen, Admin."

    res = run_cmd(["loginctl", "lock-session"])
    if res.returncode == 0:
        return "exit", "Locking your screen, Admin."
    return "reply", "Password accepted, Admin, but the lock command failed."


def route_command(user_text, hud):
    text = re.sub(r"[^a-z0-9 ]+", " ", user_text.lower())
    text = re.sub(r"\s+", " ", text).strip()

    # 1. Zero-Trust Polkit-Gated Lock Screen
    if "lock" in text and any(w in text for w in ("screen", "system", "laptop", "pc", "computer", "session")):
        return lock_screen_gated(hud)

    # 2. Wallpaper Control (Caelestia native)
    if "wallpaper" in text or "background" in text:
        if any(w in text for w in ("change", "random", "switch", "next", "new", "set", "update")):
            _, msg = change_random_wallpaper()
            return "reply", msg

    # 3. Audio Volume & Mute
    if "unmute" in text:
        _, msg = set_mute(False)
        return "reply", msg
    if re.search(r"\bmute\b", text):
        _, msg = set_mute(True)
        return "reply", msg
    if "volume" in text:
        m = re.search(r"\b(\d{1,3})\b", text)
        if m:
            _, msg = set_volume(int(m.group(1)))
            return "reply", msg
        if any(w in text for w in ("up", "increase", "raise", "higher", "louder")):
            _, msg = adjust_volume(10)
            return "reply", msg
        if any(w in text for w in ("down", "decrease", "lower", "quieter")):
            _, msg = adjust_volume(-10)
            return "reply", msg

    # 4. Hyprland Workspace Switch
    ws_match = re.search(r"\bworkspace\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", text)
    if ws_match:
        raw = ws_match.group(1)
        num = int(raw) if raw.isdigit() else WORD_TO_NUM[raw]
        _, msg = switch_workspace(num)
        return "reply", msg

    # 5. Live Hardware Probes (Read-Before-Speak)
    has_file_op = bool(re.search(r"\b(delete|remove|move|rename|copy|slash|file|folder|directory)\b", text))
    is_hw_probe = bool(re.search(r"\b(gpu|vram|temperature|(?:gpu|cpu|system|laptop)\s+temp|ram\s+usage|memory\s+usage|system\s+stats|system\s+status)\b", text))
    if is_hw_probe and not has_file_op:
        _, msg = get_system_stats()
        return "reply", msg

    return None, None
