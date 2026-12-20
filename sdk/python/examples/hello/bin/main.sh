#!/bin/sh
# The host starts a program with /bin/sh; hand over to python3 so the plugin
# itself can be written in Python. exec keeps one process for the host to manage.
# The package directory is read-only; a __pycache__ written there would change the
# package, and the app's integrity check would then disable the plugin on restart.
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$ZT_PLUGIN_DIR/main.py"
