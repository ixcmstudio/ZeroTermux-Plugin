"""ZeroTermux protocol 3 SDK for Python (standard library only).

One file on purpose: copy it into a plugin package, or put it on PYTHONPATH.
It speaks JSON-RPC 2.0 over stdin/stdout, one message per line, and covers the
handshake, requests and notifications in both directions, cancellation, the
host API with capability pre-checks, and region interception in both process
forms: a resident program (hook/invoke) and a one-shot script
(intercept/before and intercept/after). Never print to stdout yourself, it is
the protocol channel. Log through ``zt.host.log`` or write to stderr.

    from zerotermux import Plugin

    zt = Plugin()

    @zt.method("action/run")
    def run(params, ctx):
        ctx.status("Working")
        return {"message": "Done"}

    zt.run()
"""

import base64
import copy
import inspect
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

__all__ = [
    "Plugin", "Context", "PluginFailed", "RpcError", "Cancelled", "CapabilityError",
    "proceed", "return_value", "cancel",
]

PROTOCOL = 3
SDK_NAME = "zt-python"
SDK_VERSION = "0.1.0"
MAX_LINE_BYTES = 1 << 20
MAX_IN_FLIGHT = 16

# Error codes of doc 2.7.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
REQUEST_CANCELLED = -32800
CAPABILITY_NOT_GRANTED = -32001
NOT_DECLARED = -32002
NOT_AVAILABLE = -32003
NOT_FOUND = -32004
DENIED = -32005
BUSY = -32006
TOO_LARGE = -32007
INVALID_STATE = -32008
TIMEOUT = -32009
SUSPENDED = -32010
CHAIN_CANCELLED = -32011
CHAIN_FAILED = -32012
PLUGIN_FAILED = -32050

# Host API method -> guarding capability (doc 4.2). Protocol methods have none.
CAPABILITY_FOR = {
    "environment/get": "read-environments",
    "environment/list": "read-environments",
    "session/get": "read-sessions",
    "session/list": "read-sessions",
    "phone/notify": "notify",
    "phone/readClipboard": "clipboard",
    "phone/writeClipboard": "clipboard",
    "phone/share": "share",
    "phone/open": "open",
    "phone/pickFile": "pick-file",
    "phone/saveFile": "save-file",
    "phone/vibrate": "vibrate",
    "secret/get": "secrets",
    "storage/get": "storage",
    "storage/set": "storage",
    "storage/delete": "storage",
    "storage/list": "storage",
    "plugin/call": "plugin-calls",
}
EVENT_CAPABILITY = {"environment.state": "read-environments", "session.list": "read-sessions"}
# Calls whose process keeps running after the answer in once mode (doc 3.8).
_RESIDENT_METHODS = ("runtime/start", "service/start", "status/start", "ui/load")


class RpcError(Exception):
    """An error response received from the host, or one to send."""

    def __init__(self, code, message, data=None):
        super().__init__("%s (%s)" % (message, code))
        self.code = code
        self.message = message
        self.data = data


class PluginFailed(Exception):
    """Fail the call with one sentence for the user (error -32050).

    The text is shown in the app as is: write it in ``zt.locale``.
    """

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class Cancelled(Exception):
    """The host cancelled the call; the SDK answers -32800."""


class CapabilityError(Exception):
    """A host API method was used without its capability in the manifest."""


def proceed(args=None):
    """Let the rest of the chain run; ``args`` (a full object) replaces its input.

    ``args`` is only valid before ``next`` has been called.
    """
    out = {"outcome": "proceed"}
    if args is not None:
        out["args"] = args
    return out


def return_value(value):
    """Give the result: modifies it after ``next``, replaces the call without it."""
    return {"outcome": "return", "value": value}


def cancel(reason=None):
    """Cancel the call. ``reason`` is one sentence for the user, 1-200 characters."""
    out = {"outcome": "cancel"}
    if reason is not None:
        out["reason"] = reason
    return out


class _Suspend(BaseException):
    """Raised from ``next`` in the before stage of a one-shot script."""

    def __init__(self, args):
        super().__init__()
        self.args_given = args


