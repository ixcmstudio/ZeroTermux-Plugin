"""Resident program: one counter action and one interception of session.open@1."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from zerotermux import Plugin, PluginFailed, proceed  # noqa: E402

zt = Plugin()


@zt.method("action/run")
def count(params, ctx):
    runs = ctx.host.storage_get("runs", 0) + 1
    if runs > 100:
        raise PluginFailed("The counter is full." if not zt.locale.startswith("zh") else "计数已满。")
    ctx.host.storage_set("runs", runs)
    ctx.status("Counting")
    return {"message": "Run %d" % runs}


@zt.intercept("session.open@1")
def tag_session(args, next):
    args["variables"]["HELLO"] = "1"
    return proceed(args)


if __name__ == "__main__":
    sys.exit(zt.run())
