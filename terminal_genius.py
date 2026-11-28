#!/usr/bin/env python3
"""Terminal Genius: local, approval-first terminal bridge over MCP stdio."""
from __future__ import annotations

import argparse
import html
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
import webbrowser

VERSION = "0.1.1"
MAX_OUTPUT = 32_768  # bytes per stream
MAX_TIMEOUT = 120
APPROVAL_TTL = 120
MAX_HISTORY = 32
PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
TERMINAL_STATES = {"completed", "denied", "expired", "cancelled", "timed_out", "failed"}


def safe_env():
    names = {"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC",
             "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "TERM"}
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def checked_command(workspace, argv, cwd=".", timeout=30):
    if not isinstance(argv, list) or not 1 <= len(argv) <= 64:
        raise ValueError("argv must contain 1–64 strings")
    if any(not isinstance(a, str) or len(a) > 4096 or "\x00" in a for a in argv) or not argv[0]:
        raise ValueError("Invalid argument")
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError(f"timeout must be an integer from 1 to {MAX_TIMEOUT}")
    if not isinstance(cwd, str) or not cwd or "\x00" in cwd:
        raise ValueError("Invalid cwd")
    directory = (workspace / cwd).resolve(strict=True)
    if not directory.is_dir() or not directory.is_relative_to(workspace):
        raise ValueError("Working directory must be inside the configured workspace")
    # Resolve the exact executable before asking for approval; do not use a shell.
    raw = argv[0]
    if os.path.isabs(raw) or '/' in raw or '\\' in raw:
        found = str((directory / raw).resolve(strict=True))
    else:
        found = shutil.which(raw, path=os.environ.get("PATH", os.defpath))
    if not found:
        raise ValueError("Executable not found; use an installed executable or absolute path")
    executable = str(Path(found).resolve(strict=True))
    if not Path(executable).is_file():
        raise ValueError("Executable is not a file")
    if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        raise ValueError("Windows batch files are not supported; use an executable")
    return [executable, *argv[1:]], directory, timeout


@dataclass
class Request:
    id: str
    token: str
    argv: list[str]
    cwd: Path
    timeout: int
    reason: str
    created: float = field(default_factory=time.monotonic)
    status: str = "pending"
    result: dict = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)

    def public(self):
        # No approval token or private control URL is returned to the MCP client.
        return {"id": self.id, "status": self.status, **self.result}


def terminate(proc):
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.poll() is None:
            proc.kill()
    except (OSError, ProcessLookupError):
        pass


def run_command(req):
    """Capture bounded output; kill the process group on timeout on POSIX."""
    if req.cancel.is_set():
        return "cancelled", {}
    try:
        proc = subprocess.Popen(req.argv, cwd=req.cwd, env=safe_env(), shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=(os.name == "posix"))
    except OSError as exc:
        return "failed", {"error": str(exc)}
    buffers = [bytearray(), bytearray()]
    truncated = [False, False]

    def drain(pipe, idx):
        try:
            while True:
                chunk = pipe.read(4096)
                if not chunk:
                    break
                room = MAX_OUTPUT - len(buffers[idx])
                buffers[idx].extend(chunk[:room])
                if len(chunk) > room:
                    truncated[idx] = True
        except (OSError, ValueError):
            pass
        finally:
            pipe.close()

    readers = [threading.Thread(target=drain, args=(pipe, i), daemon=True)
               for i, pipe in enumerate((proc.stdout, proc.stderr))]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + req.timeout
    state = "completed"
    while proc.poll() is None:
        if req.cancel.wait(0.05):
            state = "cancelled"
            terminate(proc)
            break
        if time.monotonic() >= deadline:
            state = "timed_out"
            terminate(proc)
            break
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        terminate(proc)
    # Kill same-group children which outlived the parent, then drain their pipes.
    # Detached processes are outside this best-effort cleanup boundary.
    if os.name == "posix":
        terminate(proc)
    for reader in readers:
        reader.join(timeout=0.5)
    return state, {"exit_code": proc.poll(),
                   "stdout": bytes(buffers[0]).decode("utf-8", errors="replace"),
                   "stderr": bytes(buffers[1]).decode("utf-8", errors="replace"),
                   "stdout_truncated": truncated[0] or readers[0].is_alive(),
                   "stderr_truncated": truncated[1] or readers[1].is_alive()}


