#!/usr/bin/env python3
import datetime
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path

from system_memory import BACKUPS_DIR, ensure_state_dirs

try:
    from PIL import Image
except ImportError:
    Image = None

AUDIT_LOG_PATH = Path.home() / "Downloads" / "chitti_agent_audit.log"

SENSITIVE_WINDOW_TERMS = (
    "hyprpolkitagent",
    "polkit",
    "bitwarden",
    "keepass",
    "pinentry",
    "hyprlock",
    "swaylock",
    "caelestia-lock",
    "zenity",
)

TERMINAL_WINDOW_TERMS = (
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "konsole",
    "ghostty",
    "gnome-terminal",
    "xfce4-terminal",
    "xterm",
    "urxvt",
    "tilix",
    "terminator",
    "rio",
)

# Read-only commands allowed to auto-run without confirmation (NO cat/head).
SAFE_SHELL_BINS = frozenset({
    "ls",
    "df",
    "du",
    "free",
    "uptime",
    "ps",
    "pwd",
    "whoami",
    "uname",
    "nvidia-smi",
})

# Destructive binaries always blocked in command position.
BLOCKED_SHELL_BINS = frozenset({
    "rm",
    "dd",
    "shred",
    "wipefs",
    "fdisk",
    "parted",
})

SHELL_WRAPPER_BINS = frozenset({
    "sudo",
    "pkexec",
    "doas",
    "env",
    "command",
    "nohup",
    "nice",
    "ionice",
    "time",
})

SHELL_METACHARS = set(";|&<>`$\n\r()")
SHELL_GLOBCHARS = set("*?[")

HOME_DIR = Path.home()
PROTECTED_DIRS = (
    HOME_DIR / ".ssh",
    HOME_DIR / ".gnupg",
    HOME_DIR / ".config" / "BraveSoftware",
    HOME_DIR / ".config" / "google-chrome",
    HOME_DIR / ".config" / "chromium",
    HOME_DIR / ".mozilla",
    HOME_DIR / ".config" / "gh",
    HOME_DIR / ".aws",
    HOME_DIR / ".kube",
    HOME_DIR / ".local" / "share" / "keyrings",
)
PROTECTED_FILES = (
    HOME_DIR / ".netrc",
    HOME_DIR / ".git-credentials",
)

ALLOWED_APPS = {
    "brave": [
        ["brave-origin"],
        ["brave"],
        ["brave-browser"],
        ["brave-browser-stable"],
        ["brave-origin-stable"],
        ["flatpak", "run", "com.brave.Browser"],
    ],
    "brave-origin": [["brave-origin"], ["brave-origin-stable"]],
    "brave origin": [["brave-origin"], ["brave-origin-stable"]],
    "browser": [
        ["brave-origin"],
        ["brave"],
        ["brave-browser"],
        ["brave-browser-stable"],
        ["brave-origin-stable"],
        ["flatpak", "run", "com.brave.Browser"],
    ],
    "kitty": [["kitty"]],
    "terminal": [["kitty"]],
    "obsidian": [["obsidian"]],
    "files": [["nautilus"], ["dolphin"], ["thunar"]],
    "libreoffice": [["libreoffice"]],
}

MODIFIER_MAP = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "super": "logo",
    "logo": "logo",
    "win": "logo",
    "meta": "logo",
    "altgr": "altgr",
}

KEY_NAME_MAP = {
    "super": "Super_L",
    "return": "Return",
    "enter": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "space": "space",
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "home": "Home",
    "end": "End",
    "page_up": "Page_Up",
    "page_down": "Page_Down",
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4",
    "f5": "F5", "f6": "F6", "f7": "F7", "f8": "F8",
    "f9": "F9", "f10": "F10", "f11": "F11", "f12": "F12",
}

BLOCKED_KEY_COMBOS = frozenset({
    (frozenset({"logo"}), "return"),
    (frozenset({"logo", "shift"}), "return"),
    (frozenset({"logo"}), "t"),
    (frozenset({"ctrl", "alt"}), "t"),
    (frozenset(), "delete"),
    (frozenset({"shift"}), "delete"),
    (frozenset({"ctrl", "alt"}), "delete"),
    (frozenset({"logo", "alt"}), "c"),
})

SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|otp|pin)\s*([:=])\s*\S+"
)


def redact_text(value):
    return SECRET_PATTERN.sub(r"\1\2[REDACTED]", str(value))


def is_secret_path(raw_path):
    # Check both raw and symlink-resolved paths against protected secret locations.
    txt = str(raw_path or "").strip()
    if not txt:
        return False, ""
    expanded = Path(os.path.expanduser(os.path.expandvars(txt)))
    candidates = []
    try:
        candidates.append(Path(os.path.abspath(expanded)))
    except OSError:
        pass
    try:
        candidates.append(expanded.resolve(strict=False))
    except OSError:
        pass
    for cand in candidates:
        for pdir in PROTECTED_DIRS:
            for target_dir in (pdir, pdir.resolve(strict=False)):
                try:
                    if cand == target_dir or cand.is_relative_to(target_dir):
                        return True, str(pdir)
                except ValueError:
                    pass
        for pfile in PROTECTED_FILES:
            if cand == pfile or cand == pfile.resolve(strict=False):
                return True, str(pfile)
    return False, ""


