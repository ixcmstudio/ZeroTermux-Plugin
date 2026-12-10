#!/usr/bin/env python3
"""Build a reproducible .ztplugin package from a plugin directory.

Usage: python3 tools/pack.py plugins/<plugin-id>

Writes build/<id>-<version>.ztplugin (a ZIP file). Entry order is fixed
(README.md, LICENSE, plugin.json, then the rest sorted by path) and every
entry gets the same timestamp, so building the same source twice produces
the same bytes. Only the Python standard library is used.
"""

import json
import os
import stat
import sys
import zipfile

BUILD_DIR = "build"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
FIRST_FILES = ("README.md", "LICENSE", "plugin.json")


def collect_files(root):
    """All regular files under root, as plugin-relative POSIX paths."""
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            files.append((rel, path))
    return files


def entry_order(files):
    def key(rel):
        if rel in FIRST_FILES:
            return (0, FIRST_FILES.index(rel))
        return (1, rel)

    return sorted(files, key=lambda item: key(item[0]))


def pack(plugin_dir, out_dir=BUILD_DIR):
    root = os.path.abspath(plugin_dir)
    with open(os.path.join(root, "plugin.json"), "r", encoding="utf-8") as f:
        manifest = json.load(f)
    plugin_id = manifest["id"]
    version = manifest["version"]

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{plugin_id}-{version}.ztplugin")
    files = entry_order(collect_files(root))

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, path in files:
            info = zipfile.ZipInfo(rel, date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH) << 16
            with open(path, "rb") as f:
                zf.writestr(info, f.read())
    return out_path


def main(argv):
    if len(argv) != 2:
        print("usage: pack.py <plugin-dir>", file=sys.stderr)
        return 2
    try:
        out = pack(argv[1])
    except (OSError, KeyError, json.JSONDecodeError) as e:
        print(f"pack failed: {e}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
