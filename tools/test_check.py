"""Tests for tools/check.py and tools/pack.py.

Run from the repository root: python3 -m unittest discover -s tools
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS_DIR)

import check  # noqa: E402
import pack  # noqa: E402


def write(path, content, binary=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if binary:
        with open(path, "wb") as f:
            f.write(content)
    else:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)


def base_manifest(plugin_id="test.plugin"):
    return {
        "schema": 2,
        "id": plugin_id,
        "version": "1.0.0",
        "minAppVersion": 1,
        "name": {"en": "Test"},
        "summary": {"en": "A test plugin"},
        "description": {"en": "A test plugin."},
        "developer": "tester",
        "license": "Apache-2.0",
        "source": "https://example.com/test",
        "environments": ["debian"],
        "capabilities": ["network"],
        "requires": {
            "root": True,
            "commands": [{"name": "apt-get", "packages": {"apt": "apt"}}],
        },
        "contributes": {
            "panels": [
                {
                    "id": "main",
                    "title": {"en": "Main"},
                    "schema": "panels/main.json",
                    "script": "scripts/main.sh",
                }
            ],
            "infoRows": [
                {"id": "status", "label": {"en": "Status"}, "script": "scripts/info.sh"}
            ],
        },
    }


def base_plugin(root, manifest=None, extra_files=None):
    """Create a minimal valid plugin tree under root and return the plugin dir."""
    plugin_dir = os.path.join(root, "test.plugin")
    os.makedirs(plugin_dir, exist_ok=True)
    write(os.path.join(plugin_dir, "plugin.json"), json.dumps(manifest or base_manifest()))
    write(os.path.join(plugin_dir, "README.md"), "# Test\n")
    write(os.path.join(plugin_dir, "LICENSE"), "Apache License\n")
    write(
        os.path.join(plugin_dir, "panels", "main.json"),
        json.dumps({"kind": "form", "fields": [{"key": "x", "label": {"en": "X"}}]}),
    )
    write(os.path.join(plugin_dir, "scripts", "main.sh"), "#!/bin/sh\n. \"$ZT_PLUGIN_LIB\"\nzt_ok '{}'\n")
    write(os.path.join(plugin_dir, "scripts", "info.sh"), "#!/bin/sh\n. \"$ZT_PLUGIN_LIB\"\nzt_text 'ok'\n")
    for rel, content in (extra_files or {}).items():
        write(os.path.join(plugin_dir, rel), content)
    return plugin_dir


class CheckManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def check_manifest(self, manifest, extra_files=None):
        plugin_dir = base_plugin(self.tmp, manifest, extra_files)
        problems = check.check_plugin_dir(plugin_dir)
        return [p for p in problems.items]

    def test_valid_plugin_passes(self):
        self.assertEqual(self.check_manifest(base_manifest()), [])

    def test_missing_required_field(self):
        manifest = base_manifest()
        del manifest["version"]
        problems = self.check_manifest(manifest)
        self.assertTrue(any("version" in p for p in problems))

    def test_schema_must_be_2(self):
        manifest = base_manifest()
        manifest["schema"] = 1
        problems = self.check_manifest(manifest)
        self.assertTrue(any("schema" in p for p in problems))

    def test_bad_path_traversal(self):
        manifest = base_manifest()
        manifest["contributes"]["panels"][0]["script"] = "../outside.sh"
        problems = self.check_manifest(manifest)
        self.assertTrue(any("path" in p or "segment" in p for p in problems))

    def test_icon_with_paths_passes(self):
        manifest = base_manifest()
        manifest["icon"] = "icon.svg"
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M4 4h16v16H4z"/></svg>\n'
        self.assertEqual(self.check_manifest(manifest, {"icon.svg": svg}), [])

    def check_warnings(self, manifest, extra_files=None):
        return check.check_plugin_dir(base_plugin(self.tmp, manifest, extra_files)).warnings

    def test_icon_with_color_or_other_elements_warns(self):
        manifest = base_manifest()
        manifest["icon"] = "icon.svg"
        for svg in (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M4 4h16v16H4z" fill="red"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle r="4"/></svg>',
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><path d="M4 4h16v16H4z"/></svg>',
        ):
            # The app installs the plugin and only logs the icon, so it is a warning.
            self.assertEqual(self.check_manifest(manifest, {"icon.svg": svg}), [], svg)
            self.assertTrue(any("icon" in p for p in self.check_warnings(manifest, {"icon.svg": svg})), svg)

    def test_icon_file_missing(self):
        manifest = base_manifest()
        manifest["icon"] = "icon.svg"
        self.assertEqual(self.check_manifest(manifest), [])
        self.assertTrue(any("missing" in p for p in self.check_warnings(manifest)))

    def test_referenced_file_missing(self):
        manifest = base_manifest()
        manifest["contributes"]["infoRows"][0]["script"] = "scripts/nope.sh"
        problems = self.check_manifest(manifest)
        self.assertTrue(any("missing" in p for p in problems))

    def test_colors_instead_of_ansi(self):
        manifest = base_manifest()
        manifest["contributes"]["colorSchemes"] = [
            {"id": "bad", "name": {"en": "Bad"}, "file": "colors/bad.json"}
        ]
        problems = self.check_manifest(
            manifest,
            {"colors/bad.json": json.dumps({"foreground": "#fff", "background": "#000", "colors": ["#000"] * 16})},
        )
        self.assertTrue(any("ansi" in p for p in problems))

    def test_crlf_script(self):
        plugin_dir = base_plugin(
            self.tmp,
            base_manifest(),
            {"scripts/crlf.sh": "#!/bin/sh\r\necho hi\r\n"},
        )
        # Point a contribution at the CRLF script so it is linted as referenced.
        with open(os.path.join(plugin_dir, "plugin.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        manifest["contributes"]["infoRows"][0]["script"] = "scripts/crlf.sh"
        write(os.path.join(plugin_dir, "plugin.json"), json.dumps(manifest))
        problems = check.check_plugin_dir(plugin_dir)
        self.assertTrue(any("LF" in p or "CR" in p for p in problems.items))

    def test_bash_only_syntax(self):
        problems = self.check_manifest(
            base_manifest(),
            {"scripts/bad.sh": "#!/bin/bash\n[[ -f x ]] && echo yes\n"},
        )
        # The file is unreferenced, but check.py lints every *.sh in the package.
        self.assertTrue(any("bash-only" in p for p in problems))

    def test_dir_name_must_match_id(self):
        plugin_dir = os.path.join(self.tmp, "wrong.name")
        shutil.copytree(base_plugin(self.tmp), plugin_dir)
        problems = check.check_plugin_dir(plugin_dir)
        self.assertTrue(any("directory name" in p for p in problems.items))

    def test_text_object_requires_en(self):
        manifest = base_manifest()
        manifest["name"] = {"zh": "测试"}
        problems = self.check_manifest(manifest)
        self.assertTrue(any("'en'" in p for p in problems))

    def test_choice_options_optional(self):
        schema = {"kind": "form", "fields": [{"key": "l", "label": {"en": "L"}, "type": "choice"}]}
        problems = self.check_manifest(base_manifest(), {"panels/main.json": json.dumps(schema)})
        self.assertEqual(problems, [])

    def test_run_mode_values(self):
        manifest = base_manifest()
        manifest["contributes"]["environmentActions"] = [
            {"id": "open", "title": {"en": "Open"}, "panel": "main", "run": "background"}
        ]
        self.assertEqual(self.check_manifest(manifest), [])
        manifest["contributes"]["environmentActions"][0]["run"] = "weird"
        problems = self.check_manifest(manifest)
        self.assertTrue(any("run" in p for p in problems))

    def test_pages_and_shared_id_space(self):
        manifest = base_manifest()
        del manifest["contributes"]["panels"]
        manifest["contributes"]["pages"] = [
            {"id": "main", "title": {"en": "Main"}, "file": "pages/main.json", "script": "scripts/main.sh"}
        ]
        manifest["contributes"]["environmentActions"] = [
            {"id": "open", "title": {"en": "Open"}, "panel": "main"}
        ]
        page = {
            "components": [
                {"type": "info", "id": "current", "label": {"en": "Current"}},
                {"type": "buttons", "id": "actions", "buttons": [{"label": {"en": "Go"}, "action": {"type": "submit"}}]},
                {"type": "list", "id": "items", "action": {"type": "confirm", "text": {"en": "Use {title}?"}, "action": {"type": "submit"}}},
            ]
        }
        self.assertEqual(self.check_manifest(manifest, {"pages/main.json": json.dumps(page)}), [])

    def test_page_rejects_unknown_style_key(self):
        manifest = base_manifest()
        manifest["contributes"]["pages"] = [
            {"id": "p", "title": {"en": "P"}, "file": "pages/p.json", "script": "scripts/main.sh"}
        ]
        page = {"components": [{"type": "info", "id": "x", "label": {"en": "X"}, "color": "#fff"}]}
        problems = self.check_manifest(manifest, {"pages/p.json": json.dumps(page)})
        self.assertTrue(any("unknown keys" in p for p in problems))

    def test_page_info_text_object(self):
        manifest = base_manifest()
        manifest["contributes"]["pages"] = [
            {
                "id": "p",
                "title": {"en": "P"},
                "file": "pages/p.json",
                "script": "scripts/main.sh",
                "info": {"en": "A note", "zh": "说明"},
            }
        ]
        page = {"components": [{"type": "info", "id": "x", "label": {"en": "X"}}]}
        self.assertEqual(self.check_manifest(manifest, {"pages/p.json": json.dumps(page)}), [])
        manifest["contributes"]["pages"][0]["info"] = {"zh": "说明"}
        problems = self.check_manifest(manifest, {"pages/p.json": json.dumps(page)})
        self.assertTrue(any("info" in p and "'en'" in p for p in problems))

    def test_page_action_value_text_object(self):
        manifest = base_manifest()
        manifest["contributes"]["pages"] = [
            {"id": "p", "title": {"en": "P"}, "file": "pages/p.json", "script": "scripts/main.sh"}
        ]
        page = {
            "components": [
                {
                    "type": "action",
                    "id": "entry",
                    "title": {"en": "Entry"},
                    "value": {"en": "14", "zh": "14 个"},
                    "action": {"type": "page", "page": "p"},
                }
            ]
        }
        self.assertEqual(self.check_manifest(manifest, {"pages/p.json": json.dumps(page)}), [])
        page["components"][0]["value"] = {"zh": "14 个"}
        problems = self.check_manifest(manifest, {"pages/p.json": json.dumps(page)})
        self.assertTrue(any("value" in p and "'en'" in p for p in problems))

    def test_panel_info_text_object(self):
        manifest = base_manifest()
        manifest["contributes"]["panels"][0]["info"] = {"en": "A note"}
        self.assertEqual(self.check_manifest(manifest), [])
        manifest["contributes"]["panels"][0]["info"] = "not a text object"
        problems = self.check_manifest(manifest)
        self.assertTrue(any("info" in p for p in problems))


class PackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.plugin_dir = base_plugin(self.tmp)

    def test_pack_reproducible(self):
        out1 = pack.pack(self.plugin_dir, os.path.join(self.tmp, "b1"))
        out2 = pack.pack(self.plugin_dir, os.path.join(self.tmp, "b2"))
        with open(out1, "rb") as f:
            data1 = f.read()
        with open(out2, "rb") as f:
            data2 = f.read()
        self.assertEqual(data1, data2)
        self.assertTrue(out1.endswith("test.plugin-1.0.0.ztplugin"))

    def test_pack_entry_order_and_fixed_time(self):
        out = pack.pack(self.plugin_dir, os.path.join(self.tmp, "b"))
        with zipfile.ZipFile(out) as zf:
            names = zf.namelist()
            self.assertEqual(names[0], "README.md")
            self.assertEqual(names[1], "LICENSE")
            self.assertEqual(names[2], "plugin.json")
            for info in zf.infolist():
                self.assertEqual(info.date_time, pack.FIXED_TIME)

    def test_pack_stdlib_only(self):
        # pack.py imports only stdlib modules.
        import ast

        with open(os.path.join(TOOLS_DIR, "pack.py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        mods = {n.names[0].name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertTrue(mods <= set(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