def _extract_command_token(tokens):
    # Return (basename, remaining_tokens) skipping VAR=val and wrapper binaries.
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):
            i += 1
            continue
        base = os.path.basename(tok)
        if base in SHELL_WRAPPER_BINS:
            i += 1
            while i < len(tokens) and tokens[i].startswith("-"):
                i += 1
            continue
        return base, tokens[i + 1 :]
    return "", []


def classify_shell_command(cmd_str):
    # Classify a shell command into (run|ask|block, reason).
    raw = str(cmd_str or "").strip()
    if not raw:
        return "block", "Empty command."

    segments = re.split(r"(?:&&|\|\||[;|\n\r])", raw)
    for seg in segments:
        seg = seg.strip()
        if not seg:
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            return "ask", "Unbalanced quotes or complex shell syntax; requires confirmation."
        if not tokens:
            continue
        base, rest = _extract_command_token(tokens)
        if base in BLOCKED_SHELL_BINS or base.startswith("mkfs"):
            return "block", f"Destructive command blocked ({base})."
        if base == "find" and any(t == "-delete" for t in rest):
            return "block", "Destructive find -delete blocked."
        for arg in tokens[1:]:
            if not arg.startswith("-"):
                secret, matched = is_secret_path(arg)
                if secret:
                    return "block", f"Access to protected secret path blocked ({matched})."

    if any(ch in SHELL_METACHARS for ch in raw) or any(ch in SHELL_GLOBCHARS for ch in raw):
        return "ask", "Shell metacharacters or globs require Admin approval."

    try:
        parts = shlex.split(raw)
    except ValueError:
        return "ask", "Complex shell syntax requires Admin approval."

    if not parts:
        return "block", "Empty command."

    first_base = os.path.basename(parts[0])
    if first_base in SAFE_SHELL_BINS:
        for arg in parts[1:]:
            if not arg.startswith("-"):
                secret, matched = is_secret_path(arg)
                if secret:
                    return "block", f"Access to protected secret path blocked ({matched})."
        return "run", f"Safe read-only command ({first_base})."

    return "ask", f"Command {first_base} requires Admin approval."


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


class AuditLogger:
    def __init__(self, path=AUDIT_LOG_PATH):
        self.path = path

    def _append(self, text):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass

    def start_session(self, user_prompt, readonly):
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        bwrap_tag = " + BWRAP SANDBOX" if os.environ.get("CHITTI_BWRAP_TEST", "0").strip() == "1" else ""
        mode = "READ-ONLY (dry-run)" if readonly else f"GUARDED (3-tier shell + Zenity + pkexec{bwrap_tag})"
        eq_bar = "=" * 72
        dash_bar = "-" * 72
        block = (
            f"\n{eq_bar}\n"
            f"[{ts}] SESSION START | MODE: {mode}\n"
            f"Admin Prompt: {redact_text(user_prompt)}\n"
            f"{dash_bar}\n"
        )
        self._append(block)

    def log_step(self, step, max_steps, tool_name, args, active_win, status, result):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        safe_args = redact_text(json.dumps(args, ensure_ascii=True))[:400]
        safe_res = redact_text(result).replace("\n", " ")[:400]
        win_cls = active_win.get("class", "?")
        win_title = active_win.get("title", "?")[:60]
        line = (
            f"[{ts}] Step {step}/{max_steps} | {status:<8} | {tool_name}\n"
            f"    Args:   {safe_args}\n"
            f"    Window: {win_cls} | {win_title}\n"
            f"    Result: {safe_res}\n"
        )
        self._append(line)

    def end_session(self, reason):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._append(f"[{ts}] SESSION END: {redact_text(reason)}\n")