def _positional_count(fn):
    count = 0
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            count += 1
        elif p.kind == p.VAR_POSITIONAL:
            return 99
    return count


def _with_scope(params, scope):
    if scope is not None:
        params["scope"] = scope
    return params


class HostApi:
    """Host API methods of doc 4.3, each checked against the capabilities first."""

    def __init__(self, plugin, ctx=None):
        self._plugin = plugin
        self._ctx = ctx

    def call(self, method, params=None):
        """Sends any request to the host and returns its result."""
        return self._plugin._request(method, params or {}, self._ctx)

    def environment_get(self):
        return self.call("environment/get")

    def environment_list(self):
        return self.call("environment/list")["environments"]

    def session_get(self, session):
        return self.call("session/get", {"session": session})

    def session_list(self):
        return self.call("session/list")["sessions"]

    def notify(self, title, body, id=None):
        params = {"title": title, "body": body}
        if id is not None:
            params["id"] = id
        return self.call("phone/notify", params)

    def read_clipboard(self):
        return self.call("phone/readClipboard")["text"]

    def write_clipboard(self, text):
        self.call("phone/writeClipboard", {"text": text})

    def share(self, text=None, path=None, title=None):
        params = {"text": text} if text is not None else {"path": path}
        if title is not None and text is None:
            params["title"] = title
        self.call("phone/share", params)

    def open(self, uri):
        return self.call("phone/open", {"uri": uri})["opened"]

    def pick_file(self):
        """Returns {path, name}, or None when the user cancelled."""
        res = self.call("phone/pickFile")
        return None if res.get("cancelled") else res

    def save_file(self, path, name=None, mime_type=None):
        params = {"path": path}
        if name is not None:
            params["name"] = name
        if mime_type is not None:
            params["mimeType"] = mime_type
        return self.call("phone/saveFile", params)

    def vibrate(self, ms):
        self.call("phone/vibrate", {"ms": ms})

    def secret(self, name):
        return self.call("secret/get", {"name": name})["value"]

    def storage_get(self, key, default=None, scope=None):
        res = self.call("storage/get", _with_scope({"key": key}, scope))
        return res.get("value") if res.get("exists", True) else default

    def storage_set(self, key, value, scope=None):
        self.call("storage/set", _with_scope({"key": key, "value": value}, scope))

    def storage_delete(self, key, scope=None):
        return self.call("storage/delete", _with_scope({"key": key}, scope))["deleted"]

    def storage_list(self, prefix=None, scope=None):
        params = {} if prefix is None else {"prefix": prefix}
        return self.call("storage/list", _with_scope(params, scope))["keys"]

    def plugin_call(self, plugin, operation, args=None):
        params = {"plugin": plugin, "operation": operation}
        if args is not None:
            params["args"] = args
        return self.call("plugin/call", params)["result"]

    def ui_update(self, view, **fields):
        return self.call("ui/update", dict(fields, view=view))

    def surface_update(self, region, value, scope=None):
        params = {"region": region, "value": value}
        if scope is not None:
            params["scope"] = scope
        return self.call("surface/update", params)

    def region_register(self, region, behaviors, sessions=None):
        params = {"region": region, "behaviors": list(behaviors)}
        if sessions is not None:
            params["sessions"] = list(sessions)
        return self.call("region/register", params)["status"]

    def region_unregister(self, region):
        return self.call("region/unregister", {"region": region})["removed"]

    def subscribe(self, *events):
        return self.call("event/subscribe", {"events": list(events)})

    def unsubscribe(self, *events):
        self.call("event/unsubscribe", {"events": list(events)})

    def log(self, level, message, data=None):
        params = {"level": level, "message": message}
        if data is not None:
            params["data"] = data
        self._plugin._notify("log/write", params)


