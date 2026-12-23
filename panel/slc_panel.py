#!/usr/bin/env python3
"""Optional local settings panel for Steam Launch Commander.

Calls the steam-launch-commander CLI for all state reads and writes so the
panel and CLI share a single implementation.
"""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import re
import shlex
import socketserver
import subprocess
import sys
import tempfile
import urllib.parse
from typing import Any


APPID_RE = re.compile(r"^[0-9]+$")


class CLIError(RuntimeError):
    """Raised when the steam-launch-commander CLI returns a non-zero exit code."""


def resolve_cli_path(cli_path: str | None = None) -> str:
    if cli_path:
        return cli_path
    env_self = os.environ.get("SLC_SELF")
    if env_self and os.path.isfile(env_self):
        return env_self
    here = pathlib.Path(__file__).resolve().parent
    candidates = [
        here / "steam-launch-commander",
        here.parent / "bin" / "steam-launch-commander",
        pathlib.Path.home() / ".local" / "bin" / "steam-launch-commander",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    return "steam-launch-commander"


class PanelService:
    """Thin service layer over the steam-launch-commander CLI."""

    def __init__(self, cli_path: str | None = None, env: dict[str, str] | None = None):
        self.cli = resolve_cli_path(cli_path)
        self.env = env

    def _run(self, args: list[str]) -> str:
        run_env = os.environ.copy()
        if self.env:
            run_env.update(self.env)
        proc = subprocess.run(
            [self.cli, *args],
            capture_output=True,
            text=True,
            env=run_env,
        )
        if proc.returncode != 0:
            msg = (proc.stderr or proc.stdout or f"CLI exited with {proc.returncode}").strip()
            raise CLIError(msg)
        return proc.stdout

    @staticmethod
    def _parse_kv(output: str) -> dict[str, str]:
        data: dict[str, str] = {}
        for line in output.splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                data[k.strip()] = v.strip()
        return data

    def _read_game_arrays(self, config_path: str) -> dict[str, list[str]]:
        empty = {"vars": [], "prefix": [], "args": [], "custom": []}
        if not config_path or not os.path.isfile(config_path):
            return empty
        script = r"""
vars=() prefix=() args=() custom=()
source "$1"
if [[ $(declare -p custom 2>/dev/null) != "declare -a"* ]]; then
  s="${custom:-}"
  custom=()
  [[ -n $s ]] && read -r -a custom <<< "$s"
fi
for k in vars prefix args custom; do
  printf 'KEY:%s\0' "$k"
  eval 'vals=("${'"$k"'[@]}")'
  for v in "${vals[@]}"; do
    printf 'VAL:%s\0' "$v"
  done
done
"""
        proc = subprocess.run(
            ["bash", "-c", script, "_", config_path],
            capture_output=True,
        )
        if proc.returncode != 0:
            return empty
        result: dict[str, list[str]] = {"vars": [], "prefix": [], "args": [], "custom": []}
        current: str | None = None
        for token in proc.stdout.split(b"\0"):
            if not token:
                continue
            text = token.decode("utf-8", errors="replace")
            if text.startswith("KEY:"):
                current = text[4:]
            elif text.startswith("VAL:") and current in result:
                result[current].append(text[4:])
        return result

    def get_state(self) -> dict[str, Any]:
        status_kv = self._parse_kv(self._run(["status"]))
        list_out = self._run(["list"])
        enable_all = status_kv.get("enable_all", "yes") == "yes"
        games: list[dict[str, Any]] = []
        for line in list_out.splitlines():
            if line.startswith("enable_all:"):
                enable_all = line.split(":", 1)[1].strip() == "yes"
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            state_str, appid, name = parts[0].strip(), parts[1].strip(), parts[2].strip()
            enabled = state_str == "on"
            is_exception = enabled != enable_all
            games.append(
                {
                    "appid": appid,
                    "name": name,
                    "enabled": enabled,
                    "is_exception": is_exception,
                }
            )
        return {
            "enable_all": enable_all,
            "mode": "blacklist" if enable_all else "whitelist",
            "config_dir": status_kv.get("config_dir", ""),
            "last_launch": status_kv.get("last_launch", "none"),
            "games": games,
        }

    def set_enable_all(self, enabled: bool) -> dict[str, Any]:
        self._run(["set", "enable-all", "on" if enabled else "off"])
        return self.get_state()

    def get_game_options(self, appid: str) -> dict[str, Any]:
        if not APPID_RE.match(appid):
            raise CLIError(f"invalid app id: {appid}")
        status_kv = self._parse_kv(self._run(["status", appid]))
        dry_kv = self._parse_kv(self._run(["dry-run", appid]))
        cfg_raw = status_kv.get("config", "")
        cfg_path = cfg_raw.rsplit(" (", 1)[0] if " (" in cfg_raw else cfg_raw
        cfg_present = cfg_raw.endswith("(present)")
        arrays = self._read_game_arrays(cfg_path) if cfg_present else {
            "vars": [],
            "prefix": [],
            "args": [],
            "custom": [],
        }
        custom_str = shlex.join(arrays["custom"]) if arrays["custom"] else ""
        return {
            "appid": appid,
            "name": status_kv.get("name", ""),
            "enabled": status_kv.get("enabled", "no") == "yes",
            "config_path": cfg_path,
            "config_present": cfg_present,
            "custom": custom_str,
            "vars": arrays["vars"],
            "prefix": arrays["prefix"],
            "args": arrays["args"],
            "command": dry_kv.get("command", status_kv.get("command", "")),
        }

    def update_game_options(
        self,
        appid: str,
        *,
        enabled: bool | None = None,
        custom: str | None = None,
        vars_list: list[str] | None = None,
        prefix_list: list[str] | None = None,
        args_list: list[str] | None = None,
    ) -> dict[str, Any]:
        if not APPID_RE.match(appid):
            raise CLIError(f"invalid app id: {appid}")
        if enabled is not None:
            self._run(["set", appid, "enabled", "on" if enabled else "off"])
        if custom is not None:
            cleaned = custom.strip()
            if cleaned:
                self._run(["set", appid, "custom", cleaned])
            else:
                self._run(["set", appid, "custom", "--clear"])
        for key, vals in (("vars", vars_list), ("prefix", prefix_list), ("args", args_list)):
            if vals is not None:
                if vals:
                    self._run(["set", appid, key, "--", *vals])
                else:
                    self._run(["set", appid, key, "--clear"])
        return self.get_game_options(appid)

    def export_settings(self) -> bytes:
        with tempfile.TemporaryDirectory(prefix="slc-export-") as tmpdir:
            out_path = os.path.join(tmpdir, "steam-launch-commander-settings.tar")
            self._run(["export", out_path])
            return pathlib.Path(out_path).read_bytes()

    def import_settings(self, tar_bytes: bytes) -> dict[str, Any]:
        if not tar_bytes:
            raise CLIError("empty import file")
        with tempfile.TemporaryDirectory(prefix="slc-import-") as tmpdir:
            in_path = os.path.join(tmpdir, "import.tar")
            pathlib.Path(in_path).write_bytes(tar_bytes)
            out = self._run(["import", in_path])
            kv = self._parse_kv(out)
        state = self.get_state()
        return {
            "imported": True,
            "backup": kv.get("backup", ""),
            "state": state,
        }


INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Steam Launch Commander</title>
<style>
  :root {
    --bg: #12161c;
    --panel: #1b222c;
    --panel-hover: #232c39;
    --border: #2c3747;
    --text: #e6edf5;
    --muted: #93a4b8;
    --accent: #3b82f6;
    --accent-hover: #2563eb;
    --on: #22c55e;
    --off: #475569;
    --danger: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  .wrap { max-width: 820px; margin: 0 auto; padding: 24px 18px 48px; }
  header {
    display: flex; flex-wrap: wrap; align-items: center;
    justify-content: space-between; gap: 12px; margin-bottom: 20px;
  }
  h1 { font-size: 1.35rem; margin: 0; font-weight: 650; }
  .actions { display: flex; gap: 8px; }
  button, .btn {
    background: var(--panel); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 12px; font-size: 0.9rem; cursor: pointer;
  }
  button:hover { background: var(--panel-hover); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.primary:hover { background: var(--accent-hover); }
  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 8px; padding: 14px 16px; margin-bottom: 16px;
  }
  .row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .muted { color: var(--muted); font-size: 0.88rem; }
  .switch { position: relative; display: inline-block; width: 44px; height: 24px; flex-shrink: 0; }
  .switch input { opacity: 0; width: 0; height: 0; }
  .slider {
    position: absolute; cursor: pointer; inset: 0;
    background: var(--off); transition: 0.15s; border-radius: 24px;
  }
  .slider:before {
    position: absolute; content: ""; height: 18px; width: 18px; left: 3px; bottom: 3px;
    background: #fff; transition: 0.15s; border-radius: 50%;
  }
  input:checked + .slider { background: var(--on); }
  input:checked + .slider:before { transform: translateX(20px); }
  .search {
    width: 100%; padding: 9px 12px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--bg); color: var(--text); font-size: 0.95rem; margin-bottom: 12px;
  }
  .game-list { display: flex; flex-direction: column; gap: 6px; }
  .game-row {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 12px; background: var(--panel); border: 1px solid var(--border);
    border-radius: 6px;
  }
  .game-row:hover { background: var(--panel-hover); }
  .game-title {
    flex: 1; background: none; border: none; color: var(--text);
    text-align: left; font-size: 0.96rem; padding: 2px 0; cursor: pointer;
  }
  .game-title:hover { background: none; text-decoration: underline; }
  .badge {
    font-size: 0.75rem; padding: 2px 7px; border-radius: 999px;
    border: 1px solid var(--border); color: var(--muted);
  }
  .status-bar { min-height: 22px; margin-bottom: 10px; font-size: 0.88rem; color: var(--muted); }
  .status-bar.error { color: var(--danger); }
  dialog {
    background: var(--panel); color: var(--text); border: 1px solid var(--border);
    border-radius: 10px; padding: 20px; width: min(560px, 92vw);
  }
  dialog::backdrop { background: rgba(0, 0, 0, 0.65); }
  .field { margin: 14px 0; }
  .field label { display: block; font-size: 0.88rem; color: var(--muted); margin-bottom: 5px; }
  .field input[type="text"] {
    width: 100%; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--bg); color: var(--text); font-family: ui-monospace, monospace; font-size: 0.9rem;
  }
  pre.preview {
    background: var(--bg); border: 1px solid var(--border); border-radius: 6px;
    padding: 8px 10px; overflow-x: auto; font-size: 0.84rem; margin: 6px 0 0;
  }
  .modal-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 18px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>Steam Launch Commander</h1>
    <div class="actions">
      <button id="exportBtn" type="button">Export</button>
      <button id="importBtn" type="button">Import</button>
      <input id="importFile" type="file" accept=".tar,application/x-tar" hidden>
    </div>
  </header>

  <div class="card">
    <div class="row">
      <div>
        <strong>Enable for all</strong>
        <div id="modeHint" class="muted">Loading...</div>
      </div>
      <label class="switch" aria-label="Enable for all">
        <input id="enableAllToggle" type="checkbox" checked>
        <span class="slider"></span>
      </label>
    </div>
  </div>

  <div id="statusBar" class="status-bar"></div>
  <input id="searchInput" class="search" type="search" placeholder="Filter installed games...">
  <div id="gameList" class="game-list"></div>
