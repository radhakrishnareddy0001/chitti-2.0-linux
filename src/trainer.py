#!/usr/bin/env python3
import datetime
import hmac
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import ollama

from agent import run_agent
from chitti import get_runtime_dir, ollama_ready, start_ollama, stop_ollama
from desktop_input import AUDIT_LOG_PATH, AuditLogger, DesktopController
from system_memory import SystemMemory

HOST = "127.0.0.1"
PORT = int(os.environ.get("CHITTI_TRAINER_PORT", "8765"))
TOKEN = secrets.token_urlsafe(24)
SQ = chr(39)
CSP_HEADER = (
    f"default-src {SQ}self{SQ}; "
    f"script-src {SQ}unsafe-inline{SQ}; "
    f"style-src {SQ}unsafe-inline{SQ}; "
    f"connect-src {SQ}self{SQ}; "
    f"frame-ancestors {SQ}none{SQ}"
)
MAX_BODY_BYTES = 65536
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
ALLOWED_MEM_KEYS = ("learned_lessons", "workflows", "user_preferences")

STATE_LOCK = threading.Lock()
CHAT_HISTORY = []
RUNTIME_DIR = None
STOP_EVENT = threading.Event()
RUN_STATE = {
    "running": False,
    "mode": "readonly",
    "prompt": "",
    "label": "Idle",
    "caption": "",
    "log_offset": 0,
    "run_id": 0,
}


def now_str():
    return datetime.datetime.now().strftime("%H:%M:%S")


def read_audit_from(offset):
    if not AUDIT_LOG_PATH.is_file():
        return ""
    try:
        with open(AUDIT_LOG_PATH, "rb") as f:
            f.seek(max(0, int(offset)))
            data = f.read(32768)
        return data.decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


class WebHudSink:
    def send(self, state=None, label=None, bars=None, caption=None):
        with STATE_LOCK:
            if label is not None:
                RUN_STATE["label"] = str(label)[:64]
            if caption is not None:
                RUN_STATE["caption"] = str(caption)[:160]


def run_agent_worker(user_text, readonly, hist_copy, start_offset, stop_ev):
    prev_ro = os.environ.get("CHITTI_AGENT_READONLY")
    os.environ["CHITTI_AGENT_READONLY"] = "1" if readonly else "0"
    reply = ""
    try:
        client = ollama.Client(host="http://127.0.0.1:11434")
        reply = run_agent(client, user_text, WebHudSink(), RUNTIME_DIR, stop_ev, history=hist_copy)
    except Exception as exc:
        reply = f"Trainer error: {exc}"
    finally:
        if prev_ro is None:
            os.environ.pop("CHITTI_AGENT_READONLY", None)
        else:
            os.environ["CHITTI_AGENT_READONLY"] = prev_ro
        log_chunk = read_audit_from(start_offset)
        mode_tag = "READ-ONLY" if readonly else "LIVE"
        with STATE_LOCK:
            CHAT_HISTORY.append(
                {
                    "role": "assistant",
                    "content": str(reply),
                    "mode": mode_tag,
                    "log": log_chunk,
                    "ts": now_str(),
                    "prompt_ref": user_text,
                }
            )
            RUN_STATE["running"] = False
            RUN_STATE["label"] = "Idle"
            RUN_STATE["caption"] = ""
            RUN_STATE["prompt"] = ""
            RUN_STATE["run_id"] += 1


