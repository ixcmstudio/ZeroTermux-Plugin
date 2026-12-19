"""Runs the fixed cases in tools/tests/cases against tools/check.py.

Each case is one JSON file:
  description  what the case pins down
  manifest     the full plugin.json
  files        extra package files: path -> JSON value (written as JSON) or string
  expect       "ok", or a list of substrings that must each appear in some problem line
  appAccepts   optional; true when check.py is deliberately stricter than the app and the
               app's own parser accepts the package (see tools/CHECK_PARITY.md)

Scripts named by the manifest (any string ending in .sh) get a stub unless `files`
provides them, and README.md and LICENSE are added; those two are repository rules,
not part of the app's checks. The same files drive the app-side parity test described
in tools/CHECK_PARITY.md, so keep them self-contained.

Run from the repository root: python3 -m unittest discover -s tools
"""

import glob
import json
import os
import sys
import tempfile
import unittest

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS_DIR)

import check  # noqa: E402

CASES_DIR = os.path.join(TOOLS_DIR, "tests", "cases")
STUB = "#!/bin/sh\n. \"$ZT_PLUGIN_LIB\"\nzt_ok '{}'\n"


def script_paths(value):
    if isinstance(value, str):
        return [value] if value.endswith(".sh") else []
    if isinstance(value, list):
        return [p for item in value for p in script_paths(item)]
    if isinstance(value, dict):
        return [p for item in value.values() for p in script_paths(item)]
    return []


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def build(case, root):
    manifest = case["manifest"]
    plugin_id = manifest["id"] if isinstance(manifest.get("id"), str) else "case.plugin"
    plugin_dir = os.path.join(root, plugin_id)
    write(os.path.join(plugin_dir, "plugin.json"), json.dumps(manifest))
    write(os.path.join(plugin_dir, "README.md"), "# Case\n")
    write(os.path.join(plugin_dir, "LICENSE"), "License\n")
    files = case.get("files", {})
    for rel in script_paths(manifest):
        if rel not in files and not rel.startswith(("/", "..")) and "\\" not in rel:
            write(os.path.join(plugin_dir, *rel.split("/")), STUB)
    for rel, content in files.items():
        text = content if isinstance(content, str) else json.dumps(content)
        write(os.path.join(plugin_dir, *rel.split("/")), text)
    return plugin_dir


class CaseTests(unittest.TestCase):
    def test_cases_exist(self):
        self.assertTrue(glob.glob(os.path.join(CASES_DIR, "*.json")))

    def test_cases(self):
        for path in sorted(glob.glob(os.path.join(CASES_DIR, "*.json"))):
            name = os.path.basename(path)
            with open(path, encoding="utf-8") as handle:
                case = json.load(handle)
            with self.subTest(name), tempfile.TemporaryDirectory() as root:
                problems = check.check_plugin_dir(build(case, root)).items
                expect = case["expect"]
                if expect == "ok":
                    self.assertEqual(problems, [], case["description"])
                else:
                    self.assertTrue(problems, f"{name}: expected problems, got none")
                    for needle in expect:
                        self.assertTrue(
                            any(needle in line for line in problems),
                            f"{name}: no problem mentions {needle!r}; got {problems}",
                        )


if __name__ == "__main__":
    unittest.main()
