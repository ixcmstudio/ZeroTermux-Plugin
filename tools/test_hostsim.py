"""Tests for tools/hostsim.py, the Python and Node SDKs and the zt.sh protocol 3 helpers.

Run from the repository root: python3 -m unittest discover -s tools
The Node tests are skipped when node is missing; the zt.sh test when /bin/sh or
zt.sh (set ZT_SH, or check out ZeroTermux-Next next to this repository) is missing.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS_DIR)
sys.path.insert(0, TOOLS_DIR)

import hostsim  # noqa: E402
from hostsim import HostSim, HostTimeout, RpcErr  # noqa: E402

PY_HELLO = os.path.join(ROOT, "sdk", "python", "examples", "hello")
NODE_HELLO = os.path.join(ROOT, "sdk", "node", "examples", "hello")
FIXTURES = os.path.join(TOOLS_DIR, "testdata")
NODE = shutil.which("node")
SH = shutil.which("sh")

BASE_ARGS = {"environment": {"id": 1}, "variables": {"TERM": "xterm"}}


def py_launcher(script):
    # Shell launchers (bin/*.sh) start python3 themselves, as the app starts them with /bin/sh.
    if script.endswith(".sh"):
        return [SH, script]
    return [sys.executable, script]


def node_launcher(script):
    return [NODE, script]


def sh_launcher(script):
    return [SH, script]


def find_zt_sh():
    candidates = [os.environ.get("ZT_SH", "")]
    for base in (ROOT, os.path.dirname(ROOT)):
        candidates.append(os.path.join(base, "ZeroTermux-Next", "app", "src", "main", "assets", "zt.sh"))
    for c in candidates:
        if c and os.path.isfile(c):
            with open(c, encoding="utf-8") as fh:
                if "zt3_begin" in fh.read():
                    return c
    return None


class SdkContract:
    """Behaviour every SDK must show against the simulator (mixed into per-language cases)."""

    plugin_dir = None
    launcher = None

    def sim(self, **kw):
        sim = HostSim(self.plugin_dir, kw.pop("scenario", None), self.launcher, **kw)
        self.addCleanup(sim.stop)
        sim.start_program()  # the app has started the program once the first region call arrives
        return sim

    def test_handshake_registers_within_declaration(self):
        sim = self.sim()
        inst = sim.start_program()
        self.assertEqual(inst.state, "running")
        self.assertEqual(inst.registrations["session.open@1"]["behaviors"], ["observe", "modify-args"])
        self.assertNotIn("environment.start@1", inst.registrations)

    def test_action_uses_storage_and_status(self):
        sim = self.sim()
        first = sim.call("action/run", {"contribution": "count"}, mode="program")
        second = sim.call("action/run", {"contribution": "count"}, mode="program")
        self.assertEqual([first["message"], second["message"]], ["Run 1", "Run 2"])
        self.assertEqual(sim.scenario.storage["plugin"]["runs"], 2)
        self.assertTrue(any(e["method"] == "run/status" for e in sim.instance.events))

    def test_program_intercept_modifies_args(self):
        sim = self.sim()
        seen = {}
        res = sim.invoke_region("session.open@1", dict(BASE_ARGS, variables={"TERM": "x"}),
                                impl=lambda a: seen.update(a) or {"ok": True})
        self.assertEqual(seen["variables"], {"TERM": "x", "HELLO": "1"})
        link = res["trace"]["links"][0]
        self.assertEqual((link["outcome"], link["form"]), ("modify-args", "program"))

    def test_one_shot_two_stage_intercept(self):
        sim = self.sim()
        seen = {}
        res = sim.invoke_region("environment.start@1", dict(BASE_ARGS, variables={}),
                                impl=lambda a: seen.update(a) or {"state": "running"})
        self.assertEqual(seen["variables"], {"ONCE": "1"})  # the before stage changed the arguments
        self.assertEqual(res["result"], {"state": "running"})
        link = res["trace"]["links"][0]
        self.assertEqual((link["outcome"], link["form"]), ("modify-args", "script"))
        logged = [e for e in sim.logs if e.get("message") == "environment started"]
        self.assertEqual(logged[-1]["data"], {"result": {"state": "running"}})  # the after stage got the result

    def test_one_shot_after_stage_gets_host_failure(self):
        sim = self.sim()

        def impl(args):
            raise RuntimeError("disk full")
        res = sim.invoke_region("environment.start@1", dict(BASE_ARGS, variables={}), impl=impl)
        self.assertEqual(res["status"], "failed")


class PythonSdkTest(SdkContract, unittest.TestCase):
    plugin_dir = PY_HELLO
    launcher = staticmethod(py_launcher)

    def test_undeclared_capability_fails_in_the_sdk(self):
        sim = self.sim()
        inst = sim.start_program()
        # The example declares storage only: the SDK refuses before sending anything.
        sys.path.insert(0, os.path.join(ROOT, "sdk", "python"))
        import zerotermux
        plugin = zerotermux.Plugin(stdin=None, stdout=None, env={})
        plugin.init = {"capabilities": ["storage"]}
        with self.assertRaises(zerotermux.CapabilityError):
            plugin.host.read_clipboard()
        self.assertEqual(inst.state, "running")


@unittest.skipUnless(NODE, "node is not installed")
class NodeSdkTest(SdkContract, unittest.TestCase):
    plugin_dir = NODE_HELLO
    launcher = staticmethod(node_launcher)


class SimulatorTest(unittest.TestCase):
    """Host rules, with the Python SDK's behaviour fixture as the plugin."""

    def sim(self, plugin="behaviors", **kw):
        sim = HostSim(os.path.join(FIXTURES, plugin), kw.pop("scenario", None), py_launcher, **kw)
        self.addCleanup(sim.stop)
        return sim

    def region(self, sim, mode, **kw):
        args = dict(BASE_ARGS, variables={}, mode=mode)
        sim.start_program()
        return sim.invoke_region("session.open@1", args, **kw)

    def test_cancel_with_reason(self):
        res = self.region(self.sim(), "cancel")
        self.assertEqual(res["status"], "cancelled")
        self.assertEqual(res["final"]["reason"], "Not now")

    def test_cancel_reason_with_control_characters_is_dropped(self):
        res = self.region(self.sim(), "cancel-control")
        self.assertEqual(res["status"], "cancelled")
        self.assertIsNone(res["final"]["reason"])

    def test_replace_skips_the_host_implementation(self):
        called = []
        res = self.region(self.sim(), "replace", impl=lambda a: called.append(a) or {})
        self.assertEqual(res["result"], {"by": "plugin"})
        self.assertEqual(called, [])

    def test_beyond_registration_is_a_failed_ring_and_the_call_proceeds(self):
        # The plugin registered observe only, then asks for cancel.
        sim = self.sim()
        res = self.region(sim, "beyond")
        link = res["trace"]["links"][0]
        self.assertEqual((res["status"], link["outcome"]), ("completed", "failed"))
        self.assertEqual(link["failure"]["kind"], "beyond-registration")

    def test_invalid_output_proceeds_unchanged(self):
        called = []
        res = self.region(self.sim(), "garbage-outcome", impl=lambda a: called.append(a) or {})
        self.assertEqual(res["trace"]["links"][0]["failure"]["kind"], "invalid-output")
        self.assertEqual(called[0]["variables"], {})

    def test_readonly_field_change_is_rejected_by_hook_next(self):
        res = self.region(self.sim(), "readonly-next")
        link = res["trace"]["links"][0]
        self.assertEqual(link["outcome"], "failed")
        self.assertEqual(res["status"], "completed")

    def test_slow_ring_times_out_and_is_cancelled(self):
        sim = self.sim(limits={"programLinkBudgetMs": 300})
        res = self.region(sim, "slow")
        self.assertEqual(res["trace"]["links"][0]["outcome"], "timeout")
        self.assertEqual(res["status"], "completed")

    def test_time_inside_next_is_not_charged_to_the_ring(self):
        sim = self.sim(limits={"programLinkBudgetMs": 400})

        def slow_host(args):
            import time
            time.sleep(0.8)
            return {"done": True}
        res = self.region(sim, "next-observe", impl=slow_host)
        self.assertEqual(res["trace"]["links"][0]["outcome"], "observe")
        self.assertEqual(res["result"], {"done": True})

    def test_chain_budget_skips_later_rings(self):
        sim = self.sim(limits={"chainBudgetMs": 0})
        res = self.region(sim, "observe")
        self.assertEqual(res["trace"]["links"][0]["skipReason"], "chain-budget")

    def test_suspended_region_is_skipped(self):
        sim = self.sim()
        sim.start_program()
        sim.suspend("session.open@1")
        res = self.region(sim, "observe")
        self.assertEqual(res["trace"]["links"][0]["skipReason"], "suspended")

    def test_host_denies_calls_without_capability(self):
        sim = self.sim()
        inst = sim.start_program()
        with self.assertRaises(RpcErr) as raised:
            sim.host_api(inst, "phone/readClipboard", {})
        self.assertEqual(raised.exception.code, hostsim.NOT_GRANTED)
        self.assertEqual(raised.exception.data, {"capability": "clipboard"})

    def test_register_beyond_declaration_is_refused(self):
        sim = self.sim()
        inst = sim.start_program()
        with self.assertRaises(RpcErr) as raised:
            sim.host_api(inst, "region/register", {"region": "terminal.status@1", "behaviors": ["observe"]})
        self.assertEqual(raised.exception.code, hostsim.NOT_DECLARED)
        self.assertEqual(raised.exception.data["beyond"], ["observe"])

    def test_plugin_failed_carries_the_user_sentence(self):
        sim = self.sim()
        with self.assertRaises(RpcErr) as raised:
            sim.call("action/run", {"contribution": "fail"}, mode="program")
        self.assertEqual((raised.exception.code, raised.exception.message), (hostsim.PLUGIN_FAILED, "Nothing to do."))

    def test_cancel_reaches_the_handler(self):
        sim = self.sim()
        with self.assertRaises(HostTimeout):
            sim.call("action/run", {"contribution": "wait"}, mode="program", timeout_s=0.3)
        inst = sim.instance
        deadline = __import__("time").time() + 3
        while "cancelled" not in " ".join(inst.stderr) and __import__("time").time() < deadline:
            __import__("time").sleep(0.05)
        self.assertIn("cancelled", " ".join(inst.stderr))

    def test_subscription_and_event_delivery(self):
        sim = self.sim(scenario={"sessions": []})
        inst = sim.start_program()
        self.assertEqual(inst.subscriptions, {"session.list"})
        sim.emit_event("session.list", {"change": "opened"})
        deadline = __import__("time").time() + 3
        while "event:opened" not in " ".join(inst.stderr) and __import__("time").time() < deadline:
            __import__("time").sleep(0.05)
        self.assertIn("event:opened", " ".join(inst.stderr))

    def test_surface_update_validation(self):
        sim = self.sim()
        sim.start_program()
        res = sim.call("action/run", {"contribution": "surface"}, mode="program")
        self.assertEqual(res["message"], "ok")
        self.assertIn(("terminal.status@1", "null"), sim.surfaces)
        with self.assertRaises(RpcErr) as raised:
            sim.call("action/run", {"contribution": "surface-bad"}, mode="program")
        self.assertEqual(raised.exception.code, hostsim.PLUGIN_FAILED)

    def test_storage_limits(self):
        sim = self.sim()
        inst = sim.start_program()
        with self.assertRaises(RpcErr) as raised:
            sim.host_api(inst, "storage/set", {"key": "big", "value": "x" * (65 * 1024)})
        self.assertEqual(raised.exception.code, hostsim.TOO_LARGE)
        with self.assertRaises(RpcErr) as raised:
            sim.host_api(inst, "storage/get", {"key": "bad key"})
        self.assertEqual(raised.exception.code, hostsim.INVALID_PARAMS)

    def test_fault_garbage_output_is_a_protocol_error(self):
        sim = self.sim(inject={"garbage": 20})
        try:
            sim.call("action/run", {"contribution": "count"}, mode="program", timeout_s=3)
        except (RpcErr, HostTimeout):
            pass
        sim.instance.proc.wait(5)
        self.assertEqual(sim.instance.exit_reason, "protocol-error")

    def test_fault_hang_is_detected_after_three_timeouts(self):
        sim = self.sim(inject={"hang": 1}, limits={"handshakeTimeoutMs": 1000})
        with self.assertRaises(RpcErr):
            sim.start_program()  # the handshake answer is swallowed
        self.assertEqual(sim.instance.exit_reason, "handshake-failed")

    def test_fault_crash_is_detected(self):
        sim = self.sim(inject={"crash_after": 1})
        try:
            sim.call("action/run", {"contribution": "count"}, mode="program", timeout_s=2)
        except (RpcErr, HostTimeout):
            pass
        sim.instance.proc.wait(5)
        self.assertEqual(sim.instance.state, "crashed")

    def test_main_prints_a_report(self):
        steps = os.path.join(tempfile.mkdtemp(), "steps.json")
        with open(steps, "w") as fh:
            json.dump([{"call": "action/run", "params": {"contribution": "count"}, "mode": "program"}], fh)
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = hostsim.main([os.path.join(FIXTURES, "behaviors"), "--steps", steps,
                                 "--command", sys.executable])
        report = json.loads(buf.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["steps"][0]["result"]["message"], "Run 1")


    def test_declaration_outside_the_region_contract_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "plugin.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema": 3, "id": "dev.example.bad", "version": "1.0.0", "minAppVersion": 6,
                           "name": {"en": "Bad"}, "capabilities": [],
                           "intercepts": [{"region": "environment.start@1",
                                           "may": ["modify-args", "modify-result"], "script": "x.sh",
                                           "phases": ["before"]}],
                           "contributes": {}}, fh)
            with self.assertRaises(ValueError) as raised:
                HostSim(tmp, None, sh_launcher)
            self.assertIn("modify-result", str(raised.exception))
            self.assertIn("environment.start@1", str(raised.exception))

    def test_engine_intercepts_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "plugin.json"), "w", encoding="utf-8") as fh:
                json.dump({"schema": 3, "id": "dev.example.js", "version": "1.0.0", "minAppVersion": 6,
                           "name": {"en": "Js"}, "capabilities": [],
                           "intercepts": [{"region": "session.output@1", "may": ["modify-args"],
                                           "experimental": True, "script": "f.js", "engine": "js"}],
                           "contributes": {}}, fh)
            with self.assertRaises(ValueError) as raised:
                HostSim(tmp, None, sh_launcher)
            self.assertIn("does not run engine scripts", str(raised.exception))