</div>

<dialog id="gameDialog">
  <form id="gameForm" method="dialog">
    <h2 id="dlgTitle" style="margin:0 0 12px;font-size:1.15rem;"></h2>
    <div class="row">
      <span>Enabled</span>
      <label class="switch" aria-label="Game enabled">
        <input id="dlgEnabled" type="checkbox">
        <span class="slider"></span>
      </label>
    </div>
    <div class="field">
      <label for="dlgCustom">Custom command (use <code>%command%</code> for the game; leave blank to clear)</label>
      <input id="dlgCustom" type="text" placeholder="e.g. gamemoderun %command% --skip-launcher">
    </div>
    <div class="field">
      <label>Command preview</label>
      <pre id="dlgPreview" class="preview"></pre>
    </div>
    <div class="modal-actions">
      <button id="dlgCancel" type="button">Cancel</button>
      <button class="primary" type="submit">Save</button>
    </div>
  </form>
</dialog>

<script>
let currentState = { enable_all: true, games: [] };
let editingAppId = null;

function setStatus(msg, isError = false) {
  const el = document.getElementById("statusBar");
  el.textContent = msg || "";
  el.className = isError ? "status-bar error" : "status-bar";
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

function render() {
  const toggle = document.getElementById("enableAllToggle");
  toggle.checked = !!currentState.enable_all;
  document.getElementById("modeHint").textContent = currentState.enable_all
    ? "Enabled by default. Flip a title off below to exclude it."
    : "Disabled by default. Flip a title on below to include it.";

  const q = document.getElementById("searchInput").value.trim().toLowerCase();
  const list = document.getElementById("gameList");
  list.innerHTML = "";
  const games = (currentState.games || []).filter(g => !q || g.name.toLowerCase().includes(q));
  if (!games.length) {
    const empty = document.createElement("div");
    empty.className = "muted";
    empty.textContent = "No installed Steam games found.";
    list.appendChild(empty);
    return;
  }

  for (const g of games) {
    const row = document.createElement("div");
    row.className = "game-row";

    const titleBtn = document.createElement("button");
    titleBtn.type = "button";
    titleBtn.className = "game-title";
    titleBtn.textContent = g.name;
    titleBtn.addEventListener("click", () => openGame(g.appid));

    row.appendChild(titleBtn);

    if (g.is_exception) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = currentState.enable_all ? "excluded" : "included";
      row.appendChild(badge);
    }

    const sw = document.createElement("label");
    sw.className = "switch";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !!g.enabled;
    cb.setAttribute("aria-label", g.name);
    cb.addEventListener("change", async () => {
      try {
        await api("/api/games/" + encodeURIComponent(g.appid), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: cb.checked }),
        });
        await loadState();
        setStatus("");
      } catch (err) {
        cb.checked = !cb.checked;
        setStatus(err.message, true);
      }
    });
    const slider = document.createElement("span");
    slider.className = "slider";
    sw.append(cb, slider);
    row.appendChild(sw);
    list.appendChild(row);
  }
}

