"""One-shot script: the same intercept() writing, split into two stages by the SDK.

Before the call to next() the process ends the "before" stage with the new
arguments; the host runs the rest of the chain and starts the script again for
the "after" stage, where next() returns the real result.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from zerotermux import Plugin, return_value  # noqa: E402

zt = Plugin()


@zt.intercept("environment.start@1")
def tag_start(args, next):
    args["variables"]["ONCE"] = "1"      # repeated in the after stage, so keep it idempotent
    result = next(args)
    result["tagged"] = True
    return return_value(result)


if __name__ == "__main__":
    sys.exit(zt.run())