class Context:
    """What a handler knows about the call it serves."""

    def __init__(self, plugin, request_id, method, params):
        self.plugin = plugin
        self.id = request_id
        self.method = method
        self.params = params
        self.deadline_ms = params.get("deadlineMs")
        self.phase = params.get("phase")
        self.cancelled = threading.Event()
        self.host = HostApi(plugin, self)

    @property
    def initialize(self):
        """The ``initialize`` params: host, plugin, environment, capabilities, limits."""
        return self.plugin.init

    def check_cancelled(self):
        """Raises Cancelled when the host has cancelled this call."""
        if self.cancelled.is_set():
            raise Cancelled()

    def progress(self, value):
        """Reports progress from 0 to 1, or None for indeterminate."""
        self.plugin._notify("run/progress", {"for": self.id, "value": value})

    def status(self, text):
        self.plugin._notify("run/status", {"for": self.id, "text": text})

    def open(self, uri):
        """Asks the app to open an address once the user confirms."""
        self.plugin._notify("run/open", {"for": self.id, "uri": uri})


class Plugin:
    """A protocol 3 plugin process. Register handlers, then call :meth:`run`."""

    def __init__(self, stdin=None, stdout=None, env=None):
        self._stdin = stdin if stdin is not None else sys.stdin.buffer
        self._stdout = stdout if stdout is not None else sys.stdout.buffer
        self.env = dict(os.environ if env is None else env)
        self.mode = self.env.get("ZT_MODE", "program")
        self.init = {}
        self.host = HostApi(self)
        self.suspended = set()
        self._methods = {}
        self._resident = set(_RESIDENT_METHODS)
        self._intercepts = {}
        self._notification_regions = {}
        self._notifications = {}
        self._events = []
        self._shutdown_hooks = []
        self._write_lock = threading.Lock()
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._next_id = 0
        self._inflight = {}
        self._pool = ThreadPoolExecutor(max_workers=MAX_IN_FLIGHT)
        self._ordered = ThreadPoolExecutor(max_workers=1)
        self._done = threading.Event()

    # ---- registration -------------------------------------------------

    @property
    def capabilities(self):
        return list(self.init.get("capabilities", []))

    @property
    def locale(self):
        return self.init.get("host", {}).get("locale", self.env.get("ZT_LOCALE", "en"))

    def method(self, name, resident=False):
        """Decorator for a contribution call such as ``action/run``.

        The handler is ``fn(params, ctx)`` and returns the result object (None
        means ``{}``). Raise :class:`PluginFailed` to fail with a message for the
        user. ``resident=True`` keeps a one-shot process running after the answer.
        """
        def register(fn):
            self._methods[name] = fn
            if resident:
                self._resident.add(name)
            return fn
        return register

    def intercept(self, region, behaviors=None, sessions=None, before=None, after=None):
        """Decorator that wraps a region, the same way in both process forms.

        ``@zt.intercept("session.open@1")`` decorates ``fn(args, next[, ctx])``.
        Call ``next()`` or ``next(new_args)`` to run the rest of the chain and get
        its result; return None, :func:`proceed`, :func:`return_value` or
        :func:`cancel`. A resident program runs it on ``hook/invoke``. A one-shot
        script runs it once per stage: before ``next`` the stage ends and the rest
        of the chain runs; in the after stage the function runs again from the top
        with ``next`` returning the real result, so code before ``next`` must be
        safe to repeat. To split it yourself pass ``before=`` and ``after=``
        functions (``before(args, ctx)``, ``after(args, result, ctx)``) and use
        the call form instead of the decorator.

        ``behaviors`` limits what a resident program registers (default: all the
        manifest allows); ``sessions`` limits it to those session ids.
        """
        if before is not None or after is not None:
            self._intercepts[region] = (None, behaviors, sessions, before, after)
            return None

        def register(fn):
            self._intercepts[region] = (fn, behaviors, sessions, None, None)
            return fn
        return register

    def notification(self, region):
        """Decorator for a notification region: ``fn(args, result[, ctx])``.

        Resident programs get ``region/notify``, one-shot scripts
        ``intercept/after``. Nothing it does can change the outcome.
        """
        def register(fn):
            self._notification_regions[region] = fn
            return fn
        return register

    def on_notification(self, method):
        """Decorator for a host notification, e.g. ``ui/closed``: ``fn(params)``, called in order."""
        def register(fn):
            self._notifications.setdefault(method, []).append(fn)
            return fn
        return register

    def on_event(self, event):
        """Decorator for one event of ``event/notify``: ``fn(data)``. Subscribed at the handshake."""
        def register(fn):
            def deliver(p, fn=fn):
                if p.get("event") == event:
                    fn(p.get("data"))
            self._notifications.setdefault("event/notify", []).append(deliver)
            self._events.append(event)
            return fn
        return register

    def on_stream(self, region):
        """Decorator for ``stream/chunk`` of a region: ``fn(session, seq, data)`` with bytes."""
        def register(fn):
            def chunk(p, fn=fn):
                if p.get("region") == region:
                    fn(p.get("session"), p.get("seq"), base64.b64decode(p.get("bytes", "")))
            self._notifications.setdefault("stream/chunk", []).append(chunk)
            return fn
        return register

    def on_shutdown(self, fn):
        """Decorator for a cleanup function run when the host sends ``shutdown``."""
        self._shutdown_hooks.append(fn)
        return fn

    # ---- transport ----------------------------------------------------

    def _send(self, message):
        out = {"jsonrpc": "2.0"}
        out.update(message)
        data = json.dumps(out, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(data) > MAX_LINE_BYTES:
            raise RpcError(TOO_LARGE, "message exceeds the 1 MiB line limit")
        with self._write_lock:
            self._stdout.write(data + b"\n")
            self._stdout.flush()

    def _notify(self, method, params=None):
        msg = {"method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def _request(self, method, params, ctx=None):
        self._check_capability(method, params)
        with self._pending_lock:
            self._next_id += 1
            rid = self._next_id
            slot = {"event": threading.Event(), "response": None}
            self._pending[rid] = slot
        self._send({"id": rid, "method": method, "params": params})
        while not slot["event"].wait(0.05):
            if self._done.is_set():
                raise RpcError(INTERNAL_ERROR, "host closed the channel")
            # The host ignores a cancel of hook/next (doc 2.5): keep waiting there.
            if ctx is not None and ctx.cancelled.is_set() and method != "hook/next":
                self._notify("$/cancel", {"id": rid})
                with self._pending_lock:
                    self._pending.pop(rid, None)
                raise Cancelled()
        resp = slot["response"]
        if "error" in resp:
            err = resp["error"]
            raise RpcError(err.get("code", INTERNAL_ERROR), err.get("message", ""), err.get("data"))
        return resp.get("result")

    def _check_capability(self, method, params):
        if not self.init:
            return
        if method == "event/subscribe":
            for event in params.get("events", []):
                cap = EVENT_CAPABILITY.get(event)
                if cap and cap not in self.capabilities:
                    raise CapabilityError("event %s needs capability %s in plugin.json" % (event, cap))
        needed = CAPABILITY_FOR.get(method)
        if needed and needed not in self.capabilities:
            raise CapabilityError("%s needs capability %s in plugin.json" % (method, needed))

    # ---- main loop ----------------------------------------------------

    def run(self):
        """Serves the host until it sends ``exit`` or closes stdin. Returns the exit code."""
        closed_by_host = False
        try:
            while not self._done.is_set():
                raw = self._read_line()
                if raw is None:
                    closed_by_host = True
                    break
                if raw:
                    self._dispatch_line(raw)
        finally:
            # A closed stdin is a polite exit (doc 2.9): let answers already under way finish.
            # An explicit exit notification does not wait: the host kills the tree soon after.
            self._pool.shutdown(wait=closed_by_host, cancel_futures=not closed_by_host)
            self._done.set()
            self._ordered.shutdown(wait=True)
        return 0

    def _read_line(self):
        raw = self._stdin.readline(MAX_LINE_BYTES + 2)
        if not raw:
            return None
        if not raw.endswith(b"\n") and len(raw) > MAX_LINE_BYTES:
            while True:  # drop the rest of an over-long line
                rest = self._stdin.readline(MAX_LINE_BYTES)
                if not rest or rest.endswith(b"\n"):
                    break
            self._send({"id": None, "error": {"code": INVALID_REQUEST, "message": "line too long"}})
            return ""
        try:
            return raw.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            self._send({"id": None, "error": {"code": PARSE_ERROR, "message": "invalid UTF-8"}})
            return ""

    def _dispatch_line(self, raw):
        try:
            msg = json.loads(raw)
        except ValueError:
            self._send({"id": None, "error": {"code": PARSE_ERROR, "message": "not JSON"}})
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            self._send({"id": None, "error": {"code": INVALID_REQUEST, "message": "not JSON-RPC 2.0"}})
            return
        if "method" not in msg:
            with self._pending_lock:
                slot = self._pending.pop(msg.get("id"), None)
            if slot is not None:
                slot["response"] = msg
                slot["event"].set()
        elif "id" in msg:
            self._on_request(msg)
        else:
            self._on_notification(msg["method"], msg.get("params") or {})

    def _respond(self, rid, result=None, error=None):
        if error is not None:
            self._send({"id": rid, "error": error})
        else:
            self._send({"id": rid, "result": result})

    def _on_notification(self, method, params):
        if method == "$/cancel":
            ctx = self._inflight.get(params.get("id"))
            if ctx is not None:
                ctx.cancelled.set()
            return
        if method == "exit":
            self._done.set()
            return
        if method == "host/changed":
            self.init.setdefault("host", {}).update(params)
        elif method == "region/suspended":
            self.suspended.add(params.get("region"))
        elif method == "region/resumed":
            self.suspended.discard(params.get("region"))
        elif method == "region/notify":
            fn = self._notification_regions.get(params.get("region"))
            if fn is not None:
                self._ordered.submit(self._guard, fn, params.get("args"), params.get("result"))
        for fn in self._notifications.get(method, []):
            self._ordered.submit(self._guard, fn, params)

    @staticmethod
    def _guard(fn, *args):
        try:
            fn(*args)
        except Exception as exc:  # a notification has no answer; keep the process alive
            print("zerotermux: notification handler failed: %r" % (exc,), file=sys.stderr)

    def _on_request(self, msg):
        rid, method, params = msg["id"], msg["method"], msg.get("params") or {}
        if not isinstance(params, dict):
            self._respond(rid, error={"code": INVALID_PARAMS, "message": "params must be an object"})
        elif method == "initialize":
            self._handle_initialize(rid, params)
        elif method == "shutdown":
            for hook in self._shutdown_hooks:
                hook()
            self._respond(rid, None)
        else:
            ctx = Context(self, rid, method, params)
            self._inflight[rid] = ctx
            self._pool.submit(self._serve, ctx)

    def _handle_initialize(self, rid, params):
        if params.get("protocol") != PROTOCOL:
            self._respond(rid, error={"code": INVALID_PARAMS, "message": "protocol 3 required"})
            return
        self.init = params
        self.mode = params.get("mode", self.mode)
        result = {"protocol": PROTOCOL, "client": {"name": SDK_NAME, "version": SDK_VERSION}}
        if self.mode == "program":
            regs = self._registrations(params)
            if regs:
                result["registrations"] = regs
            if self._events:
                result["subscriptions"] = sorted(set(self._events))
        self._respond(rid, result)

    def _registrations(self, params):
        may = {d["region"]: d.get("may", []) for d in params.get("declarations", [])}
        regs = []
        for region, (_, behaviors, sessions, _, _) in self._intercepts.items():
            reg = {"region": region, "behaviors": list(behaviors or may.get(region, []))}
            if sessions is not None:
                reg["sessions"] = list(sessions)
            regs.append(reg)
        for region in self._notification_regions:
            regs.append({"region": region, "behaviors": ["observe"]})
        return regs

    def _serve(self, ctx):
        try:
            result = self._invoke(ctx)
            ctx.check_cancelled()
            self._respond(ctx.id, result)
        except Cancelled:
            self._respond(ctx.id, error={"code": REQUEST_CANCELLED, "message": "cancelled"})
        except PluginFailed as exc:
            self._respond(ctx.id, error={"code": PLUGIN_FAILED, "message": exc.message})
        except RpcError as exc:
            err = {"code": exc.code, "message": exc.message}
            if exc.data is not None:
                err["data"] = exc.data
            self._respond(ctx.id, error=err)
        except Exception as exc:  # report to the host instead of dying silently
            import traceback
            traceback.print_exc(file=sys.stderr)
            self._respond(ctx.id, error={"code": INTERNAL_ERROR,
                                         "message": "%s: %s" % (type(exc).__name__, exc)})
        finally:
            self._inflight.pop(ctx.id, None)
            if self.mode == "once" and ctx.method not in self._resident:
                self._done.set()

    def _invoke(self, ctx):
        method = ctx.method
        if method == "hook/invoke":
            return self._hook_invoke(ctx)
        if method in ("intercept/before", "intercept/after"):
            return self._stage(ctx, method.split("/")[1])
        fn = self._methods.get(method)
        if fn is None:
            raise RpcError(METHOD_NOT_FOUND, "method not found: %s" % method)
        out = fn(ctx.params, ctx) if _positional_count(fn) >= 2 else fn(ctx.params)
        return {} if out is None else out

    # ---- interception -------------------------------------------------

    @staticmethod
    def _call_handler(fn, args, nxt, ctx):
        return fn(args, nxt, ctx) if _positional_count(fn) >= 3 else fn(args, nxt)

    @staticmethod
    def _outcome(out, called):
        if out is None:
            return {"outcome": "proceed"}
        if isinstance(out, dict) and "outcome" in out:
            if called and out["outcome"] == "proceed" and "args" in out:
                raise RuntimeError("proceed(args) after next(): arguments only change before the chain runs")
            return dict(out)
        raise TypeError("an intercept handler returns None, proceed(), return_value() or cancel()")

    def _hook_invoke(self, ctx):
        p = ctx.params
        entry = self._intercepts.get(p.get("region"))
        if entry is None or entry[0] is None:
            raise RpcError(METHOD_NOT_FOUND, "no handler for %s" % p.get("region"))
        state = {"called": False}

        def nxt(args=None):
            body = {"invocation": p.get("invocation")}
            if args is not None:
                body["args"] = args
            state["called"] = True
            return ctx.host.call("hook/next", body)["result"]

        out = self._call_handler(entry[0], p.get("args"), nxt, ctx)
        return self._outcome(out, state["called"])

    def _stage(self, ctx, stage):
        p = ctx.params
        region = p.get("region")
        if stage == "after" and region in self._notification_regions:
            fn = self._notification_regions[region]
            fn(p.get("args"), p.get("result"), ctx) if _positional_count(fn) >= 3 \
                else fn(p.get("args"), p.get("result"))
            return {"outcome": "proceed"}
        entry = self._intercepts.get(region)
        if entry is None:
            raise RpcError(METHOD_NOT_FOUND, "no handler for %s" % region)
        fn, _, _, before, after = entry
        original = copy.deepcopy(p.get("args"))  # the handler may edit its copy in place
        if fn is None:  # explicit before/after functions
            split = before if stage == "before" else after
            if split is None:
                return {"outcome": "proceed"}
            if stage == "before":
                out = split(original, ctx) if _positional_count(split) >= 2 else split(original)
            else:
                out = split(original, p.get("result"), ctx) if _positional_count(split) >= 3 \
                    else split(original, p.get("result"))
            return self._stage_outcome(out, stage, stage == "after")
        if stage == "before":
            def nxt(args=None):
                raise _Suspend(args)
        else:
            def nxt(args=None):
                if "error" in p:
                    raise RpcError(CHAIN_FAILED, (p["error"] or {}).get("message", "host failed"))
                return p.get("result")
        try:
            out = self._call_handler(fn, copy.deepcopy(original), nxt, ctx)
        except _Suspend as stop:
            if stop.args_given is not None and stop.args_given != original:
                return {"outcome": "proceed", "args": stop.args_given}
            return {"outcome": "proceed"}
        return self._stage_outcome(out, stage, stage == "after")

    def _stage_outcome(self, out, stage, called):
        res = self._outcome(out, called)
        if stage == "after" and res["outcome"] == "cancel":
            raise RuntimeError("an after stage cannot cancel; use the before stage")
        return res