async function loadState() {
  currentState = await api("/api/state");
  render();
}

async function openGame(appid) {
  try {
    const info = await api("/api/games/" + encodeURIComponent(appid));
    editingAppId = appid;
    document.getElementById("dlgTitle").textContent = info.name || "Game options";
    document.getElementById("dlgEnabled").checked = !!info.enabled;
    document.getElementById("dlgCustom").value = info.custom || "";
    document.getElementById("dlgPreview").textContent = info.command || "";
    document.getElementById("gameDialog").showModal();
  } catch (err) {
    setStatus(err.message, true);
  }
}

document.getElementById("enableAllToggle").addEventListener("change", async (e) => {
  try {
    currentState = await api("/api/enable-all", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: e.target.checked }),
    });
    render();
    setStatus("");
  } catch (err) {
    setStatus(err.message, true);
    await loadState();
  }
});

document.getElementById("searchInput").addEventListener("input", render);

document.getElementById("dlgCancel").addEventListener("click", () => {
  document.getElementById("gameDialog").close();
});

document.getElementById("gameForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!editingAppId) return;
  try {
    const updated = await api("/api/games/" + encodeURIComponent(editingAppId), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: document.getElementById("dlgEnabled").checked,
        custom: document.getElementById("dlgCustom").value,
      }),
    });
    document.getElementById("dlgPreview").textContent = updated.command || "";
    document.getElementById("gameDialog").close();
    await loadState();
    setStatus("Saved options.");
  } catch (err) {
    setStatus(err.message, true);
  }
});

