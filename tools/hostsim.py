#!/usr/bin/env python3
"""ZeroTermux host simulator for protocol 3 (standard library only).

Runs a schema 3 plugin on a computer the way the app would: starts its program
or one-shot scripts, does the handshake, replays calls and region invocations,
answers the host API (with capability checks), applies the interception rules
(outcomes, budgets, skips, trace) and detects the three failures of doc 2.10
(protocol errors, stuck, crash). The behaviour follows the protocol 3 spec
(doc 2.2-2.9, 3.8, 4.3, 5.2-5.9); region contracts are approximated by a small
table (see DEFAULT_REGIONS) because the real ones live in the app. Intercepts with
"engine": "js" are refused: the app's JavaScript engine is not simulated.

    python3 tools/hostsim.py plugins/dev.example.workspace --steps steps.json

steps.json is a list of steps, each one of
    {"call": "action/run", "params": {...}, "mode": "program"|"once"}
    {"region": "session.open@1", "args": {...}, "context": {"origin": "person"}}
    {"event": "session.list", "data": {...}}
    {"sleep": 0.5}
The result is printed as JSON: one entry per step (result or error) and the
simulated host state (storage, surfaces, logs, calls, traces).
"""

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

PROTOCOL = 3
# Time budgets (seconds of the ring's own time, see _own): a resident program answers each
# ring in 2 s; a one-shot script gets 5 s per ring, both stages of a two-stage script together;
# the whole chain gets 10 s. The coordinator fixed these numbers, keep them in step with the app.
DEFAULT_LIMITS = {
    "maxLineBytes": 1 << 20, "programLinkBudgetMs": 2000, "scriptLinkBudgetMs": 5000, "chainBudgetMs": 10000,
    "streamLinkBudgetMs": 40, "handshakeTimeoutMs": 10000, "idleStopMs": 300000,
    "maxInFlight": 16,
}
SHUTDOWN_MS = 5000
EXIT_GRACE_MS = 2000
VIOLATIONS_PER_MINUTE = 16
CONSECUTIVE_TIMEOUTS = 3
LOG_PER_SECOND = 50

# Error codes (doc 2.7).
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND = -32700, -32600, -32601
INVALID_PARAMS, INTERNAL_ERROR, REQUEST_CANCELLED = -32602, -32603, -32800
NOT_GRANTED, NOT_DECLARED, NOT_AVAILABLE, NOT_FOUND = -32001, -32002, -32003, -32004
DENIED, BUSY, TOO_LARGE, INVALID_STATE = -32005, -32006, -32007, -32008
TIMEOUT, SUSPENDED, CHAIN_CANCELLED, CHAIN_FAILED = -32009, -32010, -32011, -32012
PLUGIN_FAILED = -32050

CAPABILITY_FOR = {
    "environment/get": "read-environments", "environment/list": "read-environments",
    "session/get": "read-sessions", "session/list": "read-sessions",
    "phone/notify": "notify", "phone/readClipboard": "clipboard",
    "phone/writeClipboard": "clipboard", "phone/share": "share", "phone/open": "open",
    "phone/pickFile": "pick-file", "phone/saveFile": "save-file", "phone/vibrate": "vibrate",
    "secret/get": "secrets", "storage/get": "storage", "storage/set": "storage",
    "storage/delete": "storage", "storage/list": "storage", "plugin/call": "plugin-calls",
}
EVENT_CAPABILITY = {"environment.state": "read-environments", "session.list": "read-sessions"}
BEHAVIORS = ("observe", "modify-args", "modify-result", "cancel", "replace")
# Call deadlines in seconds (doc 3.8); None means no limit.
CALL_DEADLINE_S = {
    "info/get": 10, "panel/load": 30, "ui/load": 30, "data/load": 30, "export/call": 60,
    "task/run": 300,
}
RESIDENT_CALLS = ("runtime/start", "service/start", "status/start", "ui/load")
STORAGE_KEY_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-")

# The real contracts live in the app (doc/schema/regions). This table keeps the
# fields the rules of doc 5.3 and 5.4 need: the category, the behaviors with their
# sensitivity and experimental marks, and which fields are read-only, append-only or
# modifiable (arguments and results alike). Regenerate it from the app's JSON when a
# region changes.
DEFAULT_REGIONS = {
    'environment.create@1': {'category': 'blocking', 'sensitivity': 'sensitive', 'experimental': False, 'offers': ['observe', 'modify-args', 'cancel'], 'behaviors': {'observe': {'sensitivity': 'normal', 'experimental': False}, 'modify-args': {'sensitivity': 'sensitive', 'experimental': False}, 'cancel': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['distribution', 'runtime', 'pluginRuntime'], 'appendonly': [], 'modifiable': ['name', 'profile']},
    'environment.details@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': ['rows'], 'modifiable': []},
    'environment.start@1': {'category': 'blocking', 'sensitivity': 'sensitive', 'experimental': False, 'offers': ['observe', 'modify-args', 'cancel', 'replace'], 'behaviors': {'observe': {'sensitivity': 'normal', 'experimental': False}, 'modify-args': {'sensitivity': 'sensitive', 'experimental': False}, 'cancel': {'sensitivity': 'normal', 'experimental': False}, 'replace': {'sensitivity': 'sensitive', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': ['variables', 'binds'], 'modifiable': []},
    'environment.stop@1': {'category': 'blocking', 'sensitivity': 'sensitive', 'experimental': False, 'offers': ['observe', 'replace'], 'behaviors': {'observe': {'sensitivity': 'normal', 'experimental': False}, 'replace': {'sensitivity': 'sensitive', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': [], 'modifiable': []},
    'home.entries@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': [], 'appendonly': ['entries'], 'modifiable': []},
    'plugin.settings@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['plugin'], 'appendonly': [], 'modifiable': ['opens']},
    'session.close@1': {'category': 'notification', 'sensitivity': 'normal', 'experimental': False, 'offers': ['observe'], 'behaviors': {'observe': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['session'], 'appendonly': [], 'modifiable': []},
    'session.input@1': {'category': 'streaming', 'sensitivity': 'high-risk', 'experimental': True, 'offers': ['observe', 'modify-args', 'cancel'], 'behaviors': {'observe': {'sensitivity': 'high-risk', 'experimental': False}, 'modify-args': {'sensitivity': 'high-risk', 'experimental': False}, 'cancel': {'sensitivity': 'high-risk', 'experimental': False}}, 'readonly': ['session'], 'appendonly': [], 'modifiable': ['bytes']},
    'session.open@1': {'category': 'blocking', 'sensitivity': 'sensitive', 'experimental': False, 'offers': ['observe', 'modify-args', 'cancel', 'replace'], 'behaviors': {'observe': {'sensitivity': 'normal', 'experimental': False}, 'modify-args': {'sensitivity': 'sensitive', 'experimental': False}, 'cancel': {'sensitivity': 'normal', 'experimental': False}, 'replace': {'sensitivity': 'sensitive', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': [], 'modifiable': ['command', 'workingDirectory', 'variables', 'title']},
    'session.output@1': {'category': 'streaming', 'sensitivity': 'high-risk', 'experimental': False, 'offers': ['observe', 'modify-args'], 'behaviors': {'observe': {'sensitivity': 'high-risk', 'experimental': False}, 'modify-args': {'sensitivity': 'high-risk', 'experimental': True}}, 'readonly': ['session'], 'appendonly': [], 'modifiable': ['bytes']},
    'settings.entries@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': [], 'appendonly': ['rows'], 'modifiable': []},
    'terminal.colorScheme@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': ['schemes'], 'modifiable': []},
    'terminal.decorations@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': ['rules'], 'modifiable': []},
    'terminal.gesture@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': [], 'modifiable': ['bindings', 'selection']},
    'terminal.keyboard@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': [], 'modifiable': ['showOnOpen', 'suggestions', 'keys']},
    'terminal.keys@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment'], 'appendonly': ['layouts', 'additions'], 'modifiable': []},
    'terminal.layout@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': ['layouts'], 'modifiable': []},
    'terminal.menu@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': ['entries'], 'modifiable': []},
    'terminal.render@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': ['renderers'], 'modifiable': []},
    'terminal.status@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': False, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': ['lines'], 'modifiable': []},
    'terminal.toolbar@1': {'category': 'surface', 'sensitivity': 'normal', 'experimental': True, 'offers': ['modify-result'], 'behaviors': {'modify-result': {'sensitivity': 'normal', 'experimental': False}}, 'readonly': ['environment', 'session'], 'appendonly': [], 'modifiable': ['items']},
}


