"""One-shot script: a two-stage intercept of environment.start@1.

The "before" stage changes the arguments (modify-args): before the call to
next() the process ends that stage with the new arguments, and the host runs the
rest of the chain. The "after" stage runs the function again from the top, and
next() returns the real result; this example only observes it and writes a log
line, so it declares no modify-result.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from zerotermux import Plugin  # noqa: E402

zt = Plugin()


@zt.intercept("environment.start@1")
def tag_start(args, next, ctx):
    args["variables"]["ONCE"] = "1"      # repeated in the after stage, so keep it idempotent
    result = next(args)
    ctx.host.log("info", "environment started", {"result": result})
    return None


if __name__ == "__main__":
    sys.exit(zt.run())
