#!/bin/sh
# The host starts a program with /bin/sh; hand over to python3 so the plugin
# itself can be written in Python. exec keeps one process for the host to manage.
exec python3 "$ZT_PLUGIN_DIR/main.py"