class RpcErr(Exception):
    def __init__(self, code, message, data=None):
        super().__init__("%s (%s)" % (message, code))
        self.code, self.message, self.data = code, message, data

    def as_error(self):
        err = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


class HostTimeout(Exception):
    """The plugin did not answer within the deadline."""


class ChainCancelled(Exception):
    def __init__(self, plugin, reason):
        super().__init__(reason)
        self.plugin, self.reason = plugin, reason


def compact(message):
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False)


def sanitize_reason(reason):
    """Doc 5.8: 1-200 characters after trimming, no control characters, else none."""
    if not isinstance(reason, str):
        return None
    text = reason.strip()
    if not 1 <= len(text) <= 200 or any(ord(c) < 32 or ord(c) == 127 for c in text):
        return None
    return text


class Manifest:
    def __init__(self, plugin_dir):
        self.dir = os.path.abspath(plugin_dir)
        with open(os.path.join(self.dir, "plugin.json"), encoding="utf-8") as fh:
            self.data = json.load(fh)
        if self.data.get("schema") != 3:
            raise ValueError("hostsim runs schema 3 plugins only")
        self.id = self.data["id"]
        self.version = self.data.get("version", "0.0.0")
        self.capabilities = list(self.data.get("capabilities", []))
        self.intercepts = list(self.data.get("intercepts", []))
        program = (self.data.get("contributes") or {}).get("program")
        self.program_script = program["script"] if program else None
        self.activation = list((program or {}).get("activation", []))

    def intercept(self, region):
        return next((i for i in self.intercepts if i["region"] == region), None)


def check_intercepts(manifest, regions):
    """The app refuses a declaration whose behavior the region does not offer; so does the simulator."""
    for item in manifest.intercepts:
        if "engine" in item:
            # The app's JavaScript engine runs these scripts; the simulator has none.
            raise ValueError("%s declares an engine for %s; the simulator does not run engine scripts"
                             % (manifest.id, item["region"]))
        spec = regions.get(item["region"])
        if spec is None:
            continue
        outside = [b for b in item.get("may", []) if b not in spec.get("offers", [])]
        if outside:
            raise ValueError("%s declares %s, which %s does not offer"
                             % (manifest.id, ", ".join(outside), item["region"]))


class Scenario:
    """The simulated world: environment, sessions, secrets, other plugins, phone answers."""

    def __init__(self, data=None):
        data = data or {}
        self.environment = data.get("environment") or {
            "id": 1, "name": "Debian", "os": {"id": "debian", "idLike": [], "versionId": "13"},
            "runtime": "proot", "root": True, "state": "running"}
        self.sessions = data.get("sessions", [])
        self.secrets = data.get("secrets", {})
        self.plugins = data.get("plugins", {})  # id -> operation -> {"result": ...} | {"error": text}
        self.phone = data.get("phone", {})
        self.locale = data.get("locale", "en")
        self.foreground = data.get("foreground", True)
        self.storage = {"plugin": dict(data.get("storage", {})), "environment": {}}


