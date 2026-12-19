"""Runs the fixed cases in tools/tests/cases against tools/check.py.

Each case is one JSON file:
  description  what the case pins down
  manifest     the full plugin.json
  files        extra package files: path -> JSON value (written as JSON) or string
  expect       "ok" (no format errors), or a list of substrings that must each appear in
               some format error
  warnings     substrings that must each appear in a warning; a case without this key must
               produce no warning. A case with warnings still passes: the app accepts it
  intake       substrings that must each appear in an intake requirement problem; such a
               case has no format error
  omit         package files the harness must not create (README.md, LICENSE)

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
    omit = case.get("omit", [])
    for name, text in (("README.md", "# Case\n"), ("LICENSE", "License\n")):
        if name not in omit:
            write(os.path.join(plugin_dir, name), text)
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
                problems = check.check_plugin_dir(build(case, root))
                expect = case["expect"]
                # Only format errors are compared with the app; intake and warnings are
                # checked separately.
                if expect == "ok":
                    self.assertEqual(problems.errors, [], case["description"])
                else:
                    self.assertTrue(problems.errors, f"{name}: expected errors, got none")
                    for needle in expect:
                        self.assertTrue(
                            any(needle in line for line in problems.errors),
                            f"{name}: no error mentions {needle!r}; got {problems.errors}",
                        )
                self.check_warnings(name, case.get("warnings", []), problems.warnings)
                self.check_intake(name, case.get("intake", []), problems.intake_items)

    def check_warnings(self, name, needles, warnings):
        if not needles:
            self.assertEqual(warnings, [], f"{name}: unexpected warnings")
        for needle in needles:
            matching = [line for line in warnings if needle in line]
            self.assertTrue(matching, f"{name}: no warning mentions {needle!r}; got {warnings}")
            self.assertTrue(
                all(check.Problems.WARNING_NOTE in line for line in matching),
                f"{name}: warning lacks the standard note",
            )

    def check_intake(self, name, needles, items):
        if not needles:
            self.assertEqual(items, [], f"{name}: unexpected intake problems")
        for needle in needles:
            self.assertTrue(
                any(needle in line for line in items),
                f"{name}: no intake problem mentions {needle!r}; got {items}",
            )


if __name__ == "__main__":
    unittest.main()