def handle_slash_command(text):
    parts = text.split(None, 2)
    cmd = parts[0].lower()

    if cmd == "/clear":
        with STATE_LOCK:
            CHAT_HISTORY.clear()
            RUN_STATE["run_id"] += 1
        return True, "Chat cleared. Your saved system memory is untouched."

    if cmd == "/learn":
        mem = SystemMemory()
        desktop = DesktopController(RUNTIME_DIR, AuditLogger(), readonly=True)
        facts = mem.discover_system(desktop)
        mon = facts.get("monitor", "unknown")
        pkgs = facts.get("installed_packages_count", 0)
        return True, f"System memory refreshed: {mon}, {pkgs} packages indexed."

    if cmd == "/forget":
        if len(parts) < 2:
            return True, "Usage: /forget <keyword>"
        kw = text.split(None, 1)[1].strip()
        removed = SystemMemory().forget(kw)
        return True, f"Removed {removed} memory entries matching \"{kw}\"."

    if cmd == "/teach":
        if len(parts) < 3:
            return True, "Usage: /teach <lesson|workflow|pref> <what Chitti should remember>"
        cat = parts[1].strip().lower()
        note = parts[2].strip()
        ok, msg = SystemMemory().remember(cat, note)
        return True, (msg if ok else f"Could not save note: {msg}")

    return False, ""


HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chitti 2.0 - Trainer Console</title>
<style>
  :root {
    --bg: #0c0d10;
    --panel: #13151b;
    --panel-2: #191c24;
    --border: #2a2e39;
    --accent: #e11d48;
    --accent-dim: rgba(225, 29, 72, 0.16);
    --ok: #22c55e;
    --warn: #f59e0b;
    --text: #eef1f7;
    --muted: #939bb0;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: var(--bg); color: var(--text); font-family: var(--sans); font-size: 14px; }
  body { display: flex; flex-direction: column; overflow: hidden; }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border);
  }
  .brand { display: flex; align-items: center; gap: 10px; font-weight: 700; letter-spacing: 0.2px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 8px rgba(34, 197, 94, 0.7); }
  .dot.busy { background: var(--warn); box-shadow: 0 0 8px rgba(245, 158, 11, 0.8); }
  .dot.off { background: var(--accent); }
  .status-pill { font-size: 12px; color: var(--muted); font-family: var(--mono); }
  .hdr-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  button, select, input, textarea {
    font-family: inherit; font-size: 13px; color: var(--text);
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 7px;
  }
  button { padding: 6px 11px; cursor: pointer; font-weight: 600; transition: border-color 0.15s, background 0.15s; }
  button:hover:not(:disabled) { border-color: var(--accent); }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn-accent { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn-mode-ro { border-color: var(--ok); color: #86efac; background: rgba(34, 197, 94, 0.1); }
  .btn-mode-live { border-color: var(--accent); color: #fda4af; background: var(--accent-dim); }
  .btn-small { padding: 3px 7px; font-size: 11px; font-weight: 500; }
  main { flex: 1; display: grid; grid-template-columns: 1.55fr 1fr; min-height: 0; }
  @media (max-width: 960px) { main { grid-template-columns: 1fr; grid-template-rows: 1.3fr 1fr; } }
  .chat-col { display: flex; flex-direction: column; min-height: 0; border-right: 1px solid var(--border); }
  .messages { flex: 1; overflow-y: auto; padding: 14px 16px; display: flex; flex-direction: column; gap: 12px; }
  .empty-state { color: var(--muted); padding: 18px; border: 1px dashed var(--border); border-radius: 10px; line-height: 1.55; }
  .msg { padding: 11px 13px; border-radius: 10px; border: 1px solid var(--border); background: var(--panel); max-width: 94%; }
  .msg.user { align-self: flex-end; background: var(--accent-dim); border-color: rgba(225, 29, 72, 0.45); }
  .msg.assistant { align-self: flex-start; width: 92%; }
  .msg.system { align-self: center; font-size: 12px; color: var(--muted); background: transparent; border-style: dashed; max-width: 100%; }
  .msg-meta { display: flex; align-items: center; gap: 8px; margin-bottom: 5px; font-size: 11px; color: var(--muted); }
  .badge { padding: 1px 6px; border-radius: 4px; font-family: var(--mono); font-size: 10px; border: 1px solid var(--border); }
  .badge.ro { color: #86efac; border-color: rgba(34, 197, 94, 0.45); }
  .badge.live { color: #fda4af; border-color: rgba(225, 29, 72, 0.55); }
  .badge.cap { color: var(--muted); opacity: 0.7; }
  .msg-body { white-space: pre-wrap; line-height: 1.5; word-break: break-word; }
  .msg-actions { margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap; }
  details { margin-top: 8px; border: 1px solid var(--border); border-radius: 6px; background: #0a0b0e; }
  summary { cursor: pointer; padding: 5px 8px; font-size: 11px; color: var(--muted); font-family: var(--mono); user-select: none; }
  pre.trace { margin: 0; padding: 8px; font-family: var(--mono); font-size: 11px; line-height: 1.45; overflow-x: auto; white-space: pre-wrap; color: #cbd5e1; max-height: 240px; }
  .composer { padding: 10px 14px; background: var(--panel); border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 7px; }
  .compose-row { display: flex; gap: 8px; align-items: flex-end; }
  textarea { flex: 1; min-height: 46px; max-height: 130px; padding: 9px 10px; resize: vertical; line-height: 1.4; }
  .hint { font-size: 11px; color: var(--muted); font-family: var(--mono); }
  .mem-col { display: flex; flex-direction: column; min-height: 0; background: var(--panel); }
  .mem-header { padding: 10px 14px; border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .mem-scroll { flex: 1; overflow-y: auto; padding: 12px 14px; display: flex; flex-direction: column; gap: 14px; }
  .mem-form { display: flex; flex-direction: column; gap: 7px; padding: 10px; background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; }
  .mem-form-row { display: flex; gap: 6px; }
  .mem-form input, .mem-form select { padding: 6px 8px; }
  .mem-form input { flex: 1; min-width: 0; }
  .mem-group h3 { margin: 0 0 6px; font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; font-weight: 600; }
  .mem-list { display: flex; flex-direction: column; gap: 6px; }
  .mem-item { padding: 7px 9px; border-radius: 6px; background: var(--panel-2); border: 1px solid var(--border); display: flex; flex-direction: column; gap: 5px; }
  .mem-item.inactive { opacity: 0.55; }
  .mem-item-text { font-size: 12px; line-height: 1.4; word-break: break-word; }
  .mem-item-foot { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .mem-btns { display: flex; gap: 5px; }
  .err-banner { padding: 7px 14px; background: rgba(225, 29, 72, 0.2); border-bottom: 1px solid var(--accent); color: #fecdd3; font-size: 12px; display: none; }
</style>
</head>
<body>
  <header>
    <div class="brand">
      <span id="status-dot" class="dot"></span>
      <span>Chitti 2.0 Trainer</span>
      <span id="status-text" class="status-pill">Idle</span>
    </div>
    <div class="hdr-actions">
      <button id="mode-toggle" class="btn-mode-ro" type="button">READ-ONLY (Safe)</button>
      <button id="stop-btn" type="button" disabled>Stop Run</button>
      <button id="clear-btn" type="button">Clear Chat</button>
    </div>
  </header>
  <div id="err-banner" class="err-banner"></div>

  <main>
    <section class="chat-col">
      <div id="messages" class="messages"></div>
      <div class="composer">
        <div class="compose-row">
          <textarea id="prompt-input" placeholder="Tell Chitti what to do, or test a prompt... (Enter to send, Shift+Enter for newline)"></textarea>
          <button id="send-btn" class="btn-accent" type="button">Send</button>
        </div>
        <div class="hint">Slash commands: /teach lesson &lt;text&gt; | /teach workflow &lt;text&gt; | /teach pref &lt;text&gt; | /forget &lt;word&gt; | /learn | /clear</div>
      </div>
    </section>

    <aside class="mem-col">
      <div class="mem-header">
        <strong>System Memory (Brain)</strong>
        <button id="scan-btn" class="btn-small" type="button">Scan System</button>
      </div>
      <div class="mem-scroll">
        <div class="mem-form">
          <div class="mem-form-row">
            <select id="mem-cat">
              <option value="lesson">Lesson</option>
              <option value="workflow">Workflow</option>
              <option value="preference">Preference</option>
            </select>
            <input id="mem-note" type="text" maxlength="260" placeholder="Teach a rule, exact binary, or step sequence...">
          </div>
          <button id="mem-save-btn" class="btn-accent" type="button">Save to Memory</button>
        </div>

        <div id="mem-groups"></div>

        <details id="prompt-preview-box">
          <summary id="prompt-preview-sum">Active Prompt Context (0/2200 chars)</summary>
          <pre id="prompt-preview" class="trace"></pre>
        </details>
      </div>
    </aside>
  </main>

<script>
(function () {
  var params = new URLSearchParams(window.location.search);
  var urlToken = params.get("token") || "";
  var token = "";
  if (urlToken) {
    token = urlToken;
    sessionStorage.setItem("chitti_token", urlToken);
    window.history.replaceState({}, "", "/");
  } else {
    token = sessionStorage.getItem("chitti_token") || "";
  }

  var readonly = true;
  var editingKey = null;
  var openTraces = {};
  var lastChatSig = "";
  var lastMemSig = "";
  var lastLiveSig = "";

  function el(id) { return document.getElementById(id); }

  function showError(msg) {
    var b = el("err-banner");
    if (!msg) {
      b.style.display = "none";
      b.textContent = "";
      return;
    }
    b.style.display = "block";
    b.textContent = msg;
  }

  function api(path, method, body) {
    var headers = { "X-Chitti-Token": token };
    var opts = { method: method || "GET", headers: headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) {
          throw new Error(data.error || ("HTTP " + res.status));
        }
        return data;
      });
    });
  }

  function updateModeButton() {
    var btn = el("mode-toggle");
    if (readonly) {
      btn.textContent = "READ-ONLY (Safe)";
      btn.className = "btn-mode-ro";
    } else {
      btn.textContent = "LIVE (Full Access)";
      btn.className = "btn-mode-live";
    }
  }

  function makeTraceBox(key, title, logText, defaultOpen) {
    var det = document.createElement("details");
    det.open = Object.prototype.hasOwnProperty.call(openTraces, key) ? openTraces[key] : defaultOpen;
    det.addEventListener("toggle", function () { openTraces[key] = det.open; });
    var sum = document.createElement("summary");
    sum.textContent = title;
    var pre = document.createElement("pre");
    pre.className = "trace";
    pre.textContent = logText || "(no audit entries yet)";
    det.appendChild(sum);
    det.appendChild(pre);
    return det;
  }

  function prefillTeach(category, text) {
    el("mem-cat").value = category;
    el("mem-note").value = String(text || "").slice(0, 250);
    el("mem-note").focus();
  }

  function renderChat(chat, runInfo) {
    var chatSig = JSON.stringify(chat);
    var liveSig = runInfo.running ? (runInfo.label + "|" + runInfo.caption + "|" + (runInfo.log_chunk || "").length) : "idle";
    if (chatSig === lastChatSig && liveSig === lastLiveSig) {
      return;
    }
    lastChatSig = chatSig;
    lastLiveSig = liveSig;

    var box = el("messages");
    var nearBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 80;
    while (box.firstChild) { box.removeChild(box.firstChild); }

    if (!chat.length && !runInfo.running) {
      var empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "Start in READ-ONLY mode to test prompts without touching your desktop. Inspect the tool trace under every reply, then use Save to Memory (or /teach lesson, /teach workflow, /teach pref) to permanently teach Chitti. Everything saved here also applies when you press Super + Alt + C for voice.";
      box.appendChild(empty);
      return;
    }

    chat.forEach(function (m, idx) {
      var card = document.createElement("div");
      card.className = "msg " + (m.role || "system");

      var meta = document.createElement("div");
      meta.className = "msg-meta";
      var who = document.createElement("strong");
      who.textContent = m.role === "user" ? "Admin" : (m.role === "assistant" ? "Chitti 2.0" : "Trainer");
      meta.appendChild(who);
      if (m.mode) {
        var b = document.createElement("span");
        b.className = "badge " + (m.mode === "LIVE" ? "live" : "ro");
        b.textContent = m.mode;
        meta.appendChild(b);
      }
      if (m.ts) {
        var ts = document.createElement("span");
        ts.textContent = m.ts;
        meta.appendChild(ts);
      }
      card.appendChild(meta);

      var body = document.createElement("div");
      body.className = "msg-body";
      body.textContent = m.content || "";
      card.appendChild(body);

      if (m.role === "assistant") {
        if (m.log) {
          card.appendChild(makeTraceBox("turn_" + idx, "Audit Log Trace", m.log, false));
        }
        var actions = document.createElement("div");
        actions.className = "msg-actions";

        var bLesson = document.createElement("button");
        bLesson.className = "btn-small";
        bLesson.type = "button";
        bLesson.textContent = "+ Teach Lesson";
        bLesson.addEventListener("click", function () {
          prefillTeach("lesson", "When asked: " + (m.prompt_ref || "") + " -> ");
        });

        var bFlow = document.createElement("button");
        bFlow.className = "btn-small";
        bFlow.type = "button";
        bFlow.textContent = "+ Teach Workflow";
        bFlow.addEventListener("click", function () {
          prefillTeach("workflow", "For " + (m.prompt_ref || "") + ": ");
        });

        actions.appendChild(bLesson);
        actions.appendChild(bFlow);
        card.appendChild(actions);
      }

      box.appendChild(card);
    });

    if (runInfo.running) {
      var live = document.createElement("div");
      live.className = "msg assistant";
      var lmeta = document.createElement("div");
      lmeta.className = "msg-meta";
      var lw = document.createElement("strong");
      lw.textContent = "Chitti 2.0 (" + runInfo.label + ")";
      lmeta.appendChild(lw);
      var lb = document.createElement("span");
      lb.className = "badge " + (runInfo.mode === "live" ? "live" : "ro");
      lb.textContent = runInfo.mode === "live" ? "LIVE" : "READ-ONLY";
      lmeta.appendChild(lb);
      live.appendChild(lmeta);

      var lbody = document.createElement("div");
      lbody.className = "msg-body";
      lbody.textContent = runInfo.caption || "Thinking...";
      live.appendChild(lbody);

      live.appendChild(makeTraceBox("live", "Live Audit Trace", runInfo.log_chunk || "", true));
      box.appendChild(live);
    }

    if (nearBottom) {
      box.scrollTop = box.scrollHeight;
    }
  }

  function renderMemory(memory, ctxPreview, ctxLen) {
    if (editingKey !== null) {
      return;
    }
    var sig = JSON.stringify(memory) + "|" + ctxLen;
    if (sig === lastMemSig) {
      return;
    }
    lastMemSig = sig;

    var container = el("mem-groups");
    while (container.firstChild) { container.removeChild(container.firstChild); }

    var specs = [
      { key: "learned_lessons", title: "Learned Lessons", cap: 8 },
      { key: "workflows", title: "Proven Workflows", cap: 6 },
      { key: "user_preferences", title: "Admin Preferences", cap: 6 }
    ];

    specs.forEach(function (spec) {
      var grp = document.createElement("div");
      grp.className = "mem-group";
      var items = memory[spec.key] || [];
      var h3 = document.createElement("h3");
      var hTitle = document.createElement("span");
      hTitle.textContent = spec.title;
      var hCount = document.createElement("span");
      hCount.textContent = Math.min(items.length, spec.cap) + "/" + spec.cap + " active (" + items.length + " saved)";
      h3.appendChild(hTitle);
      h3.appendChild(hCount);
      grp.appendChild(h3);

      var list = document.createElement("div");
      list.className = "mem-list";
      if (!items.length) {
        var none = document.createElement("div");
        none.className = "hint";
        none.textContent = "(none yet)";
        list.appendChild(none);
      }

      var activeStart = Math.max(0, items.length - spec.cap);
      items.forEach(function (text, idx) {
        var row = document.createElement("div");
        var isActive = idx >= activeStart;
        row.className = "mem-item" + (isActive ? "" : " inactive");

        var txt = document.createElement("div");
        txt.className = "mem-item-text";
        txt.textContent = text;
        row.appendChild(txt);

        var foot = document.createElement("div");
        foot.className = "mem-item-foot";
        var st = document.createElement("span");
        st.className = "badge " + (isActive ? "ro" : "cap");
        st.textContent = isActive ? "ACTIVE" : "OVER CAP";
        foot.appendChild(st);

        var btns = document.createElement("div");
        btns.className = "mem-btns";
        var editBtn = document.createElement("button");
        editBtn.className = "btn-small";
        editBtn.type = "button";
        editBtn.textContent = "Edit";
        editBtn.addEventListener("click", function () {
          editingKey = spec.key + ":" + idx;
          var updated = window.prompt("Edit memory note:", text);
          editingKey = null;
          if (updated !== null && updated.trim()) {
            api("/api/memory/update", "POST", { category: spec.key, index: idx, note: updated.trim() })
              .then(function () { lastMemSig = ""; pollState(); })
              .catch(function (e) { showError(e.message); });
          }
        });

        var delBtn = document.createElement("button");
        delBtn.className = "btn-small";
        delBtn.type = "button";
        delBtn.textContent = "Delete";
        delBtn.addEventListener("click", function () {
          api("/api/memory/delete", "POST", { category: spec.key, index: idx })
            .then(function () { lastMemSig = ""; pollState(); })
            .catch(function (e) { showError(e.message); });
        });

        btns.appendChild(editBtn);
        btns.appendChild(delBtn);
        foot.appendChild(btns);
        row.appendChild(foot);
        list.appendChild(row);
      });

      grp.appendChild(list);
      container.appendChild(grp);
    });

    el("prompt-preview-sum").textContent = "Active Prompt Context (" + ctxLen + "/2200 chars)";
    el("prompt-preview").textContent = ctxPreview || "";
  }

  function pollState() {
    if (!token) {
      el("status-dot").className = "dot off";
      el("status-text").textContent = "Missing token";
      showError("Open the exact tokenized URL printed in Kitty by trainer.py.");
      return;
    }
    api("/api/state", "GET").then(function (data) {
      showError("");
      var runInfo = data.run || {};
      var dot = el("status-dot");
      if (runInfo.running) {
        dot.className = "dot busy";
        el("status-text").textContent = runInfo.label || "Running";
      } else if (!data.ollama_ready) {
        dot.className = "dot off";
        el("status-text").textContent = "Ollama offline";
      } else {
        dot.className = "dot";
        el("status-text").textContent = "Idle";
      }
      el("send-btn").disabled = Boolean(runInfo.running);
      el("stop-btn").disabled = !runInfo.running;
      renderChat(data.chat || [], runInfo);
      renderMemory(data.memory || {}, data.context_preview || "", data.context_len || 0);
    }).catch(function (err) {
      el("status-dot").className = "dot off";
      el("status-text").textContent = "Disconnected";
      showError(err.message);
    });
  }

  function sendPrompt() {
    var ta = el("prompt-input");
    var text = ta.value.trim();
    if (!text) { return; }
    ta.value = "";
    api("/api/chat", "POST", { message: text, readonly: readonly })
      .then(function () { lastChatSig = ""; lastMemSig = ""; pollState(); })
      .catch(function (err) { ta.value = text; showError(err.message); });
  }

  el("mode-toggle").addEventListener("click", function () {
    if (readonly) {
      var ok = window.confirm("Enable LIVE Full Access mode? Chitti will execute commands, clicks, typing, and file edits (backed up first). Press Stop Run anytime to abort.");
      if (!ok) { return; }
      readonly = false;
    } else {
      readonly = true;
    }
    updateModeButton();
  });

  el("send-btn").addEventListener("click", sendPrompt);
  el("prompt-input").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      sendPrompt();
    }
  });

  el("stop-btn").addEventListener("click", function () {
    api("/api/stop", "POST", {}).then(function () { pollState(); }).catch(function (e) { showError(e.message); });
  });

  el("clear-btn").addEventListener("click", function () {
    api("/api/chat/clear", "POST", {}).then(function () { lastChatSig = ""; openTraces = {}; pollState(); }).catch(function (e) { showError(e.message); });
  });

  el("scan-btn").addEventListener("click", function () {
    api("/api/memory/discover", "POST", {}).then(function () { lastMemSig = ""; pollState(); }).catch(function (e) { showError(e.message); });
  });

  el("mem-save-btn").addEventListener("click", function () {
    var note = el("mem-note").value.trim();
    var cat = el("mem-cat").value;
    if (!note) { return; }
    api("/api/memory/add", "POST", { category: cat, note: note })
      .then(function () { el("mem-note").value = ""; lastMemSig = ""; pollState(); })
      .catch(function (e) { showError(e.message); });
  });

  updateModeButton();
  pollState();
  setInterval(pollState, 700);
})();
</script>
</body>
</html>
"""


class TrainerHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ALLOWED_HOSTS

    def _origin_ok(self):
        origin = (self.headers.get("Origin") or "").strip().lower()
        if not origin:
            return True
        return origin in ALLOWED_ORIGINS

    def _auth_ok(self):
        provided = (self.headers.get("X-Chitti-Token") or "").strip()
        return bool(provided) and hmac.compare_digest(provided, TOKEN)

    def _send_bytes(self, code, ctype, raw):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, code, obj):
        self._send_bytes(code, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            return None
        if length == 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def do_GET(self):
        if not self._host_ok():
            self._send_json(403, {"error": "Invalid Host header."})
            return

        path = urlparse(self.path).path
        if path == "/":
            self._send_bytes(200, "text/html; charset=utf-8", HTML_PAGE.encode("utf-8"))
            return

        if path == "/api/state":
            if not self._auth_ok():
                self._send_json(401, {"error": "Unauthorized."})
                return
            mem = SystemMemory()
            ctx = mem.render_context()
            with STATE_LOCK:
                chat_snap = list(CHAT_HISTORY)
                run_snap = dict(RUN_STATE)
            if run_snap["running"]:
                run_snap["log_chunk"] = read_audit_from(run_snap["log_offset"])
            else:
                run_snap["log_chunk"] = ""
            self._send_json(
                200,
                {
                    "memory": mem.data,
                    "context_preview": ctx,
                    "context_len": len(ctx),
                    "chat": chat_snap,
                    "run": run_snap,
                    "ollama_ready": ollama_ready(),
                    "audit_log_path": str(AUDIT_LOG_PATH),
                },
            )
            return

        self._send_json(404, {"error": "Not found."})

    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():
            self._send_json(403, {"error": "Forbidden origin or host."})
            return
        if not self._auth_ok():
            self._send_json(401, {"error": "Unauthorized."})
            return

        path = urlparse(self.path).path
        data = self._read_json()
        if data is None or not isinstance(data, dict):
            self._send_json(400, {"error": "Invalid JSON body."})
            return

        if path == "/api/stop":
            STOP_EVENT.set()
            with STATE_LOCK:
                if RUN_STATE["running"]:
                    RUN_STATE["label"] = "Stopping..."
            self._send_json(200, {"ok": True})
            return

        if path == "/api/chat/clear":
            with STATE_LOCK:
                CHAT_HISTORY.clear()
                RUN_STATE["run_id"] += 1
            self._send_json(200, {"ok": True})
            return

        if path == "/api/memory/discover":
            mem = SystemMemory()
            desktop = DesktopController(RUNTIME_DIR, AuditLogger(), readonly=True)
            facts = mem.discover_system(desktop)
            self._send_json(200, {"ok": True, "system_facts": facts})
            return

        if path == "/api/memory/add":
            ok, msg = SystemMemory().remember(data.get("category", "lesson"), data.get("note", ""))
            self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "error": ("" if ok else msg)})
            return

        if path == "/api/memory/delete":
            cat = str(data.get("category") or "")
            idx = data.get("index")
            mem = SystemMemory()
            items = mem.data.get(cat, [])
            if cat not in ALLOWED_MEM_KEYS or not isinstance(idx, int) or not (0 <= idx < len(items)):
                self._send_json(400, {"error": "Invalid memory entry."})
                return
            items.pop(idx)
            mem.save()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/memory/update":
            cat = str(data.get("category") or "")
            idx = data.get("index")
            note = " ".join(str(data.get("note") or "").split()).strip()[:260]
            mem = SystemMemory()
            items = mem.data.get(cat, [])
            if cat not in ALLOWED_MEM_KEYS or not isinstance(idx, int) or not (0 <= idx < len(items)) or not note:
                self._send_json(400, {"error": "Invalid memory update."})
                return
            items[idx] = note
            mem.save()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/chat":
            msg = str(data.get("message") or "").strip()
            readonly = bool(data.get("readonly", True))
            if not msg:
                self._send_json(400, {"error": "Message cannot be empty."})
                return

            if msg.startswith("/"):
                handled, reply = handle_slash_command(msg)
                if handled:
                    if msg.split()[0].lower() != "/clear":
                        with STATE_LOCK:
                            CHAT_HISTORY.append({"role": "user", "content": msg, "ts": now_str()})
                            CHAT_HISTORY.append({"role": "system", "content": reply, "ts": now_str()})
                    self._send_json(200, {"ok": True, "slash": True})
                    return

            if not ollama_ready():
                self._send_json(503, {"error": "Ollama is not ready on 127.0.0.1:11434."})
                return

            with STATE_LOCK:
                if RUN_STATE["running"]:
                    self._send_json(409, {"error": "Agent is already running a task. Click Stop Run first."})
                    return
                hist_copy = [
                    {"role": m["role"], "content": m["content"]}
                    for m in CHAT_HISTORY[-8:]
                    if m.get("role") in ("user", "assistant")
                ]
                start_offset = AUDIT_LOG_PATH.stat().st_size if AUDIT_LOG_PATH.is_file() else 0
                CHAT_HISTORY.append(
                    {
                        "role": "user",
                        "content": msg,
                        "mode": ("READ-ONLY" if readonly else "LIVE"),
                        "ts": now_str(),
                    }
                )
                STOP_EVENT.clear()
                RUN_STATE["running"] = True
                RUN_STATE["mode"] = "readonly" if readonly else "live"
                RUN_STATE["prompt"] = msg
                RUN_STATE["label"] = "Starting..."
                RUN_STATE["caption"] = "Sending request to qwen3.5:4b..."
                RUN_STATE["log_offset"] = start_offset

            t = threading.Thread(
                target=run_agent_worker,
                args=(msg, readonly, hist_copy, start_offset, STOP_EVENT),
                daemon=True,
            )
            t.start()
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "Not found."})


def main():
    global RUNTIME_DIR
    RUNTIME_DIR = get_runtime_dir()
    mem = SystemMemory()
    if not mem.data.get("system_facts"):
        mem.discover_system(DesktopController(RUNTIME_DIR, AuditLogger(), readonly=True))

    ollama_proc = start_ollama(RUNTIME_DIR)
    server = ThreadingHTTPServer((HOST, PORT), TrainerHandler)
    server.daemon_threads = True
    url = f"http://{HOST}:{PORT}/?token={TOKEN}"

    def _sigterm(signum, frame):
        STOP_EVENT.set()
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _sigterm)

    print(f"Chitti 2.0 Trainer Console running at:\n  {url}\n")
    print("Keep this terminal open while training. Press Ctrl+C to shut down (Ollama stops too).")
    try:
        subprocess.Popen(
            ["xdg-open", url],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Chitti Trainer...")
    finally:
        STOP_EVENT.set()
        server.server_close()
        stop_ollama(ollama_proc)


if __name__ == "__main__":
    main()
