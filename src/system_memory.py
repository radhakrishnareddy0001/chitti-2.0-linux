#!/usr/bin/env python3
import datetime
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

STATE_DIR = Path.home() / ".local" / "state" / "chitti"
MEMORY_FILE = STATE_DIR / "system_memory.json"
BACKUPS_DIR = STATE_DIR / "backups"

MAX_LESSONS = 40
MAX_WORKFLOWS = 25
MAX_PREFS = 25

KEY_BINARIES = (
    "brave-origin",
    "brave",
    "kitty",
    "obsidian",
    "libreoffice",
    "caelestia",
    "hyprctl",
    "wpctl",
    "grim",
    "wtype",
    "wlrctl",
    "pkexec",
    "systemctl",
    "pacman",
    "paru",
    "git",
    "python",
    "uv",
    "ollama",
    "nvidia-smi",
    "nmcli",
    "bluetoothctl",
)


def ensure_state_dirs():
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(STATE_DIR, 0o700)
    os.chmod(BACKUPS_DIR, 0o700)


def _default_memory():
    return {
        "updated_at": "",
        "system_facts": {},
        "learned_lessons": [],
        "workflows": [],
        "user_preferences": [],
    }


def _read_os_name():
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip(chr(34))
    except OSError:
        pass
    return platform.system()


def _quick_cmd(args, timeout=3):
    try:
        res = subprocess.run(
            args,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:
        pass
    return ""


class SystemMemory:
    def __init__(self, path=MEMORY_FILE):
        self.path = path
        ensure_state_dirs()
        self.data = self.load()

    def load(self):
        if not self.path.is_file() or self.path.is_symlink():
            return _default_memory()
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base = _default_memory()
                base.update(loaded)
                return base
        except (OSError, json.JSONDecodeError):
            pass
        return _default_memory()

    def save(self):
        ensure_state_dirs()
        self.data["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        payload = json.dumps(self.data, indent=2).encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self.path, flags, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)

    def discover_system(self, desktop_controller=None):
        config_root = Path.home() / ".config"
        config_dirs = []
        if config_root.is_dir():
            try:
                config_dirs = sorted(
                    p.name for p in config_root.iterdir() if p.is_dir() and not p.name.startswith(".")
                )[:30]
            except OSError:
                pass

        found_bins = [b for b in KEY_BINARIES if shutil.which(b)]
        pkg_count_raw = _quick_cmd(["pacman", "-Qq"], timeout=5)
        pkg_count = len(pkg_count_raw.splitlines()) if pkg_count_raw else 0

        mon_info = "unknown"
        lua_mode = False
        if desktop_controller is not None:
            mon_name, w, h = desktop_controller.get_focused_monitor()
            mon_label = mon_name or "default"
            mon_info = f"{mon_label} ({w}x{h} logical)"
            lua_mode = desktop_controller.lua_config

        facts = {
            "os": _read_os_name(),
            "kernel": platform.release(),
            "home": str(Path.home()),
            "login_shell": os.path.basename(os.environ.get("SHELL", "unknown")),
            "command_runner_shell": "/usr/bin/bash",
            "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "Hyprland"),
            "hyprland_lua_config": lua_mode,
            "monitor": mon_info,
            "installed_packages_count": pkg_count,
            "available_tools": found_bins,
            "config_directories": config_dirs,
            "chitti_project_dir": str(Path(__file__).resolve().parent.parent),
            "backups_dir": str(BACKUPS_DIR),
        }
        self.data["system_facts"] = facts
        self.save()
        return facts

    def remember(self, category, note):
        clean_note = " ".join(str(note or "").split()).strip()[:260]
        if not clean_note:
            return False, "Empty memory note."
        cat = str(category or "lesson").strip().lower()
        if cat in ("workflow", "recipe", "step"):
            key, cap = "workflows", MAX_WORKFLOWS
        elif cat in ("pref", "preference", "user"):
            key, cap = "user_preferences", MAX_PREFS
        else:
            key, cap = "learned_lessons", MAX_LESSONS

        items = self.data.setdefault(key, [])
        if clean_note not in items:
            items.append(clean_note)
            if len(items) > cap:
                self.data[key] = items[-cap:]
            self.save()
        return True, f"Saved to {key}: {clean_note}"

    def forget(self, keyword):
        kw = str(keyword or "").strip().lower()
        if not kw:
            return 0
        removed = 0
        for key in ("learned_lessons", "workflows", "user_preferences"):
            old_list = self.data.get(key, [])
            new_list = [item for item in old_list if kw not in item.lower()]
            removed += len(old_list) - len(new_list)
            self.data[key] = new_list
        if removed:
            self.save()
        return removed

    def render_context(self):
        if not self.data.get("system_facts"):
            return "System memory is empty. Call learn_system on first exploration."

        facts = self.data.get("system_facts", {})
        tools_str = ", ".join(facts.get("available_tools", [])[:20])
        cfgs_str = ", ".join(facts.get("config_directories", [])[:20])
        f_os = facts.get("os", "unknown")
        f_kern = facts.get("kernel", "unknown")
        f_desk = facts.get("desktop", "Hyprland")
        f_lua = facts.get("hyprland_lua_config", False)
        f_home = facts.get("home", "")
        f_lsh = facts.get("login_shell", "unknown")
        f_rsh = facts.get("command_runner_shell", "/usr/bin/bash")
        f_mon = facts.get("monitor", "unknown")
        f_pkgs = facts.get("installed_packages_count", 0)
        lines = [
            "KNOWN SYSTEM MEMORY (learned locally, persists across sessions):",
            f"- OS: {f_os} | Kernel: {f_kern} | Desktop: {f_desk} (lua_config={f_lua})",
            f"- Home: {f_home} | User shell: {f_lsh} | run_shell uses: {f_rsh}",
            f"- Monitor: {f_mon} | Packages: {f_pkgs}",
            f"- Available tools: {tools_str}",
            f"- ~/.config dirs: {cfgs_str}",
        ]
        lessons = self.data.get("learned_lessons", [])[-8:]
        if lessons:
            lines.append("- Learned lessons:")
            for item in lessons:
                lines.append(f"  * {item}")
        workflows = self.data.get("workflows", [])[-6:]
        if workflows:
            lines.append("- Proven workflows:")
            for item in workflows:
                lines.append(f"  * {item}")
        prefs = self.data.get("user_preferences", [])[-6:]
        if prefs:
            lines.append("- Admin preferences:")
            for item in prefs:
                lines.append(f"  * {item}")
        return "\n".join(lines)[:2200]