@unittest.skipUnless(SH and find_zt_sh(), "/bin/sh or zt.sh is not available")
class ZtShProtocol3Test(unittest.TestCase):
    def sim(self):
        sim = HostSim(os.path.join(FIXTURES, "shell"), None, sh_launcher, zt_sh=find_zt_sh())
        self.addCleanup(sim.stop)
        return sim

    def test_action_run_with_status_and_param(self):
        sim = self.sim()
        res = sim.call("action/run", {"script": "run.sh", "contribution": "x", "name": "Ana \"Q\""})
        self.assertEqual(res, {"message": "hi Ana \"Q\""})
        self.assertEqual(sim.last_once.events[0]["text"], "working")

    def test_fail_uses_the_user_error_code(self):
        sim = self.sim()
        with self.assertRaises(RpcErr) as raised:
            sim.call("action/run", {"script": "run.sh", "contribution": "x", "name": "fail"})
        self.assertEqual((raised.exception.code, raised.exception.message), (hostsim.PLUGIN_FAILED, "no way"))

    def test_intercept_stages(self):
        sim = self.sim()
        seen = {}
        res = sim.invoke_region("environment.start@1", dict(BASE_ARGS, variables={}),
                                impl=lambda a: seen.update(a) or {"state": "running"})
        self.assertEqual(res["trace"]["links"][0]["outcome"], "modify-args")
        self.assertEqual(seen["variables"], {"SH": "1"})
        self.assertEqual(res["result"], {"state": "running"})


class BudgetDefaultsTest(unittest.TestCase):
    """The host budgets are the fixed numbers from the coordinator: 2 s, 5 s and 10 s."""

    def test_defaults(self):
        from hostsim import DEFAULT_LIMITS
        self.assertEqual(DEFAULT_LIMITS["programLinkBudgetMs"], 2000)
        self.assertEqual(DEFAULT_LIMITS["scriptLinkBudgetMs"], 5000)
        self.assertEqual(DEFAULT_LIMITS["chainBudgetMs"], 10000)
        self.assertNotIn("linkBudgetMs", DEFAULT_LIMITS)


if __name__ == "__main__":
    unittest.main()
