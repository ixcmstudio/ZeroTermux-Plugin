#!/bin/sh
# Launcher for the intercept script; same reasons as bin/main.sh.
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$ZT_PLUGIN_DIR/once.py"