class Bridge:
    def __init__(self, workspace, opener=webbrowser.open):
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("Workspace must be a directory")
        self.opener = opener
        self.lock = threading.RLock()
        self.requests = OrderedDict()
        self.closed = False
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), ApprovalHandler)
        self.http.bridge = self
        self.http.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self.http.server_port}"
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def expire(self):
        for req in self.requests.values():
            if req.status == "pending" and time.monotonic() - req.created >= APPROVAL_TTL:
                req.status = "expired"

    def request(self, argv, cwd=".", timeout=30, reason=""):
        if not isinstance(reason, str) or len(reason) > 1000:
            raise ValueError("reason must be a string of at most 1000 characters")
        argv, directory, timeout = checked_command(self.workspace, argv, cwd, timeout)
        with self.lock:
            self.expire()
            if self.closed:
                raise ValueError("Bridge is stopped")
            if any(r.status in {"pending", "running"} for r in self.requests.values()):
                raise ValueError("One request is already active; check its status before submitting another")
            while len(self.requests) >= MAX_HISTORY:
                self.requests.popitem(last=False)
            req = Request(secrets.token_hex(12), secrets.token_urlsafe(32), argv, directory, timeout, reason)
            self.requests[req.id] = req
        url = f"{self.origin}/{req.token}"
        # The unguessable local approval URL is only passed to the browser, not the AI.
        try:
            opened = self.opener(url)
        except Exception:
            opened = False
        if not opened:
            with self.lock:
                if req.status == "pending":
                    req.status = "failed"
                    req.result = {"error": "Could not open a local browser; no command was executed"}
        with self.lock:
            return req.public()

    def status(self, request_id):
        if not isinstance(request_id, str):
            raise ValueError("Invalid request id")
        with self.lock:
            self.expire()
            if request_id not in self.requests:
                raise ValueError("Unknown or evicted request id")
            return self.requests[request_id].public()

    def by_token(self, token):
        with self.lock:
            self.expire()
            return next((r for r in self.requests.values() if secrets.compare_digest(r.token, token)), None)

    def action(self, req, action):
        with self.lock:
            self.expire()
            if req.id not in self.requests or self.closed:
                return False
            if action == "approve" and req.status == "pending":
                req.status = "running"
                threading.Thread(target=self.worker, args=(req,), daemon=True).start()
                return True
            if action == "deny" and req.status == "pending":
                req.status = "denied"
                return True
            if action == "cancel" and req.status == "running":
                req.cancel.set()
                return True
            return False

    def worker(self, req):
        try:
            status, result = run_command(req)
        except Exception as exc:
            status, result = "failed", {"error": str(exc)}
        with self.lock:
            req.status, req.result = status, result

    def close(self):
        with self.lock:
            self.closed = True
            for req in self.requests.values():
                if req.status == "pending":
                    req.status = "denied"
                elif req.status == "running":
                    req.cancel.set()
        self.http.shutdown()
        self.http.server_close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with self.lock:
                if not any(r.status == "running" for r in self.requests.values()):
                    break
            time.sleep(0.05)


CSS = """*{box-sizing:border-box}body{margin:0;background:#10141a;color:#edf2f7;font:16px system-ui,sans-serif}main{max-width:760px;margin:6vh auto;padding:28px}header{color:#8be3ba;font-size:13px;letter-spacing:.16em;text-transform:uppercase;font-weight:700}h1{font-size:36px;margin:10px 0}p{line-height:1.55;color:#b7c3d0}section{background:#1b222c;border:1px solid #34404e;padding:20px;border-radius:12px;margin:20px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#10141a;padding:16px;border-radius:8px;color:#e3eaf4}small{color:#aab9c8}button,a{font:inherit}button{cursor:pointer;border:1px solid #647182;background:#253244;color:#fff;padding:12px 20px;border-radius:8px;margin:4px 8px 4px 0}button.approve{background:#24664a;border-color:#67c89b}a{color:#8be3ba}.warning{color:#ffcf8c}strong{color:#fff}"""


class ApprovalHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log capability URLs.

    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def request_item(self):
        path = urlsplit(self.path).path
        if not self.valid_host() or not path.startswith("/") or "/" in path[1:]:
            return None
        token = path[1:]
        if len(token) != 43 or not token.isascii():
            return None
        return self.server.bridge.by_token(token)

    def respond(self, status, content):
        data = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        req = self.request_item()
        if not req:
            return self.respond(404, "Not found")
        with self.server.bridge.lock:
            status = req.status
            argv = html.escape(json.dumps(req.argv, indent=2, ensure_ascii=True))
            cwd = html.escape(str(req.cwd))
            reason = html.escape(req.reason or "No reason supplied")
            token = html.escape(req.token)
            result = html.escape(json.dumps(req.result, indent=2, ensure_ascii=False))
        buttons = ""
        if status == "pending":
            buttons = '<button class="approve" name="action" value="approve">Approve once</button><button name="action" value="deny">Deny</button>'
        elif status == "running":
            buttons = '<button name="action" value="cancel">Stop command</button>'
        self.respond(200, f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Terminal Genius | Local approval</title><style>{CSS}</style><main><header>Terminal Genius / local approval</header><h1>{html.escape(status.capitalize())}</h1><p>Review this exact command. It runs with your operating-system account permissions.</p><section><small>AI's stated reason (untrusted)</small><p>{reason}</p><small>Executable and arguments</small><pre>{argv}</pre><small>Working directory</small><pre>{cwd}</pre><small>Timeout: {req.timeout} seconds</small></section><p class="warning">A command can read or modify files outside this directory, access the network, or start other processes. Only approve commands you understand.</p><form method="post" action="/{token}">{buttons}</form><p><a href="/{token}">Refresh status</a> · Pending approval expires after {APPROVAL_TTL} seconds.</p>{f'<section><small>Result</small><pre>{result}</pre></section>' if status in TERMINAL_STATES else ''}</main></html>''')

    def do_POST(self):
        req = self.request_item()
        if not req or self.headers.get("Origin") != self.server.bridge.origin:
            return self.respond(403, "Forbidden")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 256 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode("ascii"), max_num_fields=2)
            action = fields["action"][0]
        except (ValueError, KeyError, UnicodeError):
            return self.respond(400, "Invalid request")
        if not self.server.bridge.action(req, action):
            return self.respond(409, "Request is no longer actionable. Refresh the approval page.")
        self.send_response(303)
        self.send_header("Location", "/" + req.token)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()


