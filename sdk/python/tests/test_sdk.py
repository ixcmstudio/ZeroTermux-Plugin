"""SDK tests that need no host: scripted stdin, captured stdout.

Run: python3 -m unittest discover -s sdk/python/tests
"""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import zerotermux  # noqa: E402
from zerotermux import Plugin, PluginFailed, cancel, proceed, return_value  # noqa: E402

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocol": 3, "mode": "once", "capabilities": ["storage"],
    "declarations": [{"region": "session.open@1", "may": ["observe", "modify-args"]}],
    "host": {"locale": "en"}}}


def drive(plugin_setup, lines, mode="once"):
    """Runs a plugin over the given host lines; returns the parsed output messages."""
    out = io.BytesIO()
    data = b"".join((l if isinstance(l, str) else json.dumps(l)).encode() + b"\n" for l in lines)
    plugin = Plugin(stdin=io.BytesIO(data), stdout=out, env={"ZT_MODE": mode})
    plugin_setup(plugin)
    code = plugin.run()
    msgs = [json.loads(l) for l in out.getvalue().decode().splitlines()]
    return code, msgs


def call(rid, method, params):
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


class SdkTest(unittest.TestCase):
    def test_once_call_answers_and_ends(self):
        def setup(zt):
            @zt.method("action/run")
            def run(params, ctx):
                ctx.status("hi")
                return {"message": params["x"]}
        code, msgs = drive(setup, [INIT, call(2, "action/run", {"x": "ok"})])
        self.assertEqual(code, 0)
        self.assertEqual(msgs[0]["result"]["protocol"], 3)
        self.assertEqual(msgs[1], {"jsonrpc": "2.0", "method": "run/status", "params": {"for": 2, "text": "hi"}})
        self.assertEqual(msgs[2]["result"], {"message": "ok"})

    def test_plugin_failed_is_error_32050(self):
        def setup(zt):
            @zt.method("action/run")
            def run(params, ctx):
                raise PluginFailed("Not possible.")
        _, msgs = drive(setup, [INIT, call(2, "action/run", {})])
        self.assertEqual(msgs[1]["error"], {"code": -32050, "message": "Not possible."})

    def test_unknown_method_and_garbage_lines(self):
        _, msgs = drive(lambda zt: None, [INIT, "not json", "[1]", call(2, "nope", {})])
        codes = [m["error"]["code"] for m in msgs[1:]]
        self.assertEqual(codes, [-32700, -32600, -32601])

    def test_two_stage_before_returns_changed_args(self):
        def setup(zt):
            @zt.intercept("session.open@1")
            def h(args, next):
                args["variables"]["A"] = "1"
                result = next(args)
                return return_value(dict(result, seen=True))
        params = {"invocation": "i", "region": "session.open@1", "args": {"variables": {}}, "context": {}}
        _, before = drive(setup, [INIT, call(2, "intercept/before", params)])
        self.assertEqual(before[1]["result"], {"outcome": "proceed", "args": {"variables": {"A": "1"}}})
        after_params = dict(params, args={"variables": {"A": "1"}}, phase="after", result={"ok": 1})
        _, after = drive(setup, [INIT, call(2, "intercept/after", after_params)])
        self.assertEqual(after[1]["result"], {"outcome": "return", "value": {"ok": 1, "seen": True}})

    def test_before_stage_without_next_can_cancel(self):
        def setup(zt):
            @zt.intercept("session.open@1")
            def h(args, next):
                return cancel("No")
        params = {"invocation": "i", "region": "session.open@1", "args": {}, "context": {}}
        _, msgs = drive(setup, [INIT, call(2, "intercept/before", params)])
        self.assertEqual(msgs[1]["result"], {"outcome": "cancel", "reason": "No"})

    def test_after_stage_cannot_cancel(self):
        def setup(zt):
            @zt.intercept("session.open@1")
            def h(args, next):
                next()
                return cancel("late")
        params = {"invocation": "i", "region": "session.open@1", "args": {}, "result": {}, "phase": "after", "context": {}}
        _, msgs = drive(setup, [INIT, call(2, "intercept/after", params)])
        self.assertEqual(msgs[1]["error"]["code"], -32603)

    def test_program_registrations_default_to_the_declaration(self):
        def setup(zt):
            @zt.intercept("session.open@1")
            def h(args, next):
                return proceed()

            @zt.on_event("session.list")
            def ev(data):
                pass
        init = json.loads(json.dumps(INIT))
        init["params"]["mode"] = "program"
        _, msgs = drive(setup, [init], mode="program")
        self.assertEqual(msgs[0]["result"]["registrations"],
                         [{"region": "session.open@1", "behaviors": ["observe", "modify-args"]}])
        self.assertEqual(msgs[0]["result"]["subscriptions"], ["session.list"])

    def test_wrong_protocol_is_refused(self):
        init = json.loads(json.dumps(INIT))
        init["params"]["protocol"] = 2
        _, msgs = drive(lambda zt: None, [init])
        self.assertEqual(msgs[0]["error"]["code"], -32602)

    def test_capability_check_names_the_missing_capability(self):
        plugin = Plugin(stdin=io.BytesIO(), stdout=io.BytesIO(), env={})
        plugin.init = {"capabilities": ["storage"]}
        with self.assertRaises(zerotermux.CapabilityError) as raised:
            plugin.host.notify("a", "b")
        self.assertIn("notify", str(raised.exception))
        with self.assertRaises(zerotermux.CapabilityError):
            plugin.host.subscribe("session.list")


if __name__ == "__main__":
    unittest.main()