document.getElementById("exportBtn").addEventListener("click", () => {
  window.location.href = "/api/export";
});

document.getElementById("importBtn").addEventListener("click", () => {
  document.getElementById("importFile").click();
});

document.getElementById("importFile").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  try {
    const buf = await file.arrayBuffer();
    const res = await api("/api/import", {
      method: "POST",
      headers: { "Content-Type": "application/x-tar" },
      body: buf,
    });
    currentState = res.state;
    render();
    setStatus("Settings imported.");
  } catch (err) {
    setStatus(err.message, true);
  }
});

loadState().catch(err => setStatus(err.message, true));
</script>
</body>
</html>
"""


class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    cli_path: str | None = None,
    env: dict[str, str] | None = None,
) -> ReusableTCPServer:
    service = PanelService(cli_path=cli_path, env=env)

    class PanelHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _allowed_hosts(self) -> set[str]:
            bound_host, bound_port = self.server.server_address[:2]
            hosts: set[str] = set()
            candidates = [bound_host]
            if bound_host == "127.0.0.1":
                candidates.append("localhost")
            elif bound_host == "localhost":
                candidates.extend(["127.0.0.1", "::1"])
            elif bound_host == "::1":
                candidates.extend(["localhost", "127.0.0.1"])
            for h in candidates:
                formatted = f"[{h}]" if ":" in h and not h.startswith("[") else h
                hosts.add(f"{formatted}:{bound_port}".lower())
                if bound_port == 80:
                    hosts.add(formatted.lower())
            return hosts

        def _check_request_origin(self, require_origin: bool) -> bool:
            allowed = self._allowed_hosts()
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            if not host_hdr or host_hdr not in allowed:
                self._send_json(403, {"error": "forbidden: invalid Host header"})
                return False
            origin_hdr = self.headers.get("Origin")
            if require_origin:
                if not origin_hdr:
                    self._send_json(403, {"error": "forbidden: missing Origin header"})
                    return False
            if origin_hdr is not None:
                parsed_origin = urllib.parse.urlsplit(origin_hdr.strip())
                origin_netloc = parsed_origin.netloc.lower()
                if (
                    parsed_origin.scheme != "http"
                    or parsed_origin.path != ""
                    or parsed_origin.query != ""
                    or parsed_origin.fragment != ""
                    or origin_netloc not in allowed
                    or origin_netloc != host_hdr
                ):
                    self._send_json(403, {"error": "forbidden: invalid Origin header"})
                    return False
            return True

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 10 * 1024 * 1024:
                raise CLIError("request body too large")
            return self.rfile.read(length) if length > 0 else b""

        def do_GET(self) -> None:
            if not self._check_request_origin(require_origin=False):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                if path in ("/", "/index.html"):
                    body = INDEX_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path == "/api/state":
                    self._send_json(200, service.get_state())
                    return
                if path == "/api/export":
                    tar_bytes = service.export_settings()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-tar")
                    self.send_header(
                        "Content-Disposition",
                        'attachment; filename="steam-launch-commander-settings.tar"',
                    )
                    self.send_header("Content-Length", str(len(tar_bytes)))
                    self.end_headers()
                    self.wfile.write(tar_bytes)
                    return
                if path.startswith("/api/games/"):
                    appid = urllib.parse.unquote(path[len("/api/games/"):])
                    self._send_json(200, service.get_game_options(appid))
                    return
                self._send_json(404, {"error": "not found"})
            except CLIError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(500, {"error": str(exc)})

        def do_POST(self) -> None:
            if not self._check_request_origin(require_origin=True):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                raw = self._read_body()
                if path == "/api/enable-all":
                    payload = json.loads(raw.decode("utf-8") or "{}")
                    if not isinstance(payload.get("enabled"), bool):
                        raise CLIError("enabled must be a boolean")
                    self._send_json(200, service.set_enable_all(payload["enabled"]))
                    return
                if path == "/api/import":
                    self._send_json(200, service.import_settings(raw))
                    return
                if path.startswith("/api/games/"):
                    appid = urllib.parse.unquote(path[len("/api/games/"):])
                    payload = json.loads(raw.decode("utf-8") or "{}")
                    enabled = payload.get("enabled")
                    if enabled is not None and not isinstance(enabled, bool):
                        raise CLIError("enabled must be a boolean")
                    custom = payload.get("custom")
                    if custom is not None and not isinstance(custom, str):
                        raise CLIError("custom must be a string")
                    self._send_json(
                        200,
                        service.update_game_options(
                            appid,
                            enabled=enabled,
                            custom=custom,
                            vars_list=payload.get("vars"),
                            prefix_list=payload.get("prefix"),
                            args_list=payload.get("args"),
                        ),
                    )
                    return
                self._send_json(404, {"error": "not found"})
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except CLIError as exc:
                self._send_json(400, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover
                self._send_json(500, {"error": str(exc)})

    return ReusableTCPServer((host, port), PanelHandler)


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    port = int(args[0]) if args else int(os.environ.get("SLC_PANEL_PORT", "8765"))
    host = os.environ.get("SLC_PANEL_HOST", "127.0.0.1")
    server = create_server(host=host, port=port)
    print(f"Steam Launch Commander settings panel: http://{host}:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