TOOLS = [
    {"name": "request_command", "description": "Request a local command. Opens a separate local approval page; never runs until the human approves. Use explicit argv, not shell syntax. Return a request ID; check status after the human has reviewed it.",
     "inputSchema": {"type": "object", "properties": {
         "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 64},
         "cwd": {"type": "string", "default": "."}, "timeout": {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT, "default": 30},
         "reason": {"type": "string", "maxLength": 1000}}, "required": ["argv"], "additionalProperties": False},
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True}},
    {"name": "command_status", "description": "Get a request's status and bounded stdout/stderr. If pending, wait for the person to approve or deny in their browser; don't repeatedly poll.",
     "inputSchema": {"type": "object", "properties": {"request_id": {"type": "string"}}, "required": ["request_id"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True}},
    {"name": "workspace_info", "description": "Show the configured working directory and approval policy. Does not run a command.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}, "annotations": {"readOnlyHint": True}}
]


def call_tool(bridge, name, args):
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    if name == "request_command":
        if set(args) - {"argv", "cwd", "timeout", "reason"} or "argv" not in args:
            raise ValueError("Invalid request_command arguments")
        return bridge.request(**args)
    if name == "command_status":
        if set(args) != {"request_id"}:
            raise ValueError("request_id is required")
        return bridge.status(args["request_id"])
    if name == "workspace_info" and not args:
        return {"workspace": str(bridge.workspace), "version": VERSION, "approval": "required for every command", "parallel_commands": 1, "sandbox": False}
    raise ValueError("Unknown tool or invalid arguments")


def rpc(bridge, message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in message:
        return None  # notifications (including notifications/initialized)
    ident = message["id"]
    method, params = message["method"], message.get("params", {})
    response = {"jsonrpc": "2.0", "id": ident}
    if not isinstance(params, dict):
        return {**response, "error": {"code": -32602, "message": "Invalid params"}}
    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str):
            return {**response, "error": {"code": -32602, "message": "protocolVersion is required"}}
        return {**response, "result": {"protocolVersion": version if version in PROTOCOLS else "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "terminal-genius", "version": VERSION}, "instructions": "Every command requires separate human approval in a local browser. Never request secrets or approval bypasses."}}
    if method == "ping":
        return {**response, "result": {}}
    if method == "tools/list":
        return {**response, "result": {"tools": TOOLS}}
    if method == "tools/call":
        try:
            result = call_tool(bridge, params.get("name"), params.get("arguments", {}))
            return {**response, "result": {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}]}}
        except (ValueError, OSError, TypeError) as exc:
            return {**response, "result": {"isError": True, "content": [{"type": "text", "text": str(exc)}]}}
    return {**response, "error": {"code": -32601, "message": "Method not found"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"Terminal Genius {VERSION}")
    parser.add_argument("--workspace", required=True, help="Existing directory for command working directories (not a sandbox)")
    parser.add_argument("--demo", action="store_true", help="Open an approval page for a harmless test command instead of MCP")
    args = parser.parse_args()
    bridge = Bridge(args.workspace)
    def stop_on_signal(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop_on_signal)
    try:
        if args.demo:
            req = bridge.request([sys.executable, "-c", "print('Terminal Genius is connected!')"], reason="Harmless local connectivity test")
            print("Review the command in your browser.", flush=True)
            while True:
                state = bridge.status(req["id"])
                if state["status"] in TERMINAL_STATES:
                    print(json.dumps(state, indent=2)); break
                time.sleep(0.25)
        else:
            # MCP stdio: one UTF-8 JSON-RPC message per line; stdout is protocol only.
            for line in sys.stdin:
                if not line.strip():
                    continue
                try:
                    message = json.loads(line)
                    result = rpc(bridge, message)
                except (ValueError, RecursionError):
                    result = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                if result is not None:
                    print(json.dumps(result, ensure_ascii=True), flush=True)
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
