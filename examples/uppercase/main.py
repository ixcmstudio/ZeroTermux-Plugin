"""Highlight errors: rewrites "error" to "ERROR" in the output the user sees.

session.output@1 is a streaming region, so the program cannot call next(): it
answers hook/invoke with the rewritten bytes only. The host keeps the original
output for the AI assistant, MCP clients and the remote web page (E5).
"""
import base64
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from zerotermux import Plugin, proceed  # noqa: E402

zt = Plugin()

# Same length as the original, so escape sequences and cursor columns stay intact.
# A word split across two chunks is not matched; the host cuts chunks at clean
# boundaries, which is enough for a demonstration.
ERROR = re.compile(rb"error")


@zt.intercept("session.output@1", behaviors=["modify-args"])
def rewrite(args, next, ctx):
    data = base64.b64decode(args.get("bytes", ""))
    changed = ERROR.sub(b"ERROR", data)
    if changed == data:
        return proceed()
    out = dict(args)
    out["bytes"] = base64.b64encode(changed).decode("ascii")
    return proceed(out)


if __name__ == "__main__":
    sys.exit(zt.run())