class Instance:
    """One plugin process speaking protocol 3 over pipes."""

    def __init__(self, sim, cmd, mode, env, inject=None):
        self.sim, self.cmd, self.mode = sim, cmd, mode
        self.env = env
        self.inject = inject or {}
        self.pending = {}
        self.pending_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.next_id = 0
        self.registrations = {}   # region -> {"behaviors": [...], "sessions": ...}
        self.subscriptions = set()
        self.invocations = {}     # invocation id -> link state (for hook/next)
        self.violations = collections.deque()
        self.timeouts_in_a_row = 0
        self.inflight = 0
        self.log_times = collections.deque()
        self.events = []          # run/progress, run/status, run/open, status/line
        self.stderr = collections.deque(maxlen=200)
        self.state = "starting"
        self.exit_reason = None
        self.stopping = False
        self.handshake_ms = None
        self.seen = 0
        self.pool = ThreadPoolExecutor(max_workers=32)
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd=sim.manifest.dir)
        self.started = time.monotonic()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    # ---- writing ------------------------------------------------------

    def send(self, message):
        message = dict({"jsonrpc": "2.0"}, **message)
        data = compact(message).encode("utf-8") + b"\n"
        with self.write_lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass

    def notify(self, method, params=None):
        self.send({"method": method} if params is None else {"method": method, "params": params})

    def request_async(self, method, params=None):
        with self.pending_lock:
            self.next_id += 1
            rid = self.next_id
            slot = {"event": threading.Event(), "response": None}
            self.pending[rid] = slot
        msg = {"id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        return rid, slot

    def wait_slot(self, rid, slot, timeout_s):
        """Waits for the answer; on timeout cancels the request (doc 2.5, 2.10)."""
        if not slot["event"].wait(timeout_s):
            self.notify("$/cancel", {"id": rid})
            with self.pending_lock:
                self.pending.pop(rid, None)
            self.timeouts_in_a_row += 1
            if self.timeouts_in_a_row >= CONSECUTIVE_TIMEOUTS:
                self.kill("stuck")
            raise HostTimeout()
        self.timeouts_in_a_row = 0
        resp = slot["response"]
        if "error" in resp:
            err = resp["error"]
            raise RpcErr(err.get("code", INTERNAL_ERROR), err.get("message", ""), err.get("data"))
        return resp.get("result")

    def request(self, method, params=None, timeout_s=None):
        rid, slot = self.request_async(method, params)
        return self.wait_slot(rid, slot, timeout_s)

    # ---- reading ------------------------------------------------------

    def _read_stderr(self):
        for raw in self.proc.stderr:
            self.stderr.append(raw.decode("utf-8", "replace").rstrip())
        self.proc.stderr.close()

    def _read_stdout(self):
        limit = self.sim.limits["maxLineBytes"]
        out = self.proc.stdout
        while True:
            raw = out.readline(limit + 2)
            if not raw:
                break
            if not raw.endswith(b"\n") and len(raw) > limit:
                while True:
                    rest = out.readline(limit)
                    if not rest or rest.endswith(b"\n"):
                        break
                self._violation(INVALID_REQUEST, "line too long")
                continue
            self.seen += 1
            for _ in range(int(self.inject.get("garbage", 0))):
                self._violation(PARSE_ERROR, "injected garbage")
            crash_after = self.inject.get("crash_after")
            if crash_after is not None and self.seen > crash_after:
                self.kill("crashed", expected=False)
                break
            self._handle_line(raw.rstrip(b"\r\n"))
        self._exited()

    def _violation(self, code, text):
        now = time.monotonic()
        self.violations.append(now)
        while self.violations and now - self.violations[0] > 60:
            self.violations.popleft()
        self.sim.debug("protocol violation: %s" % text)
        self.send({"id": None, "error": {"code": code, "message": text}})
        if len(self.violations) > VIOLATIONS_PER_MINUTE:
            self.kill("protocol-error")

    def _handle_line(self, raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self._violation(PARSE_ERROR, "invalid UTF-8")
        try:
            msg = json.loads(text)
        except ValueError:
            return self._violation(PARSE_ERROR, "not JSON")
        if isinstance(msg, list):
            return self._violation(INVALID_REQUEST, "batches are not supported")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return self._violation(INVALID_REQUEST, "not JSON-RPC 2.0")
        method = msg.get("method")
        if method is None:
            if "id" not in msg or ("result" not in msg) == ("error" not in msg):
                return self._violation(INVALID_REQUEST, "malformed response")
            if self.inject.get("hang"):
                return None
            with self.pending_lock:
                slot = self.pending.pop(msg["id"], None)
            if slot is None:
                self.sim.debug("late response for %r ignored" % (msg["id"],))
            else:
                slot["response"] = msg
                slot["event"].set()
        elif not isinstance(method, str):
            self._violation(INVALID_REQUEST, "method must be a string")
        elif "id" in msg:
            rid = msg["id"]
            if rid is None or isinstance(rid, (bool, float, list, dict)):
                return self._violation(INVALID_REQUEST, "bad id")
            params = msg.get("params", {})
            if not isinstance(params, dict):
                self.send({"id": rid, "error": {"code": INVALID_PARAMS, "message": "params must be an object"}})
            elif self.inflight >= self.sim.limits["maxInFlight"]:
                self.send({"id": rid, "error": {"code": BUSY, "message": "too many requests"}})
            else:
                self.inflight += 1
                self.pool.submit(self._serve, rid, method, params)
        else:
            self._on_notification(method, msg.get("params") or {})
        return None

    def _on_notification(self, method, params):
        if method == "log/write":
            now = time.monotonic()
            self.log_times.append(now)
            while self.log_times and now - self.log_times[0] > 1:
                self.log_times.popleft()
            if len(self.log_times) > LOG_PER_SECOND:
                return
            self.sim.logs.append({"plugin": self.sim.manifest.id, **params})
        elif method in ("run/progress", "run/status", "run/open", "status/line"):
            self.events.append({"method": method, **params})
        elif method != "$/cancel":
            self.sim.debug("unknown notification %s ignored" % method)

    def _serve(self, rid, method, params):
        try:
            result = self.sim.host_api(self, method, params)
            self.send({"id": rid, "result": result})
        except RpcErr as err:
            self.send({"id": rid, "error": err.as_error()})
        except Exception as exc:  # a simulator bug must be visible, not a hang
            self.send({"id": rid, "error": {"code": INTERNAL_ERROR, "message": repr(exc)}})
        finally:
            self.inflight -= 1

    # ---- end of life --------------------------------------------------

    def kill(self, reason, expected=True):
        if self.exit_reason is None:
            self.exit_reason = reason
        try:
            self.proc.kill()
        except OSError:
            pass

    def _exited(self):
        self.proc.wait()
        self.proc.stdout.close()
        if self.exit_reason is None:
            self.exit_reason = "exited" if self.stopping else "crashed"
        self.state = "stopped" if self.stopping else "crashed"
        with self.pending_lock:
            slots, self.pending = list(self.pending.values()), {}
        for slot in slots:
            slot["response"] = {"error": {"code": INTERNAL_ERROR, "message": "plugin exited early"}}
            slot["event"].set()

    def stop(self):
        """Doc 2.9: shutdown request, exit notification, then kill after the grace period."""
        self.stopping = True
        if self.proc.poll() is None:
            try:
                self.request("shutdown", timeout_s=SHUTDOWN_MS / 1000)
            except (HostTimeout, RpcErr):
                pass
            self.notify("exit")
            try:
                self.proc.wait(EXIT_GRACE_MS / 1000)
            except subprocess.TimeoutExpired:
                self.kill("killed")
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.pool.shutdown(wait=False)


class HostSim:
    """The simulated app for one plugin."""

    def __init__(self, plugin_dir, scenario=None, launcher=None, regions=None, limits=None,
                 zt_sh=None, inject=None, debug=False):
        self.manifest = Manifest(plugin_dir)
        self.scenario = scenario if isinstance(scenario, Scenario) else Scenario(scenario)
        self.launcher = launcher or (lambda script: ["/bin/sh", script])
        self.regions = regions or DEFAULT_REGIONS
        check_intercepts(self.manifest, self.regions)
        self.limits = dict(DEFAULT_LIMITS, **(limits or {}))
        self.zt_sh = zt_sh
        self.inject = inject or {}
        self._debug = debug
        self.data_dir = tempfile.mkdtemp(prefix="hostsim-data-")
        self.instance = None
        self.logs = []
        self.calls = []        # (method, params) of every host API request served
        self.surfaces = {}     # (region, scope-json) -> value
        self.traces = []
        self.views = set()
        self.ui_updates = []
        self.phone_log = []
        self.suspended = set()
        self.lock = threading.Lock()

    def debug(self, text):
        if self._debug:
            print("hostsim: " + text, file=sys.stderr)

    # ---- process management -------------------------------------------

    def _env(self, mode, method=None):
        env = dict(os.environ)
        env.update({
            "ZT_PROTOCOL": "3", "ZT_MODE": mode, "ZT_PLUGIN_ID": self.manifest.id,
            "ZT_PLUGIN_DIR": self.manifest.dir, "ZT_PLUGIN_DATA": self.data_dir,
            "ZT_LOCALE": self.scenario.locale, "ZT_ENV_ID": str(self.scenario.environment["id"]),
            "ZT_OS_ID": self.scenario.environment["os"]["id"],
            "ZT_RUNTIME": self.scenario.environment["runtime"],
        })
        if self.zt_sh:
            env["ZT_PLUGIN_LIB"] = self.zt_sh
        if method:
            env["ZT_METHOD"] = method
        return env

    def _declarations(self):
        out = []
        for item in self.manifest.intercepts:
            if item.get("script"):
                continue
            spec = self.regions.get(item["region"], {})
            out.append({"region": item["region"], "may": item["may"], "order": item.get("order", "normal"),
                        "experimental": bool(item.get("experimental")),
                        "category": spec.get("category", "blocking"),
                        "suspended": item["region"] in self.suspended})
        return out

    def initialize_params(self, mode, reason):
        m = self.manifest
        return {
            "protocol": PROTOCOL, "mode": mode, "startReason": reason,
            "host": {"versionCode": 6, "versionName": "1.1.1-ep.1", "locale": self.scenario.locale},
            "plugin": {"id": m.id, "version": m.version, "dir": m.dir, "dataDir": self.data_dir},
            "environment": self.scenario.environment, "capabilities": m.capabilities,
            "declarations": self._declarations() if mode == "program" else [],
            "limits": self.limits,
        }

    def _script_path(self, rel):
        return os.path.join(self.manifest.dir, rel)

    def start_program(self, reason=None):
        """Starts the program and runs the handshake of doc 2.8. Returns the instance."""
        if self.instance and self.instance.proc.poll() is None and self.instance.state == "running":
            return self.instance
        if not self.manifest.program_script:
            raise RpcErr(NOT_AVAILABLE, "plugin declares no program")
        inst = Instance(self, self.launcher(self._script_path(self.manifest.program_script)),
                        "program", self._env("program"), self.inject)
        self.instance = inst
        params = self.initialize_params("program", reason or {"kind": "call"})
        try:
            result = inst.request("initialize", params, self.limits["handshakeTimeoutMs"] / 1000)
        except (HostTimeout, RpcErr) as exc:
            inst.kill("handshake-failed")
            raise RpcErr(INTERNAL_ERROR, "handshake failed: %s" % exc)
        if not isinstance(result, dict) or result.get("protocol") != PROTOCOL:
            inst.notify("exit")
            inst.kill("handshake-failed")
            raise RpcErr(INTERNAL_ERROR, "plugin did not answer protocol 3")
        inst.handshake_ms = int((time.monotonic() - inst.started) * 1000)
        reg_status = [self._register(inst, r.get("region"), r.get("behaviors"), r.get("sessions"))
                      for r in result.get("registrations", [])]
        sub_status = [self._subscribe_one(inst, e) for e in result.get("subscriptions", [])]
        inst.notify("initialized", {"registrations": reg_status, "subscriptions": sub_status})
        inst.state = "running"
        return inst

    def stop(self):
        if self.instance:
            self.instance.stop()
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    # ---- calls --------------------------------------------------------

    def call(self, method, params=None, mode=None, timeout_s=None):
        """Replays one contribution call (action/run, info/get, ...). Returns the result.

        Raises RpcErr for an error answer (PLUGIN_FAILED carries the user's sentence)
        and HostTimeout when the call's deadline passes.
        """
        params = params or {}
        if method == "ui/load" and isinstance(params.get("view"), str):
            # The app opens the page instance before it loads, so ui/update can address it.
            self.open_view(params["view"])
        mode = mode or ("program" if self.manifest.program_script and self._program_wanted(params) else "once")
        timeout_s = timeout_s if timeout_s is not None else CALL_DEADLINE_S.get(method)
        if mode == "program":
            inst = self.start_program({"kind": "call"})
            return inst.request(method, params, timeout_s)
        script = params.get("script") or self._once_script(method)
        return self.once_call(script, method, {k: v for k, v in params.items() if k != "script"}, timeout_s)

    def _program_wanted(self, params):
        return not params.get("script")

    def _once_script(self, method):
        raise RpcErr(INVALID_PARAMS, "pass params.script (a package path) for a one-shot call of %s" % method)

    def once_call(self, script, method, params, timeout_s=None):
        """Doc 2.1 once mode: initialize and the call go out together, then the process is closed."""
        inst = Instance(self, self.launcher(self._script_path(script)), "once",
                        self._env("once", method), self.inject)
        try:
            init_id, init_slot = inst.request_async("initialize", self.initialize_params("once", {"kind": "call"}))
            rid, slot = inst.request_async(method, params)
            try:
                return inst.wait_slot(rid, slot, timeout_s)
            finally:
                if method not in RESIDENT_CALLS:
                    inst.stop()
                    self.last_once = inst
        except HostTimeout:
            inst.kill("timeout")
            raise
        finally:
            self.last_once = inst

    # ---- host API -----------------------------------------------------

    def host_api(self, inst, method, params):
        self.calls.append((method, params))
        needed = CAPABILITY_FOR.get(method)
        if needed and needed not in self.manifest.capabilities:
            raise RpcErr(NOT_GRANTED, "capability not granted", {"capability": needed})
        handler = getattr(self, "_api_" + method.replace("/", "_"), None)
        if handler is None:
            raise RpcErr(METHOD_NOT_FOUND, "method not found: %s" % method)
        return handler(inst, params)

    @staticmethod
    def _need(params, name, kind):
        value = params.get(name)
        if not isinstance(value, kind) or isinstance(value, bool) and kind is not bool:
            raise RpcErr(INVALID_PARAMS, "bad params", {"problems": [{"path": name, "problem": "expected %s" % kind.__name__}]})
        return value

    @staticmethod
    def _only(params, allowed):
        extra = sorted(set(params) - set(allowed))
        if extra:
            raise RpcErr(INVALID_PARAMS, "unknown members", {"problems": [{"path": k, "problem": "unknown"} for k in extra]})

    def _api_environment_get(self, inst, params):
        return self.scenario.environment

    def _api_environment_list(self, inst, params):
        return {"environments": [self.scenario.environment]}

    def _api_session_get(self, inst, params):
        sid = params.get("session")
        for s in self.scenario.sessions:
            if s["id"] == sid:
                return s
        raise RpcErr(NOT_FOUND, "session not found", {"what": "session"})

    def _api_session_list(self, inst, params):
        return {"sessions": self.scenario.sessions}

    def _phone(self, name, default):
        self.phone_log.append(name)
        return self.scenario.phone.get(name, default)

    def _api_phone_notify(self, inst, params):
        self._need(params, "title", str)
        self._need(params, "body", str)
        return {"id": self._phone("notify", "n-%d" % len(self.phone_log))}

    def _api_phone_readClipboard(self, inst, params):
        return {"text": self._phone("clipboard", "")}

    def _api_phone_writeClipboard(self, inst, params):
        self._need(params, "text", str)
        self.scenario.phone["clipboard"] = params["text"]
        return {}

    def _foreground(self):
        if not self.scenario.foreground:
            raise RpcErr(NOT_AVAILABLE, "app is not in the foreground", {"reason": "foreground"})

    def _api_phone_share(self, inst, params):
        self._foreground()
        self.phone_log.append("share")
        return {}

    def _api_phone_open(self, inst, params):
        uri = self._need(params, "uri", str)
        if not uri.startswith(("https://", "http://")):
            raise RpcErr(DENIED, "address not allowed", {"reason": "scheme"})
        self.phone_log.append("open")
        return {"opened": True}

    def _api_phone_pickFile(self, inst, params):
        self._foreground()
        return self._phone("pickFile", {"cancelled": True})

    def _api_phone_saveFile(self, inst, params):
        self._foreground()
        self._need(params, "path", str)
        self.phone_log.append("saveFile")
        return {"saved": True}

    def _api_phone_vibrate(self, inst, params):
        ms = params.get("ms")
        if not isinstance(ms, int) or isinstance(ms, bool) or not 1 <= ms <= 60000:
            raise RpcErr(INVALID_PARAMS, "ms out of range", {"problems": [{"path": "ms", "problem": "1-60000"}]})
        self.phone_log.append("vibrate")
        return {}

    def _api_secret_get(self, inst, params):
        name = self._need(params, "name", str)
        declared = (self.manifest.data.get("contributes") or {}).get("secrets", [])
        if not any((s.get("id") if isinstance(s, dict) else s) == name for s in declared):
            raise RpcErr(NOT_FOUND, "secret not declared", {"what": "secret"})
        if name not in self.scenario.secrets:
            raise RpcErr(NOT_FOUND, "secret not saved", {"what": "secret"})
        return {"value": self.scenario.secrets[name]}

    def _store(self, params):
        scope = params.get("scope", "plugin")
        if scope not in ("plugin", "environment"):
            raise RpcErr(INVALID_PARAMS, "bad scope", {"problems": [{"path": "scope", "problem": "plugin|environment"}]})
        return self.scenario.storage[scope]

    @staticmethod
    def _key(params):
        key = params.get("key")
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or set(key) - STORAGE_KEY_CHARS:
            raise RpcErr(INVALID_PARAMS, "bad key", {"problems": [{"path": "key", "problem": "1-128 of A-Za-z0-9._:-"}]})
        return key

    def _api_storage_get(self, inst, params):
        self._only(params, ("key", "scope"))
        store, key = self._store(params), self._key(params)
        return {"value": store[key], "exists": True} if key in store else {"value": None, "exists": False}

    def _api_storage_set(self, inst, params):
        self._only(params, ("key", "value", "scope"))
        store, key = self._store(params), self._key(params)
        if "value" not in params:
            raise RpcErr(INVALID_PARAMS, "value missing", {"problems": [{"path": "value", "problem": "required"}]})
        if len(compact(params["value"]).encode("utf-8")) > 64 * 1024:
            raise RpcErr(TOO_LARGE, "value over 64 KiB")
        total = sum(len(compact(v)) for k, v in store.items() if k != key) + len(compact(params["value"]))
        if total > 1 << 20:
            raise RpcErr(TOO_LARGE, "storage over 1 MiB")
        store[key] = params["value"]
        return {}

    def _api_storage_delete(self, inst, params):
        self._only(params, ("key", "scope"))
        return {"deleted": self._store(params).pop(self._key(params), None) is not None}

    def _api_storage_list(self, inst, params):
        self._only(params, ("prefix", "scope"))
        prefix = params.get("prefix", "")
        return {"keys": sorted(k for k in self._store(params) if k.startswith(prefix))}

    def _api_plugin_call(self, inst, params):
        plugin = self._need(params, "plugin", str)
        operation = self._need(params, "operation", str)
        deps = {d if isinstance(d, str) else d.get("id") for d in self.manifest.data.get("dependencies", [])}
        if plugin not in deps:
            raise RpcErr(DENIED, "dependency not declared", {"reason": "not-declared"})
        ops = self.scenario.plugins.get(plugin)
        if ops is None:
            raise RpcErr(NOT_FOUND, "plugin not found", {"what": "plugin"})
        if operation not in ops:
            raise RpcErr(DENIED, "operation not exported", {"reason": "not-exported"})
        answer = ops[operation]
        if "error" in answer:
            raise RpcErr(PLUGIN_FAILED, answer["error"])
        return {"result": answer.get("result")}

    def _api_event_subscribe(self, inst, params):
        events = self._need(params, "events", list)
        subscribed, refused = [], []
        for event in events:
            status = self._subscribe_one(inst, event)
            if status["status"] == "subscribed":
                subscribed.append(event)
            else:
                refused.append({"event": event, "reason": status["reason"]})
        return {"subscribed": subscribed, "refused": refused}

    def _subscribe_one(self, inst, event):
        cap = EVENT_CAPABILITY.get(event)
        if cap is None:
            return {"event": event, "status": "refused", "reason": "unknown-event"}
        if cap not in self.manifest.capabilities:
            return {"event": event, "status": "refused", "reason": "capability"}
        inst.subscriptions.add(event)
        return {"event": event, "status": "subscribed"}

    def _api_event_unsubscribe(self, inst, params):
        for event in self._need(params, "events", list):
            inst.subscriptions.discard(event)
        return {}

    def emit_event(self, event, data):
        """Delivers event/notify to a running program that subscribed (doc 4.3)."""
        inst = self.instance
        if inst and event in inst.subscriptions:
            inst.notify("event/notify", {"event": event, "data": data})

    def _api_region_register(self, inst, params):
        self._only(params, ("region", "behaviors", "sessions"))
        status = self._register(inst, params.get("region"), params.get("behaviors"), params.get("sessions"),
                                strict=True)
        return {"status": status["status"]}

    def _register(self, inst, region, behaviors, sessions, strict=False):
        item = self.manifest.intercept(region) if isinstance(region, str) else None
        if item is None:
            if strict:
                raise RpcErr(NOT_DECLARED, "region not declared", {"region": region})
            return {"region": region, "status": "refused", "reason": "not-declared"}
        if item.get("script"):
            if strict:
                raise RpcErr(NOT_DECLARED, "scripted regions cannot be registered", {"region": region})
            return {"region": region, "status": "refused", "reason": "not-declared"}
        if not isinstance(behaviors, list) or not behaviors:
            if strict:
                raise RpcErr(INVALID_PARAMS, "behaviors must not be empty")
            return {"region": region, "status": "refused", "reason": "no-behaviors"}
        beyond = [b for b in behaviors if b not in item["may"]]
        if beyond:
            if strict:
                raise RpcErr(NOT_DECLARED, "beyond declaration", {"region": region, "beyond": beyond})
            return {"region": region, "status": "refused", "reason": "beyond-declaration", "beyond": beyond}
        inst.registrations[region] = {"behaviors": list(behaviors), "sessions": sessions}
        status = "suspended" if region in self.suspended else "registered"
        return {"region": region, "status": status}

    def _api_region_unregister(self, inst, params):
        return {"removed": inst.registrations.pop(params.get("region"), None) is not None}

    def _api_surface_update(self, inst, params):
        self._only(params, ("region", "scope", "value"))
        region = params.get("region")
        item = self.manifest.intercept(region) if isinstance(region, str) else None
        spec = self.regions.get(region, {})
        if item is None or "modify-result" not in item["may"] or spec.get("category") != "surface":
            raise RpcErr(NOT_DECLARED, "surface region not declared", {"region": region})
        if region in self.suspended:
            raise RpcErr(SUSPENDED, "region suspended")
        value = params.get("value")
        if not isinstance(value, dict):
            raise RpcErr(INVALID_PARAMS, "value must be an object", {"problems": [{"path": "value", "problem": "object"}]})
        allowed = set(spec.get("appendonly", [])) | set(spec.get("modifiable", []))
        problems = [{"path": "value." + k, "problem": "unknown field"} for k in value if allowed and k not in allowed]
        if problems:
            raise RpcErr(INVALID_PARAMS, "invalid value", {"problems": problems})
        if len(compact(value).encode("utf-8")) > 64 * 1024:
            raise RpcErr(TOO_LARGE, "value over 64 KiB")
        for key, entry in value.items():
            if isinstance(entry, list) and len(entry) > 32:
                raise RpcErr(TOO_LARGE, "more than 32 items", {"path": "value." + key})
        slot = (region, json.dumps(params.get("scope"), sort_keys=True))
        if value:
            self.surfaces[slot] = value
        else:
            self.surfaces.pop(slot, None)
        return {}

    def _api_ui_update(self, inst, params):
        view = params.get("view")
        if view not in self.views:
            raise RpcErr(NOT_FOUND, "view not open", {"what": "view"})
        if "environment" in params and "modify-environment" not in self.manifest.capabilities:
            raise RpcErr(NOT_GRANTED, "capability not granted", {"capability": "modify-environment"})
        self.ui_updates.append(params)
        return {}

    def open_view(self, view):
        self.views.add(view)

    def _api_hook_next(self, inst, params):
        link = inst.invocations.get(params.get("invocation"))
        if link is None:
            raise RpcErr(INVALID_STATE, "no such invocation")
        return link.on_next(params)

    # ---- regions ------------------------------------------------------

    def suspend(self, region, reason="person"):
        self.suspended.add(region)
        if self.instance:
            self.instance.notify("region/suspended", {"region": region, "reason": "breaker" if reason == "breaker" else "person"})

    def resume(self, region):
        self.suspended.discard(region)
        if self.instance:
            self.instance.notify("region/resumed", {"region": region})

    def invoke_region(self, region, args, context=None, impl=None):
        """Runs one invocation of a blocking or notification region through this plugin.

        impl(args) is the app's own implementation (returns the result object, may
        raise RuntimeError for a host failure); the default returns {}. Returns
        {"status": ..., "result": ..., "args": args that reached impl, "trace": ...}.
        """
        spec = self.regions.get(region)
        if spec is None:
            raise RpcErr(INVALID_PARAMS, "unknown region %s" % region)
        context = context or {"origin": "person", "sessionId": None}
        run = _Invocation(self, region, spec, args, context, impl or (lambda a: {}))
        return run.execute()

    def notify_region(self, region, args, result, phase="after"):
        """Doc 5.6: region/notify to a program that registered observe for a notification region."""
        inst = self.instance
        if inst and region in inst.registrations:
            inst.notify("region/notify", {"invocation": "inv-" + uuid.uuid4().hex[:6], "region": region,
                                          "phase": phase, "args": args, "result": result})

    def feed_stream(self, region, session, data, seq=0):
        inst = self.instance
        if inst and region in inst.registrations:
            import base64
            inst.notify("stream/chunk", {"region": region, "session": session, "seq": seq,
                                         "bytes": base64.b64encode(data).decode("ascii")})


class _Link:
    """One schema 3 ring of a chain: a program registration or a scripted intercept."""

    def __init__(self, run, index, form, item):
        self.run, self.index, self.form, self.item = run, index, form, item
        self.called = False
        self.executed = False
        self.next_ms = 0.0
        self.next_active_since = None
        self.orig_args = None
        self.stored_result = None
        self.host_failure = None
        self.cancelled_inside = None
        self.next_invalid = None
        self.invocation = None
        self.reg = None

    def behaviors(self):
        if self.form == "program":  # a handler may re-register while it runs (doc 4.3)
            live = self.run.sim.instance.registrations.get(self.run.region)
            return live["behaviors"] if live else []
        return self.item["may"]

    def on_next(self, params):
        """hook/next from the plugin (doc 5.3)."""
        if self.called:
            raise RpcErr(INVALID_STATE, "hook/next called twice")
        self.called = True
        args = self.orig_args
        if "args" in params:
            problems = self.run.check_args(self, params["args"])
            if problems:
                # The ring fails and the host runs the rest itself with the original args.
                self.next_invalid = problems
                self.called = False
                raise RpcErr(INVALID_PARAMS, "invalid args", {"problems": problems})
            args = params["args"]
        started = time.monotonic()
        self.next_active_since = started
        try:
            result = self.run.run_from(self.index + 1, args)
        except ChainCancelled as cancelled:
            self.cancelled_inside = cancelled
            self.executed = True
            raise RpcErr(CHAIN_CANCELLED, "cancelled inside",
                         {"plugin": cancelled.plugin, "reason": cancelled.reason})
        except RuntimeError as failure:
            self.host_failure = str(failure)
            self.executed = True
            raise RpcErr(CHAIN_FAILED, "host failed", {"message": str(failure)})
        finally:
            self.next_ms += (time.monotonic() - started) * 1000
            self.next_active_since = None
        self.executed = True
        self.stored_result = result
        return {"result": result}


class _Invocation:
    def __init__(self, sim, region, spec, args, context, impl):
        self.sim, self.region, self.spec = sim, region, spec
        self.args, self.context, self.impl = args, context, impl
        self.id = "inv-" + uuid.uuid4().hex[:6]
        self.trace_links = []
        self.own_total_ms = 0.0
        self.reached_args = None
        self.started = time.monotonic()

    def execute(self):
        sim = self.sim
        self.links = self._links()
        status, result = {"status": "completed"}, None
        try:
            result = self.run_from(0, self.args)
        except ChainCancelled as cancelled:
            status = {"status": "cancelled", "by": cancelled.plugin, "reason": cancelled.reason}
        except RuntimeError as failure:
            status = {"status": "failed", "kind": str(failure)}
        trace = {"invocation": self.id, "region": self.region,
                 "environmentId": sim.scenario.environment["id"], "sessionId": self.context.get("sessionId"),
                 "origin": self.context.get("origin"), "startedAt": int(time.time() * 1000),
                 "durationMs": int((time.monotonic() - self.started) * 1000),
                 "links": self.trace_links, "final": status}
        sim.traces.append(trace)
        return {"status": status["status"], "result": result, "args": self.reached_args,
                "trace": trace, "final": status}

    def _links(self):
        sim, links = self.sim, []
        item = sim.manifest.intercept(self.region)
        if item is None:
            return links
        form = "script" if item.get("script") else "program"
        links.append(_Link(self, 0, form, item))
        return links

    def check_args(self, link, new):
        spec, problems = self.spec, []
        if "modify-args" not in link.behaviors() or "modify-args" not in spec.get("offers", []):
            return [{"path": "args", "problem": "modify-args not registered"}]
        if not isinstance(new, dict):
            return [{"path": "args", "problem": "must be an object"}]
        orig = link.orig_args or {}
        for f in spec.get("readonly", []):
            if new.get(f) != orig.get(f):
                problems.append({"path": "args." + f, "problem": "read-only"})
        for f in spec.get("appendonly", []):
            before, after = orig.get(f), new.get(f)
            if isinstance(before, list) and not (isinstance(after, list) and after[:len(before)] == before):
                problems.append({"path": "args." + f, "problem": "append-only"})
        for f in new:
            if orig and f not in orig:
                problems.append({"path": "args." + f, "problem": "unknown field"})
        return problems

    def run_from(self, index, args):
        if index >= len(self.links):
            self.reached_args = args
            return self.impl(args)
        link = self.links[index]
        link.orig_args = args
        entry = {"plugin": self.sim.manifest.id, "source": "schema3", "form": link.form,
                 "order": link.item.get("order", "normal")}
        self.trace_links.append(entry)
        skip = self._skip_reason(link)
        if skip:
            entry.update(outcome="skipped", skipReason=skip)
            return self.run_from(index + 1, args)
        if self.spec["category"] == "notification":
            return self._notification(link, entry, args)
        if link.form == "program":
            return self._program_link(link, entry, args)
        return self._script_link(link, entry, args)

    def _skip_reason(self, link):
        sim, limits = self.sim, self.sim.limits
        if self.region in sim.suspended:
            return "suspended"
        if self.own_total_ms >= limits["chainBudgetMs"]:
            return "chain-budget"
        if link.form == "program":
            inst = sim.instance
            if inst is None or inst.state != "running":
                if "region:" + self.region in sim.manifest.activation:
                    try:
                        inst = sim.start_program({"kind": "region", "region": self.region})
                    except RpcErr:
                        return "not-ready"
                else:
                    return "not-ready"
            if inst.state == "crashed" or inst.proc.poll() is not None:
                return "unavailable"
            link.reg = inst.registrations.get(self.region)
            if link.reg is None:
                return "not-ready"
        return None

    # ---- how each form runs ---------------------------------------------

    def _wait_own(self, link, inst, rid, slot):
        """Waits for the hook/invoke answer, charging only the ring's own time (doc 5.7)."""
        budget = self.sim.limits["programLinkBudgetMs"]
        started = time.monotonic()
        while True:
            if slot["event"].wait(0.01):
                resp = slot["response"]
                if "error" in resp:
                    err = resp["error"]
                    raise RpcErr(err.get("code", INTERNAL_ERROR), err.get("message", ""), err.get("data"))
                return resp.get("result"), self._own(link, started)
            if self._own(link, started) > budget:
                inst.notify("$/cancel", {"id": rid})
                with inst.pending_lock:
                    inst.pending.pop(rid, None)
                raise HostTimeout()
            if inst.proc.poll() is not None and not slot["event"].is_set():
                slot["event"].wait(0.05)

    def _own(self, link, started):
        now = time.monotonic()
        total = (now - started) * 1000
        inside = link.next_ms + ((now - link.next_active_since) * 1000 if link.next_active_since else 0)
        return total - inside

    def _program_link(self, link, entry, args):
        inst = self.sim.instance
        link.invocation = "%s-%d" % (self.id, link.index)
        inst.invocations[link.invocation] = link
        params = {"invocation": link.invocation, "region": self.region, "args": args,
                  "context": self.context, "deadlineMs": self.sim.limits["programLinkBudgetMs"]}
        rid, slot = inst.request_async("hook/invoke", params)
        outcome, failure = None, None
        try:
            outcome, own = self._wait_own(link, inst, rid, slot)
            entry["ownMs"] = int(own)
            self.own_total_ms += own
        except HostTimeout:
            failure = ("timeout", None)
            entry["ownMs"] = self.sim.limits["programLinkBudgetMs"]
            self.own_total_ms += entry["ownMs"]
        except RpcErr as err:
            failure = ("failed", ("error", "%s %s" % (err.code, err.message)))
        finally:
            inst.invocations.pop(link.invocation, None)
        if link.cancelled_inside is not None:  # the cancel belongs to the inner ring (doc 5.3)
            entry["outcome"] = "observe"
            raise link.cancelled_inside
        if link.next_invalid is not None:
            failure = ("failed", ("invalid-output", compact(link.next_invalid)))
        kind, payload = self._judge(link, entry, outcome, failure)
        if kind == "cancel":
            raise ChainCancelled(self.sim.manifest.id, sanitize_reason(payload))
        if kind == "replace":
            entry["changes"] = [{"in": "result", "after": payload}]
            return payload
        if kind == "modify-result":
            entry["changes"] = [{"in": "result", "before": link.stored_result, "after": payload}]
            return payload
        if kind == "modify-args":
            entry["changes"] = [{"in": "args", "before": args, "after": payload}]
            return self.run_from(link.index + 1, payload)
        return self._fallback(link, args)

    def _judge(self, link, entry, outcome, failure):
        """Doc 5.4: the decision of a ring as (behavior, value), or ("timeout"|"failed", detail)."""
        if failure is None:
            failure = self._validate_outcome(link, outcome)
        kind, payload = failure
        if kind in ("timeout", "failed"):
            entry["outcome"] = kind
            if payload:
                entry["failure"] = {"kind": payload[0], "detail": payload[1]}
        else:
            entry["outcome"] = kind
        return kind, payload

    def _fallback(self, link, args):
        """The ring lets the call through unchanged (doc 5.4: failed rings are skipped over)."""
        if link.executed:
            if link.host_failure is not None:
                raise RuntimeError(link.host_failure)
            return link.stored_result
        return self.run_from(link.index + 1, args)

    def _validate_outcome(self, link, outcome):
        def bad(kind, detail):
            return ("failed", (kind, detail))
        if not isinstance(outcome, dict):
            return bad("invalid-output", "result is not an object")
        kind = outcome.get("outcome")
        offers = self.spec.get("offers", [])

        def allowed(behavior):
            return behavior in link.behaviors() and behavior in offers
        if kind == "proceed":
            if "args" in outcome:
                if link.called:
                    return bad("invalid-output", "args after hook/next")
                problems = self.check_args(link, outcome["args"])
                if problems:
                    beyond = "not registered" in problems[0]["problem"]
                    return bad("beyond-registration" if beyond else "invalid-output", compact(problems))
                return ("modify-args", outcome["args"])
            return ("observe", None)
        if kind == "return":
            behavior = "modify-result" if link.called else "replace"
            if not allowed(behavior):
                return bad("beyond-registration", behavior)
            if not isinstance(outcome.get("value"), dict):
                return bad("invalid-output", "value must be an object")
            return (behavior, outcome["value"])
        if kind == "cancel":
            if link.called:
                return bad("invalid-output", "cancel after hook/next")
            if not allowed("cancel"):
                return bad("beyond-registration", "cancel")
            return ("cancel", outcome.get("reason"))
        return bad("invalid-output", "unknown outcome %r" % (kind,))

    def _script_link(self, link, entry, args):
        """Doc 5.5: one process per stage; own time is the sum of both (cold start included)."""
        sim = self.sim
        phases = link.item.get("phases", [])
        script, own_ms = link.item["script"], 0.0
        base = {"invocation": self.id, "region": self.region, "context": self.context}
        budget_s = sim.limits["scriptLinkBudgetMs"] / 1000

        def stage(method, params):
            nonlocal own_ms
            started = time.monotonic()
            try:
                return sim.once_call(script, method, params, budget_s), None
            except HostTimeout:
                return None, ("timeout", None)
            except RpcErr as err:
                return None, ("failed", ("error", "%s %s" % (err.code, err.message)))
            finally:
                own_ms += (time.monotonic() - started) * 1000

        def close():
            entry["ownMs"] = int(own_ms)
            self.own_total_ms += own_ms

        use_args = args
        if "before" in phases:
            outcome, failure = stage("intercept/before", dict(
                base, args=args, deadlineMs=sim.limits["scriptLinkBudgetMs"]))
            kind, payload = self._judge(link, entry, outcome, failure)
            if kind == "cancel":
                close()
                raise ChainCancelled(sim.manifest.id, sanitize_reason(payload))
            if kind == "replace":
                close()
                entry["changes"] = [{"in": "result", "after": payload}]
                return payload
            if kind == "modify-args":
                entry["changes"] = [{"in": "args", "before": args, "after": payload}]
                use_args = payload
        try:
            result, host_error = self.run_from(link.index + 1, use_args), None
        except RuntimeError as failure_inside:
            result, host_error = None, str(failure_inside)
        except ChainCancelled:
            close()
            raise
        if "after" in phases:
            params = dict(base, phase="after", args=use_args, deadlineMs=sim.limits["scriptLinkBudgetMs"])
            if host_error is None:
                params["result"] = result
            else:
                params["error"] = {"message": host_error}
            after, failure = stage("intercept/after", params)
            if failure is not None:
                entry["outcome"] = failure[0]
                if failure[1]:
                    entry["failure"] = {"kind": failure[1][0], "detail": failure[1][1]}
            elif isinstance(after, dict) and after.get("outcome") == "proceed" and "args" not in after:
                entry.setdefault("outcome", "observe")
            elif (isinstance(after, dict) and after.get("outcome") == "return" and host_error is None
                  and "modify-result" in link.behaviors() and "modify-result" in self.spec.get("offers", [])
                  and isinstance(after.get("value"), dict)):
                entry["changes"] = [{"in": "result", "before": result, "after": after["value"]}]
                entry["outcome"] = "modify-result"
                result = after["value"]
            else:
                entry["outcome"] = "failed"
                entry["failure"] = {"kind": "invalid-output", "detail": compact(after)[:200]}
        entry.setdefault("outcome", "observe")
        close()
        if host_error is not None:
            raise RuntimeError(host_error)
        return result

    def _notification(self, link, entry, args):
        """Doc 5.6: notification regions run after the host did the work and cannot change it."""
        result = self.run_from(link.index + 1, args)
        sim = self.sim
        if link.form == "program":
            sim.notify_region(self.region, args, result)
        else:
            try:
                sim.once_call(link.item["script"], "intercept/after",
                              {"invocation": self.id, "region": self.region, "context": self.context,
                               "phase": "after", "args": args, "result": result,
                               "deadlineMs": sim.limits["scriptLinkBudgetMs"]},
                              sim.limits["scriptLinkBudgetMs"] / 1000)
            except (HostTimeout, RpcErr) as exc:
                entry["outcome"] = "failed" if isinstance(exc, RpcErr) else "timeout"
                return result
        entry["outcome"] = "observe"
        return result


# ---- command line -------------------------------------------------------

def run_steps(sim, steps):
    out = []
    for step in steps:
        entry = {"step": step}
        try:
            if "call" in step:
                entry["result"] = sim.call(step["call"], step.get("params"), mode=step.get("mode"))
            elif "region" in step:
                entry["result"] = sim.invoke_region(step["region"], step.get("args", {}), step.get("context"))
            elif "event" in step:
                sim.emit_event(step["event"], step.get("data"))
            elif "sleep" in step:
                time.sleep(step["sleep"])
        except RpcErr as err:
            entry["error"] = err.as_error()
        except HostTimeout:
            entry["error"] = {"code": TIMEOUT, "message": "no answer before the deadline"}
        out.append(entry)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("plugin", help="plugin directory with a schema 3 plugin.json")
    ap.add_argument("--steps", required=True, help="JSON file with the steps to replay")
    ap.add_argument("--scenario", help="JSON file describing the simulated environment")
    ap.add_argument("--regions", help="JSON file replacing the region table")
    ap.add_argument("--zt-sh", help="path of zt.sh for ZT_PLUGIN_LIB")
    ap.add_argument("--command", nargs="+", help="launch command prefix instead of /bin/sh, e.g. python3")
    ap.add_argument("--inject", help="fault injection: garbage=N, hang=1 or crash_after=N, comma separated")
    ap.add_argument("--debug", action="store_true")
    opts = ap.parse_args(argv)
    load = lambda p: json.load(open(p, encoding="utf-8")) if p else None  # noqa: E731
    inject = {}
    for part in filter(None, (opts.inject or "").split(",")):
        key, _, value = part.partition("=")
        inject[key] = int(value or 1)
    launcher = (lambda script: opts.command + [script]) if opts.command else None
    with HostSim(opts.plugin, load(opts.scenario), launcher, load(opts.regions), zt_sh=opts.zt_sh,
                 inject=inject, debug=opts.debug) as sim:
        results = run_steps(sim, load(opts.steps))
        report = {"steps": results, "storage": sim.scenario.storage, "surfaces": [
            {"region": r, "scope": s, "value": v} for (r, s), v in sim.surfaces.items()],
            "logs": sim.logs, "traces": sim.traces,
            "calls": [{"method": m, "params": p} for m, p in sim.calls],
            "instance": None if not sim.instance else {
                "state": sim.instance.state, "exit": sim.instance.exit_reason,
                "handshakeMs": sim.instance.handshake_ms, "stderr": list(sim.instance.stderr)[-20:]}}
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2, default=str)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