class DesktopController:
    def __init__(self, runtime_dir, logger, readonly=False, stop_event=None):
        self.runtime_dir = runtime_dir
        self.logger = logger
        self.readonly = readonly
        self.stop_event = stop_event
        self.lua_config = self._detect_lua_config()
        self._confirming = False

    def _detect_lua_config(self):
        res = run_cmd(["hyprctl", "status"], timeout=3)
        return res.returncode == 0 and "lua" in (res.stdout or "").lower()

    def _stopped(self):
        return self.stop_event is not None and self.stop_event.is_set()

    def _hypr_json(self, subcmd):
        res = run_cmd(["hyprctl", subcmd, "-j"], timeout=4)
        if res.returncode != 0 or not res.stdout.strip():
            return None
        try:
            return json.loads(res.stdout)
        except json.JSONDecodeError:
            return None

    def get_active_window_info(self):
        data = self._hypr_json("activewindow")
        if not isinstance(data, dict):
            return {"class": "unknown", "title": "unknown", "address": ""}
        return {
            "class": str(data.get("class") or ""),
            "title": str(data.get("title") or ""),
            "address": str(data.get("address") or ""),
        }

    def list_windows_info(self):
        data = self._hypr_json("clients")
        if not isinstance(data, list):
            return []
        windows = []
        for item in data:
            ws = item.get("workspace") or {}
            windows.append(
                {
                    "address": str(item.get("address") or ""),
                    "class": str(item.get("class") or ""),
                    "title": str(item.get("title") or "")[:80],
                    "workspace": ws.get("id", "?"),
                }
            )
        return windows

    def get_focused_monitor(self):
        monitors = self._hypr_json("monitors")
        if isinstance(monitors, list):
            for mon in monitors:
                if mon.get("focused"):
                    scale = float(mon.get("scale") or 1.0)
                    w = int(round(float(mon.get("width", 1920)) / max(scale, 0.5)))
                    h = int(round(float(mon.get("height", 1080)) / max(scale, 0.5)))
                    return str(mon.get("name") or ""), w, h
        return "", 1920, 1080

    def is_sensitive_window(self, win_info=None):
        info = win_info or self.get_active_window_info()
        cls_val = info.get("class", "")
        title_val = info.get("title", "")
        combined = f"{cls_val} {title_val}".lower()
        for term in SENSITIVE_WINDOW_TERMS:
            if term in combined:
                return True, term.strip()
        return False, ""

    def is_terminal_window(self, win_info=None):
        info = win_info or self.get_active_window_info()
        cls_val = info.get("class", "").lower()
        for term in TERMINAL_WINDOW_TERMS:
            if term in cls_val:
                return True, term
        return False, ""

    def confirm_action(self, title, body, timeout=30):
        # Fail-closed Zenity confirmation dialog (default Cancel, 30s timeout, --no-markup).
        if self._stopped():
            return False, "Aborted by Admin kill switch."
        if self.readonly:
            return False, "Read-only mode active (CHITTI_AGENT_READONLY=1)."
        if not shutil.which("zenity"):
            return False, "zenity is not installed (failing closed)."
        safe_body = str(body or "").strip()[:1200]
        cmd = [
            "zenity",
            "--question",
            f"--title={title}",
            f"--text={safe_body}",
            "--no-markup",
            "--default-cancel",
            f"--timeout={int(timeout)}",
        ]
        self._confirming = True
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            _, stderr = proc.communicate(timeout=int(timeout) + 5)
            if proc.returncode == 0:
                return True, "Approved by Admin."
            if proc.returncode == 5:
                return False, f"Confirmation timed out after {int(timeout)}s (denied)."
            if proc.returncode == 1:
                return False, "Denied by Admin."
            err_msg = (stderr or "").strip()[:200] or "denied"
            return False, f"Confirmation dialog failed (exit={proc.returncode}): {err_msg}."
        except subprocess.TimeoutExpired:
            if proc is not None:
                self._kill_proc_group(proc)
            return False, f"Confirmation timed out after {int(timeout)}s (denied)."
        except KeyboardInterrupt:
            if proc is not None:
                self._kill_proc_group(proc)
            raise
        except Exception as exc:
            return False, f"Confirmation dialog error (denied): {exc}"
        finally:
            self._confirming = False

    def capture_screenshot(self):
        if not shutil.which("grim"):
            return None, "grim is not installed."
        mon_name, logical_w, logical_h = self.get_focused_monitor()
        shot_path = self.runtime_dir / "agent_screen.jpg"
        args = ["grim", "-t", "jpeg", "-q", "75"]
        if mon_name:
            args.extend(["-o", mon_name])
        args.append(str(shot_path))
        res = run_cmd(args, timeout=6)
        if res.returncode != 0 or not shot_path.is_file():
            err = (res.stderr or "unknown").strip()
            return None, f"Screenshot failed: {err}"
        if Image is not None:
            try:
                with Image.open(shot_path) as img:
                    if img.width > 1280:
                        ratio = 1280.0 / float(img.width)
                        new_h = max(1, int(round(img.height * ratio)))
                        resized = img.resize((1280, new_h), Image.Resampling.LANCZOS)
                        resized.save(shot_path, "JPEG", quality=75)
            except Exception:
                pass
        os.chmod(shot_path, 0o600)
        mon_label = mon_name or "default"
        msg = (
            f"Captured focused monitor {mon_label}. "
            f"Logical coordinate space: {logical_w}x{logical_h} "
            f"(valid x: 0..{logical_w - 1}, y: 0..{logical_h - 1})."
        )
        return str(shot_path), msg

    def _guard_live(self, check_sensitive=True, check_terminal=False):
        if self._stopped():
            return "BLOCKED", "Aborted by Admin kill switch."
        if self.readonly:
            return "DRY_RUN", "Read-only mode active (CHITTI_AGENT_READONLY=1)."
        if check_sensitive:
            if self._confirming:
                return "BLOCKED", "Refused synthetic input while confirmation dialog is open."
            win_info = self.get_active_window_info()
            blocked, term = self.is_sensitive_window(win_info)
            if blocked:
                return "BLOCKED", f"Refused synthetic input while sensitive window is focused ({term})."
            if check_terminal:
                is_term, term_name = self.is_terminal_window(win_info)
                if is_term:
                    return (
                        "BLOCKED",
                        f"Refused synthetic keyboard input while terminal ({term_name}) is focused. Use run_shell instead.",
                    )
        return "OK", ""

    def _kill_tagged_descendants(self, job_id):
        # Terminate same-UID processes (including setsid-detached children) tagged with CHITTI_JOB_ID.
        needle = f"CHITTI_JOB_ID={job_id}\x00".encode("utf-8")
        my_uid = os.getuid()
        my_pid = os.getpid()
        targets = []
        proc_root = Path("/proc")
        try:
            for entry in proc_root.iterdir():
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                if pid == my_pid:
                    continue
                try:
                    if entry.stat().st_uid != my_uid:
                        continue
                    if needle in (entry / "environ").read_bytes():
                        targets.append(pid)
                except OSError:
                    continue
        except OSError:
            return
        for pid in targets:
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        if targets:
            time.sleep(0.3)
            for pid in targets:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass

    def _kill_proc_group(self, proc, job_id=None):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        except (ProcessLookupError, PermissionError):
            pass
        if job_id:
            self._kill_tagged_descendants(job_id)

    def _build_bwrap_cmd(self, cmd_str):
        if not shutil.which("bwrap"):
            return None, "bwrap is not installed."
        sandbox_raw = os.environ.get("CHITTI_BWRAP_DIR", "").strip()
        sandbox_dir = Path(os.path.expanduser(sandbox_raw)) if sandbox_raw else (HOME_DIR / "chitti-sandbox")
        sandbox_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(sandbox_dir, 0o700)

        args = [
            "bwrap",
            "--ro-bind", "/", "/",
            "--ro-bind", str(HOME_DIR), str(HOME_DIR),
            "--dev", "/dev",
            "--proc", "/proc",
            "--tmpfs", "/tmp",
            "--bind", str(sandbox_dir), str(sandbox_dir),
            "--chdir", str(sandbox_dir),
            "--unshare-net",
            "--new-session",
            "--die-with-parent",
        ]
        for pdir in PROTECTED_DIRS:
            if pdir.exists():
                args.extend(["--tmpfs", str(pdir)])
        for pfile in PROTECTED_FILES:
            if pfile.is_file():
                args.extend(["--ro-bind", "/dev/null", str(pfile)])
        args.extend(["/usr/bin/bash", "-c", cmd_str])
        return args, ""

    def run_shell(self, command, timeout=30):
        cmd_str = str(command or "").strip()
        if not cmd_str:
            return "ERROR", "Empty command."

        tier, reason = classify_shell_command(cmd_str)
        if tier == "block":
            return "BLOCKED", reason

        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would run bash command ({tier}): {cmd_str}. {msg}"

        if tier == "ask":
            approved, confirm_msg = self.confirm_action(
                "Chitti: Confirm Shell Command",
                f"Allow this shell command?\n\n{cmd_str}\n\nReason: {reason}",
                timeout=30,
            )
            if not approved:
                return "BLOCKED", confirm_msg

        try:
            limit = max(1, min(120, int(timeout)))
        except (TypeError, ValueError):
            limit = 30

        bwrap_mode = os.environ.get("CHITTI_BWRAP_TEST", "0").strip() == "1"
        if bwrap_mode:
            argv, bwrap_err = self._build_bwrap_cmd(cmd_str)
            if argv is None:
                return "ERROR", bwrap_err
        else:
            argv = ["/usr/bin/bash", "-lc", cmd_str]

        job_id = uuid.uuid4().hex
        env = os.environ.copy()
        env["CHITTI_JOB_ID"] = job_id

        proc = None
        try:
            proc = subprocess.Popen(
                argv,
                shell=False,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            stdout, stderr = proc.communicate(timeout=limit)
            parts = []
            if stdout and stdout.strip():
                parts.append(f"STDOUT: {stdout.strip()[:1400]}")
            if stderr and stderr.strip():
                parts.append(f"STDERR: {stderr.strip()[:600]}")
            body = " | ".join(parts) if parts else "(no output)"
            tag = "EXECUTED" if proc.returncode == 0 else "ERROR"
            return tag, f"exit={proc.returncode} | {body}"
        except subprocess.TimeoutExpired:
            if proc is not None:
                self._kill_proc_group(proc, job_id)
            return "ERROR", f"Command timed out after {limit}s and was killed."
        except KeyboardInterrupt:
            if proc is not None:
                self._kill_proc_group(proc, job_id)
            raise
        except Exception as exc:
            return "ERROR", str(exc)

    def run_admin_command(self, command, timeout=90):
        cmd_str = str(command or "").strip()
        if not cmd_str:
            return "ERROR", "Empty admin command."
        if not shutil.which("pkexec"):
            return "ERROR", "pkexec is not installed."

        tier, reason = classify_shell_command(cmd_str)
        if tier == "block":
            return "BLOCKED", reason

        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would request admin auth via pkexec for: {cmd_str}. {msg}"

        approved, confirm_msg = self.confirm_action(
            "Chitti: Confirm Admin (Root) Command",
            (
                f"Run this command as ROOT via pkexec?\n\n{cmd_str}\n\n"
                "Note: Once authenticated as root, Super+Alt+C cannot stop the root process."
            ),
            timeout=30,
        )
        if not approved:
            return "BLOCKED", confirm_msg

        try:
            limit = max(10, min(180, int(timeout)))
        except (TypeError, ValueError):
            limit = 90

        proc = None
        try:
            proc = subprocess.Popen(
                ["pkexec", "/usr/bin/bash", "-c", cmd_str],
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            stdout, stderr = proc.communicate(timeout=limit)
            if proc.returncode == 126:
                return "BLOCKED", "Admin authentication dialog dismissed by Admin (exit=126)."
            if proc.returncode == 127:
                err_txt = (stderr or "authorization denied or no polkit agent running").strip()[:400]
                return "BLOCKED", f"Admin auth failed (exit=127): {err_txt}"
            parts = []
            if stdout and stdout.strip():
                parts.append(f"STDOUT: {stdout.strip()[:1400]}")
            if stderr and stderr.strip():
                parts.append(f"STDERR: {stderr.strip()[:600]}")
            body = " | ".join(parts) if parts else "(no output)"
            tag = "EXECUTED" if proc.returncode == 0 else "ERROR"
            return tag, f"exit={proc.returncode} | {body}"
        except subprocess.TimeoutExpired:
            if proc is not None:
                self._kill_proc_group(proc)
            return "ERROR", f"Admin command timed out after {limit}s (root child may still need manual stop)."
        except KeyboardInterrupt:
            if proc is not None:
                self._kill_proc_group(proc)
            raise
        except Exception as exc:
            return "ERROR", str(exc)

    def list_dir(self, path="~"):
        secret, matched = is_secret_path(path)
        if secret:
            return "BLOCKED", f"Refused to list protected secret directory: {matched}"
        target = Path(os.path.expanduser(str(path or "~")))
        if not target.exists():
            return "ERROR", f"Path does not exist: {target}"
        if not target.is_dir():
            return "ERROR", f"Not a directory: {target}"
        try:
            entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            names = [(p.name + "/" if p.is_dir() else p.name) for p in entries[:100]]
            suffix = f" ... (+{len(entries) - 100} more)" if len(entries) > 100 else ""
            return "OBSERVE", ", ".join(names) + suffix
        except OSError as exc:
            return "ERROR", str(exc)

    def read_file(self, path, max_chars=5000):
        secret, matched = is_secret_path(path)
        if secret:
            return "BLOCKED", f"Refused to read protected secret path: {matched}"
        target = Path(os.path.expanduser(str(path or "")))
        if not target.is_file():
            return "ERROR", f"File not found: {target}"
        try:
            limit = max(200, min(12000, int(max_chars)))
        except (TypeError, ValueError):
            limit = 5000
        try:
            data = target.read_text(encoding="utf-8", errors="replace")
            if len(data) > limit:
                return "OBSERVE", data[:limit] + f"\n... [truncated, total {len(data)} chars]"
            return "OBSERVE", data
        except OSError as exc:
            return "ERROR", str(exc)

    def write_file(self, path, content):
        if not str(path or "").strip():
            return "ERROR", "Empty file path."
        secret, matched = is_secret_path(path)
        if secret:
            return "BLOCKED", f"Refused to write protected secret path: {matched}"
        target = Path(os.path.expanduser(str(path or "")))
        if target.is_symlink():
            return "BLOCKED", f"Refused to write through symlink: {target}"
        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would write {len(str(content))} chars to {target}. {msg}"

        text_content = str(content)
        approved, confirm_msg = self.confirm_action(
            "Chitti: Confirm File Write",
            f"Write {len(text_content)} characters to:\n{target}\n\nPreview:\n{text_content[:300]}",
            timeout=30,
        )
        if not approved:
            return "BLOCKED", confirm_msg

        backup_note = "new file (no backup needed)"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                ensure_state_dirs()
                ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_name = f"{target.name}.{ts}.bak"
                backup_path = BACKUPS_DIR / backup_name
                shutil.copy2(target, backup_path)
                os.chmod(backup_path, 0o600)
                backup_note = f"backup={backup_path}"
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(target, flags, 0o644)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text_content)
            return "EXECUTED", f"Wrote {len(text_content)} chars to {target} ({backup_note})."
        except OSError as exc:
            return "ERROR", str(exc)

    def switch_workspace(self, workspace):
        try:
            ws = int(workspace)
        except (TypeError, ValueError):
            return "ERROR", "Invalid workspace number."
        if not (1 <= ws <= 10):
            return "ERROR", "Workspace must be between 1 and 10."
        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would switch to workspace {ws}. {msg}"
        if self.lua_config:
            cmd = ["hyprctl", "dispatch", f"hl.dsp.focus({{ workspace = \"{ws}\" }})"]
        else:
            cmd = ["hyprctl", "dispatch", "workspace", str(ws)]
        res = run_cmd(cmd, timeout=5)
        if res.returncode == 0:
            return "EXECUTED", f"Switched to workspace {ws}."
        return "ERROR", (res.stderr or res.stdout or "hyprctl failed").strip()

    def focus_window(self, query):
        q = str(query or "").strip().lower()
        if not q:
            return "ERROR", "Empty window query."
        windows = self.list_windows_info()
        target = next((w for w in windows if q in w["class"].lower()), None)
        if target is None:
            target = next((w for w in windows if q in w["title"].lower()), None)
        if target is None:
            return "ERROR", f"No open window matched {query}."
        addr = target["address"]
        if not re.fullmatch(r"0x[0-9a-fA-F]+", addr):
            return "ERROR", "Matched window had an invalid address format."
        t_cls = target["class"]
        t_title = target["title"]
        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would focus window {t_cls} ({addr}). {msg}"
        if self.lua_config:
            cmd = ["hyprctl", "dispatch", f"hl.dsp.focus({{ window = \"address:{addr}\" }})"]
        else:
            cmd = ["hyprctl", "dispatch", "focuswindow", f"address:{addr}"]
        res = run_cmd(cmd, timeout=5)
        if res.returncode == 0:
            return "EXECUTED", f"Focused {t_cls} ({t_title})."
        return "ERROR", (res.stderr or res.stdout or "focus failed").strip()

    def _resolve_app_cmd(self, candidates):
        for cmd in candidates:
            if cmd[0] == "flatpak" and len(cmd) == 3 and cmd[1] == "run":
                if shutil.which("flatpak"):
                    chk = run_cmd(["flatpak", "info", cmd[2]], timeout=4)
                    if chk.returncode == 0:
                        return cmd
            elif shutil.which(cmd[0]):
                return cmd
        return None

    def launch_app(self, app_name):
        key = str(app_name or "").strip().lower()
        raw = str(app_name or "").strip()
        norm_key = re.sub(r"[^a-z0-9 ]+", "", key)
        url_match = re.search(r"(https?://\S+)", raw)
        target_url = url_match.group(1).rstrip(").,;" + chr(34) + chr(39)) if url_match else None
        if target_url is None:
            if "youtube" in key and "music" not in key:
                target_url = "https://www.youtube.com"
            elif any(tok in norm_key for tok in ("whatsapp", "whats app")):
                target_url = "https://web.whatsapp.com"
            elif "gemini" in key:
                target_url = "https://gemini.google.com"

        is_brave = key in ("brave", "brave-origin", "brave origin", "browser") or ("brave" in key and "origin" in key)

        if target_url is not None or is_brave:
            def _find_brave_windows():
                res = run_cmd(["hyprctl", "clients", "-j"], timeout=3)
                if res.returncode != 0:
                    return []
                try:
                    data = json.loads(res.stdout)
                except Exception:
                    return []
                if not isinstance(data, list):
                    return []
                return [
                    c for c in data
                    if "brave" in str(c.get("class") or "").lower()
                    or "brave" in str(c.get("initialClass") or "").lower()
                ]

            def _focus_addr(addr):
                if not re.fullmatch(r"0x[0-9a-fA-F]+", str(addr or "")):
                    return False, f"invalid window address: {addr!r}"
                if self.lua_config:
                    disp_cmd = ["hyprctl", "dispatch", "hl.dsp.focus({ window = " + json.dumps(f"address:{addr}") + " })"]
                else:
                    disp_cmd = ["hyprctl", "dispatch", "focuswindow", f"address:{addr}"]
                res = run_cmd(disp_cmd, timeout=5)
                out = (res.stdout or res.stderr or "").strip()
                low_out = out.lower()
                ok = res.returncode == 0 and "not found" not in low_out and "error" not in low_out
                return ok, out

            brave_bin = shutil.which("brave-origin") or shutil.which("brave")

            if target_url is not None:
                if not brave_bin:
                    return "ERROR", "Neither brave-origin nor brave binary was found in PATH."
                status, msg = self._guard_live(check_sensitive=False)
                if status != "OK":
                    return status, f"Would open {target_url} in {brave_bin}. {msg}"
                try:
                    subprocess.Popen(
                        [brave_bin, target_url],
                        shell=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except Exception as exc:
                    return "ERROR", f"Failed to launch {brave_bin} for {target_url}: {exc}"

                _url_low = target_url.lower()
                _site_label, _site_kw = None, None
                for _lbl, _kw in (("YouTube", "youtube"), ("WhatsApp", "whatsapp"), ("Gemini", "gemini")):
                    if _kw in _url_low:
                        _site_label, _site_kw = _lbl, _kw
                        break

                deadline = time.monotonic() + 4.0
                hit = None
                matched_site = False
                while time.monotonic() < deadline:
                    wins = _find_brave_windows()
                    if wins:
                        hit = wins[0]
                        for w in wins:
                            if _site_kw and _site_kw in str(w.get("title") or "").lower():
                                hit = w
                                matched_site = True
                                break
                        if matched_site:
                            break
                    time.sleep(0.25)

                if hit is not None:
                    focused, focus_out = _focus_addr(hit.get("address", ""))
                    title = hit.get("title", "")
                    ws = (hit.get("workspace") or {}).get("name", "?")
                    focus_note = "" if focused else (" (Warning: focus failed: " + (focus_out if focus_out else "no output") + ")")
                    if _site_kw and not matched_site:
                        return "EXECUTED", f"Opened {target_url} in {brave_bin} (workspace {ws}, title: {title!r}). Tab title has not updated to {_site_label} yet.{focus_note}"
                    return "EXECUTED", f"Opened {target_url} in {brave_bin} (workspace {ws}, title: {title!r}).{focus_note}"
                return "ERROR", f"Ran {brave_bin} {target_url}, but no Brave window appeared within 4 seconds."

            existing = _find_brave_windows()
            if existing:
                status, msg = self._guard_live(check_sensitive=False)
                if status != "OK":
                    return status, f"Would focus existing Brave window. {msg}"
                win = existing[0]
                addr = win.get("address", "")
                focused, focus_out = _focus_addr(addr)
                title = win.get("title", "")
                ws = (win.get("workspace") or {}).get("name", "?")
                if focused:
                    return "EXECUTED", f"Focused existing Brave window (no duplicate launched; workspace {ws}, title: {title!r})."
                return "ERROR", "Found existing Brave window (" + str(addr) + "), but focus failed: " + (focus_out if focus_out else "no output")

            if not brave_bin:
                return "ERROR", "Neither brave-origin nor brave binary was found in PATH."
            status, msg = self._guard_live(check_sensitive=False)
            if status != "OK":
                return status, f"Would launch {brave_bin}. {msg}"
            try:
                subprocess.Popen(
                    [brave_bin],
                    shell=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception as exc:
                return "ERROR", f"Failed to start {brave_bin}: {exc}"

            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                wins = _find_brave_windows()
                if wins:
                    win = wins[0]
                    focused, focus_out = _focus_addr(win.get("address", ""))
                    title = win.get("title", "")
                    ws = (win.get("workspace") or {}).get("name", "?")
                    focus_note = "" if focused else (" (Warning: focus failed: " + (focus_out if focus_out else "no output") + ")")
                    return "EXECUTED", f"Launched {brave_bin} (workspace {ws}, title: {title!r}).{focus_note}"
                time.sleep(0.25)
            return "ERROR", f"Started {brave_bin}, but no Brave window appeared within 4 seconds."

        candidates = ALLOWED_APPS.get(key)
        cmd = self._resolve_app_cmd(candidates) if candidates else None
        if cmd is None:
            return "BLOCKED", f"App {app_name} is not in ALLOWED_APPS. Use run_shell (requires approval) to run other commands."
        label = " ".join(cmd)
        status, msg = self._guard_live(check_sensitive=False)
        if status != "OK":
            return status, f"Would launch {label}. {msg}"
        try:
            subprocess.Popen(
                cmd,
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return "EXECUTED", f"Launched {label}."
        except Exception as exc:
            return "ERROR", str(exc)

    def _map_coords(self, x, y, coord_mode="pixel"):
        _, w, h = self.get_focused_monitor()
        fx = float(x)
        fy = float(y)
        mode = str(coord_mode or "pixel").strip().lower()
        if mode == "normalized" and 0.0 <= fx <= 1000.0 and 0.0 <= fy <= 1000.0:
            px_x = int(round((fx / 1000.0) * (w - 1)))
            px_y = int(round((fy / 1000.0) * (h - 1)))
            tag = f"norm=({int(fx)},{int(fy)})->px=({px_x},{px_y})"
        else:
            px_x = max(0, min(w - 1, int(round(fx))))
            px_y = max(0, min(h - 1, int(round(fy))))
            tag = f"px=({px_x},{px_y})"
        return px_x, px_y, tag

    def move_cursor(self, x, y, coord_mode="pixel"):
        try:
            cx, cy, tag = self._map_coords(x, y, coord_mode)
        except (TypeError, ValueError):
            return "ERROR", "Invalid cursor coordinates."
        status, msg = self._guard_live(check_sensitive=True)
        if status != "OK":
            return status, f"Would move cursor to {tag}. {msg}"
        if self.lua_config:
            cmd = ["hyprctl", "dispatch", f"hl.dsp.cursor.move({{ x = {cx}, y = {cy} }})"]
        else:
            cmd = ["hyprctl", "dispatch", "movecursor", str(cx), str(cy)]
        res = run_cmd(cmd, timeout=5)
        if res.returncode == 0:
            return "EXECUTED", f"Moved cursor to {tag}."
        return "ERROR", (res.stderr or res.stdout or "cursor move failed").strip()

    def click_at(self, x, y, button="left", coord_mode="pixel"):
        btn = str(button or "left").strip().lower()
        if btn not in ("left", "right", "middle"):
            return "ERROR", "Button must be left, right, or middle."
        try:
            cx, cy, tag = self._map_coords(x, y, coord_mode)
        except (TypeError, ValueError):
            return "ERROR", "Invalid click coordinates."
        status, msg = self._guard_live(check_sensitive=True)
        if status != "OK":
            return status, f"Would {btn}-click at {tag}. {msg}"
        if not shutil.which("wlrctl"):
            return "ERROR", "wlrctl is not installed."
        move_status, move_msg = self.move_cursor(cx, cy, coord_mode="pixel")
        if move_status != "EXECUTED":
            return move_status, move_msg
        time.sleep(0.05)
        run_cmd(["wlrctl", "pointer", "move", "1", "0"], timeout=3)
        run_cmd(["wlrctl", "pointer", "move", "-1", "0"], timeout=3)
        res = run_cmd(["wlrctl", "pointer", "click", btn], timeout=4)
        if res.returncode == 0:
            return "EXECUTED", f"Clicked {btn} at {tag}."
        return "ERROR", (res.stderr or res.stdout or "wlrctl click failed").strip()

    def scroll_screen(self, direction="down", amount=3):
        d = str(direction or "down").strip().lower()
        try:
            steps = max(1, min(10, int(amount)))
        except (TypeError, ValueError):
            steps = 3
        dy = steps * 40 if d == "down" else -(steps * 40)
        if d not in ("up", "down"):
            return "ERROR", "Direction must be up or down."
        status, msg = self._guard_live(check_sensitive=True)
        if status != "OK":
            return status, f"Would scroll {d} ({steps} ticks). {msg}"
        if not shutil.which("wlrctl"):
            return "ERROR", "wlrctl is not installed."
        res = run_cmd(["wlrctl", "pointer", "scroll", str(dy), "0"], timeout=4)
        if res.returncode == 0:
            return "EXECUTED", f"Scrolled {d} ({steps} ticks)."
        return "ERROR", (res.stderr or res.stdout or "scroll failed").strip()

    def type_text(self, text, press_enter=False):
        raw = str(text or "")
        cleaned = re.sub(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f]", " ", raw)
        if not cleaned.strip():
            return "ERROR", "Nothing to type."
        if len(cleaned) > 1000:
            return "BLOCKED", "Text exceeds 1000-character safety cap."
        status, msg = self._guard_live(check_sensitive=True, check_terminal=True)
        if status != "OK":
            return status, f"Would type {len(cleaned)} chars (enter={bool(press_enter)}). {msg}"
        if not shutil.which("wtype"):
            return "ERROR", "wtype is not installed."
        res = run_cmd(["wtype", "--", cleaned], timeout=8)
        if res.returncode != 0:
            return "ERROR", (res.stderr or res.stdout or "wtype failed").strip()
        if press_enter:
            run_cmd(["wtype", "-k", "Return"], timeout=4)
        return "EXECUTED", f"Typed {len(cleaned)} characters (enter={bool(press_enter)})."

    def press_key(self, key_combo):
        combo = re.sub(r"\s+", "", str(key_combo or "").lower())
        if not combo:
            return "ERROR", "Empty key combo."
        parts = combo.split("+")
        key_part = parts[-1]
        raw_mods = parts[:-1]
        mods = []
        for m in raw_mods:
            mapped = MODIFIER_MAP.get(m)
            if mapped is None:
                return "ERROR", f"Unknown modifier: {m}"
            mods.append(mapped)
        key_sym = KEY_NAME_MAP.get(key_part, key_part)
        if (frozenset(mods), key_sym.lower()) in BLOCKED_KEY_COMBOS:
            return "BLOCKED", f"Shortcut {combo} is blocked for safety (terminal/delete/kill-switch guard)."
        status, msg = self._guard_live(check_sensitive=True, check_terminal=True)
        if status != "OK":
            return status, f"Would press key combo {combo}. {msg}"
        if not shutil.which("wtype"):
            return "ERROR", "wtype is not installed."
        args = ["wtype"]
        for mod in mods:
            args.extend(["-M", mod])
        args.extend(["-k", key_sym])
        for mod in reversed(mods):
            args.extend(["-m", mod])
        res = run_cmd(args, timeout=5)
        if res.returncode == 0:
            return "EXECUTED", f"Pressed {combo}."
        return "ERROR", (res.stderr or res.stdout or "wtype key failed").strip()
