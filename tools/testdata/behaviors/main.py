"""Test fixture: behaves the way args["mode"] or params.contribution says."""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "sdk", "python"))
from zerotermux import Plugin, PluginFailed, RpcError, cancel, proceed, return_value  # noqa: E402

zt = Plugin()


@zt.intercept("session.open@1")
def open_session(args, next, ctx):
    mode = args.get("mode")
    if mode == "cancel":
        return cancel("Not now")
    if mode == "cancel-control":
        return cancel("a\nb")
    if mode == "replace":
        return return_value({"by": "plugin"})
    if mode == "beyond":
        ctx.host.region_register("session.open@1", ["observe"])
        return cancel("too much")
    if mode == "garbage-outcome":
        return {"outcome": "explode"}
    if mode == "readonly-next":
        changed = dict(args, environment={"id": 99})
        next(changed)
        return None
    if mode == "slow":
        time.sleep(2)
        return None
    if mode == "next-observe":
        next()
        return None
    return None


@zt.method("action/run")
def action(params, ctx):
    which = params.get("contribution")
    if which == "count":
        runs = ctx.host.storage_get("runs", 0) + 1
        ctx.host.storage_set("runs", runs)
        return {"message": "Run %d" % runs}
    if which == "fail":
        raise PluginFailed("Nothing to do.")
    if which == "wait":
        while not ctx.cancelled.wait(0.05):
            pass
        print("cancelled", file=sys.stderr, flush=True)
        ctx.check_cancelled()
    if which in ("surface", "surface-bad"):
        value = {"lines": [{"text": "hi"}]} if which == "surface" else {"bogus": 1}
        try:
            ctx.host.surface_update("terminal.status@1", value)
        except RpcError as err:
            raise PluginFailed("surface rejected: %s" % err.code)
        return {"message": "ok"}
    raise PluginFailed("unknown")


@zt.on_event("session.list")
def sessions(data):
    print("event:%s" % data["change"], file=sys.stderr, flush=True)


if __name__ == "__main__":
    sys.exit(zt.run())
