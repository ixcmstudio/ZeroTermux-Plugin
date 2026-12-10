#!/usr/bin/env python3
"""Check a plugin directory against the ZeroTermux-Next plugin protocol (schema 2).

Usage: python3 tools/check.py plugins/<plugin-id>

Checks the manifest (plugin.json), referenced files, protocol data files
(color schemes, extra-keys layouts, panel schemas), package rules from
doc/plugins.md, and gives scripts a first-pass lint (LF endings, `sh -n`,
a small set of bash-only constructs). Exit status is 0 when no problems
were found, 1 otherwise; every problem is printed as one line.
"""

import json
import os
import re
import subprocess
import sys

SCHEMA = 2
MAX_ENTRIES = 2000
MAX_FILE_SIZE = 20 * 1024 * 1024
MAX_TOTAL_SIZE = 50 * 1024 * 1024
MAX_PANEL_DEPTH = 100

ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,99}")
ENTRY_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")
FIELD_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?(\+[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?$"
)
LOCALE_KEY_RE = re.compile(r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*$")
OS_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PACKAGE_MANAGERS = {"apt", "apk", "dnf", "pacman", "zypper", "xbps", "pkg"}
CAPABILITIES = {"network", "modify-files", "background"}
CONTRIBUTE_KEYS = {
    "colorSchemes",
    "extraKeys",
    "terminalActions",
    "environmentActions",
    "panels",
    "infoRows",
    "runtimes",
    "backgroundTasks",
}
RUN_MODES = {"background", "session"}
COLOR_FIELDS = ("foreground", "background", "cursor", "ansi")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
# Constructs POSIX sh does not have; `sh -n` cannot see them, so grep for them.
BASH_PATTERNS = [
    (re.compile(r"\[\[[ \t]"), "[[ ... ]] test"),
    (re.compile(r"\bfunction\s+[A-Za-z_]"), "function keyword"),
    (re.compile(r"\b(local|declare|typeset|let|select|coproc)\s"), "bash builtin"),
    (re.compile(r"\(\("), "(( arithmetic"),
    (re.compile(r"\bsource\s"), "source builtin (use . instead)"),
]


class Problems:
    def __init__(self):
        self.items = []

    def add(self, where, message):
        self.items.append(f"{where}: {message}")

    def extend(self, other):
        self.items.extend(other.items)

    def __bool__(self):
        return bool(self.items)


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def check_path(value, where, problems, seen_paths=None):
    """A plugin-relative path: no absolute path, dot segments, empty segments or backslash."""
    if not isinstance(value, str) or not value:
        problems.add(where, "path must be a non-empty string")
        return None
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        problems.add(where, f"absolute path not allowed: {value!r}")
        return None
    if "\\" in value:
        problems.add(where, f"backslash not allowed in path: {value!r}")
        return None
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        problems.add(where, f"bad path segment in {value!r}")
        return None
    if seen_paths is not None:
        seen_paths.add(value)
    return value


def check_text_object(value, where, problems, required=True):
    """A localized text object: `en` required and non-empty; other keys are BCP 47-ish tags."""
    if not isinstance(value, dict):
        problems.add(where, "must be a text object")
        return None
    if required:
        en = value.get("en")
        if not isinstance(en, str) or not en.strip():
            problems.add(where, "text object requires a non-empty 'en'")
    for key, text in value.items():
        if not LOCALE_KEY_RE.match(key):
            problems.add(where, f"bad language tag {key!r}")
        if not isinstance(text, str) or not text.strip():
            problems.add(where, f"empty text for language {key!r}")
    return value


def read_json_file(path, problems):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        problems.add(path, f"cannot read: {e}")
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        problems.add(path, f"invalid JSON: {e}")
        return None


def check_manifest(manifest, root, problems):
    """plugin.json rules for schema 2; also collects referenced package paths.

    Returns (data_paths, script_paths): paths referenced by file/schema fields
    versus paths referenced by script fields.
    """
    if not isinstance(manifest, dict):
        problems.add("plugin.json", "must be a JSON object")
        return set(), set()

    if manifest.get("schema") != SCHEMA:
        problems.add("plugin.json", f"schema must be {SCHEMA}")

    plugin_id = manifest.get("id")
    if not isinstance(plugin_id, str) or not ID_RE.fullmatch(plugin_id):
        problems.add("plugin.json", "id must be 3-100 chars of [a-z0-9._-] starting alphanumeric")
    if not isinstance(manifest.get("version"), str) or not SEMVER_RE.match(manifest["version"]):
        problems.add("plugin.json", "version must be semantic versioning")
    if not is_int(manifest.get("minAppVersion")) or manifest["minAppVersion"] < 1:
        problems.add("plugin.json", "minAppVersion must be a positive integer")

    for field in ("name", "summary", "description"):
        check_text_object(manifest.get(field), f"plugin.json {field}", problems)
    if not isinstance(manifest.get("developer"), str) or not manifest["developer"].strip():
        problems.add("plugin.json", "developer must be a non-empty string")
    if not isinstance(manifest.get("license"), str) or not manifest["license"].strip():
        problems.add("plugin.json", "license must be a non-empty string")
    source = manifest.get("source")
    if not isinstance(source, str) or not source.startswith("https://"):
        problems.add("plugin.json", "source must be a full https URL")
    feedback = manifest.get("feedback")
    if feedback is not None and (not isinstance(feedback, str) or not feedback.startswith("https://")):
        problems.add("plugin.json", "feedback must be a full https URL")

    referenced = set()
    script_paths = set()

    environments = manifest.get("environments")
    if environments is not None:
        if not isinstance(environments, list) or not all(isinstance(e, str) for e in environments):
            problems.add("plugin.json", "environments must be an array of strings")
        else:
            for i, env in enumerate(environments):
                if not OS_ID_RE.match(env):
                    problems.add(f"plugin.json environments[{i}]", f"bad os-release id {env!r}")

    capabilities = manifest.get("capabilities")
    if capabilities is not None:
        if not isinstance(capabilities, list) or not all(isinstance(c, str) for c in capabilities):
            problems.add("plugin.json", "capabilities must be an array of strings")
        else:
            for cap in capabilities:
                if cap not in CAPABILITIES:
                    problems.add("plugin.json", f"unknown capability {cap!r}")

    requires = manifest.get("requires")
    if requires is not None:
        if not isinstance(requires, dict):
            problems.add("plugin.json", "requires must be an object")
        else:
            root_req = requires.get("root")
            if root_req is not None and not isinstance(root_req, bool):
                problems.add("plugin.json", "requires.root must be a boolean")
            commands = requires.get("commands")
            if commands is not None:
                if not isinstance(commands, list):
                    problems.add("plugin.json", "requires.commands must be an array")
                else:
                    for i, cmd in enumerate(commands):
                        where = f"plugin.json requires.commands[{i}]"
                        if not isinstance(cmd, dict):
                            problems.add(where, "must be an object")
                            continue
                        name = cmd.get("name")
                        if not isinstance(name, str) or not name.strip():
                            problems.add(where, "name must be a non-empty string")
                        packages = cmd.get("packages")
                        if not isinstance(packages, dict) or not packages:
                            problems.add(where, "packages must be a non-empty object")
                        else:
                            for pm, pkg in packages.items():
                                if pm not in PACKAGE_MANAGERS:
                                    problems.add(f"{where}.packages", f"unknown package manager {pm!r}")
                                if not isinstance(pkg, str) or not pkg.strip():
                                    problems.add(f"{where}.packages.{pm}", "package name must be a non-empty string")

    settings = manifest.get("settings")
    if settings is not None and not isinstance(settings, str):
        problems.add("plugin.json", "settings must be a panel id string")

    contributes = manifest.get("contributes")
    if contributes is None:
        return referenced, script_paths
    if not isinstance(contributes, dict):
        problems.add("plugin.json", "contributes must be an object")
        return referenced, script_paths
    for key in contributes:
        if key not in CONTRIBUTE_KEYS:
            problems.add("plugin.json", f"unknown contributes key {key!r}")

    panel_ids = set()
    panels = contributes.get("panels")
    if panels is not None:
        if not isinstance(panels, list):
            problems.add("plugin.json", "contributes.panels must be an array")
        else:
            seen = set()
            for i, item in enumerate(panels):
                where = f"contributes.panels[{i}]"
                if not isinstance(item, dict):
                    problems.add(where, "must be an object")
                    continue
                pid = item.get("id")
                if not isinstance(pid, str) or not ENTRY_ID_RE.fullmatch(pid):
                    problems.add(where, "bad entry id")
                elif pid in seen:
                    problems.add(where, f"duplicate id {pid!r}")
                else:
                    seen.add(pid)
                    panel_ids.add(pid)
                check_text_object(item.get("title"), f"{where}.title", problems)
                check_path(item.get("schema"), f"{where}.schema", problems, referenced)
                check_path(item.get("script"), f"{where}.script", problems, script_paths)

    if settings is not None and settings not in panel_ids:
        problems.add("plugin.json", f"settings {settings!r} does not name a contributed panel")

    def check_named_entries(key, title_field, path_fields, path_set=None):
        if path_set is None:
            path_set = referenced
        value = contributes.get(key)
        if value is None:
            return
        if not isinstance(value, list):
            problems.add("plugin.json", f"contributes.{key} must be an array")
            return
        seen = set()
        for i, item in enumerate(value):
            where = f"contributes.{key}[{i}]"
            if not isinstance(item, dict):
                problems.add(where, "must be an object")
                continue
            eid = item.get("id")
            if not isinstance(eid, str) or not ENTRY_ID_RE.fullmatch(eid):
                problems.add(where, "bad entry id")
            elif eid in seen:
                problems.add(where, f"duplicate id {eid!r}")
            else:
                seen.add(eid)
            check_text_object(item.get(title_field), f"{where}.{title_field}", problems)
            run = item.get("run")
            if run is not None and run not in RUN_MODES:
                problems.add(f"{where}.run", f"must be one of {sorted(RUN_MODES)}")
            for field in path_fields:
                check_path(item.get(field), f"{where}.{field}", problems, path_set)

    check_named_entries("colorSchemes", "name", ["file"])
    check_named_entries("extraKeys", "name", ["file"])
    check_named_entries("infoRows", "label", ["script"], script_paths)
    check_named_entries("backgroundTasks", "title", ["script"], script_paths)

    for key in ("terminalActions", "environmentActions"):
        value = contributes.get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            problems.add("plugin.json", f"contributes.{key} must be an array")
            continue
        seen = set()
        for i, item in enumerate(value):
            where = f"contributes.{key}[{i}]"
            if not isinstance(item, dict):
                problems.add(where, "must be an object")
                continue
            eid = item.get("id")
            if not isinstance(eid, str) or not ENTRY_ID_RE.fullmatch(eid):
                problems.add(where, "bad entry id")
            elif eid in seen:
                problems.add(where, f"duplicate id {eid!r}")
            else:
                seen.add(eid)
            check_text_object(item.get("title"), f"{where}.title", problems)
            run = item.get("run")
            if run is not None and run not in RUN_MODES:
                problems.add(f"{where}.run", f"must be one of {sorted(RUN_MODES)}")
            script = item.get("script")
            panel = item.get("panel")
            if (script is None) == (panel is None):
                problems.add(where, "exactly one of script or panel is required")
            if script is not None:
                check_path(script, f"{where}.script", problems, script_paths)
            if panel is not None:
                if not isinstance(panel, str):
                    problems.add(f"{where}.panel", "must be a panel id string")
                elif panel not in panel_ids:
                    problems.add(f"{where}.panel", f"unknown panel {panel!r}")

    runtimes = contributes.get("runtimes")
    if runtimes is not None:
        if not isinstance(runtimes, list):
            problems.add("plugin.json", "contributes.runtimes must be an array")
        else:
            seen = set()
            for i, item in enumerate(runtimes):
                where = f"contributes.runtimes[{i}]"
                if not isinstance(item, dict):
                    problems.add(where, "must be an object")
                    continue
                rid = item.get("id")
                if not isinstance(rid, str) or not ENTRY_ID_RE.fullmatch(rid):
                    problems.add(where, "bad entry id")
                elif rid in seen:
                    problems.add(where, f"duplicate id {rid!r}")
                else:
                    seen.add(rid)
                check_text_object(item.get("name"), f"{where}.name", problems)
                for field in ("create", "start", "stop", "status"):
                    check_path(item.get(field), f"{where}.{field}", problems, script_paths)

    tasks = contributes.get("backgroundTasks")
    if tasks is not None:
        if not isinstance(tasks, list):
            problems.add("plugin.json", "contributes.backgroundTasks must be an array")
        else:
            for i, item in enumerate(tasks):
                where = f"contributes.backgroundTasks[{i}]"
                if not isinstance(item, dict):
                    problems.add(where, "must be an object")
                    continue
                every = item.get("everyMinutes")
                if not is_int(every) or every < 15:
                    problems.add(f"{where}.everyMinutes", "must be an integer >= 15")

    return referenced, script_paths


def check_color_scheme(data, path, problems):
    if not isinstance(data, dict):
        problems.add(path, "color scheme must be a JSON object")
        return
    for field in ("foreground", "background"):
        value = data.get(field)
        if not isinstance(value, str) or not HEX_COLOR_RE.match(value):
            problems.add(path, f"{field} must be a #RRGGBB or #AARRGGBB color")
    cursor = data.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not HEX_COLOR_RE.match(cursor)):
        problems.add(path, "cursor must be a #RRGGBB or #AARRGGBB color")
    ansi = data.get("ansi")
    if not isinstance(ansi, list) or len(ansi) != 16:
        problems.add(path, "ansi must be an array of exactly 16 colors")
    else:
        for i, color in enumerate(ansi):
            if not isinstance(color, str) or not HEX_COLOR_RE.match(color):
                problems.add(path, f"ansi[{i}] must be a #RRGGBB or #AARRGGBB color")
                break


def check_extra_keys(data, path, problems):
    rows = data.get("rows") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        problems.add(path, "extra-keys file must be a rows array or {\"rows\": [...]}")
        return
    if len(rows) > 5:
        problems.add(path, "extra-keys layout allows at most 5 rows")
    for i, row in enumerate(rows):
        if not isinstance(row, list):
            problems.add(path, f"row {i} must be an array")
            continue
        if len(row) > 14:
            problems.add(path, f"row {i} has more than 14 keys")
        for j, key in enumerate(row):
            if not isinstance(key, str) or not key.strip() or len(key) > 64 or any(ord(c) < 32 for c in key):
                problems.add(path, f"row {i} key {j} must be a non-empty string <= 64 chars without control characters")
                break


def check_panel_schema(data, path, problems):
    if not isinstance(data, dict):
        problems.add(path, "panel schema must be a JSON object")
        return
    kind = data.get("kind")
    if kind not in ("form", "list"):
        problems.add(path, "kind must be \"form\" or \"list\"")
        return
    for opt in ("submit", "confirm"):
        if opt in data:
            check_text_object(data[opt], f"{path} {opt}", problems)
    fields = data.get("fields")
    if kind == "form":
        if not isinstance(fields, list) or not fields:
            problems.add(path, "a form panel needs at least one field")
            return
    if fields is None:
        return
    if not isinstance(fields, list):
        problems.add(path, "fields must be an array")
        return
    seen_keys = set()
    for i, field in enumerate(fields):
        where = f"{path} fields[{i}]"
        if not isinstance(field, dict):
            problems.add(where, "must be an object")
            continue
        key = field.get("key")
        if not isinstance(key, str) or not FIELD_KEY_RE.fullmatch(key):
            problems.add(where, "key must be 1-64 chars of letters, digits, - or _")
        elif key in seen_keys:
            problems.add(where, f"duplicate field key {key!r}")
        else:
            seen_keys.add(key)
        check_text_object(field.get("label"), f"{where}.label", problems)
        ftype = field.get("type", "text")
        if ftype not in ("text", "toggle", "choice"):
            problems.add(where, f"unknown field type {ftype!r}")
            continue
        if ftype == "choice":
            options = field.get("options")
            # options may be omitted: panel.load then supplies them.
            if options is not None:
                if not isinstance(options, list):
                    problems.add(where, "options must be an array")
                    continue
                for j, option in enumerate(options):
                    ow = f"{where}.options[{j}]"
                    if not isinstance(option, dict):
                        problems.add(ow, "must be an object")
                        continue
                    value = option.get("value")
                    if not isinstance(value, str) or not value:
                        problems.add(ow, "value must be a non-empty string")
                    check_text_object(option.get("label"), f"{ow}.label", problems)


def check_data_files(root, manifest, problems):
    """Validate files the manifest points at plus every JSON data file in the package."""
    contributes = manifest.get("contributes") or {}

    def entries(key):
        value = contributes.get(key)
        return value if isinstance(value, list) else []

    for item in entries("colorSchemes"):
        file = item.get("file") if isinstance(item, dict) else None
        if isinstance(file, str):
            path = os.path.join(root, file.replace("/", os.sep))
            data = read_json_file(path, problems)
            if data is not None:
                check_color_scheme(data, file, problems)
    for item in entries("extraKeys"):
        file = item.get("file") if isinstance(item, dict) else None
        if isinstance(file, str):
            path = os.path.join(root, file.replace("/", os.sep))
            data = read_json_file(path, problems)
            if data is not None:
                check_extra_keys(data, file, problems)
    for item in entries("panels"):
        schema = item.get("schema") if isinstance(item, dict) else None
        if isinstance(schema, str):
            path = os.path.join(root, schema.replace("/", os.sep))
            data = read_json_file(path, problems)
            if data is not None:
                check_panel_schema(data, schema, problems)

    # Every other .json file must at least parse; plugin-private data files
    # (mirror lists etc.) get a generic shape check by the plugin itself.
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(".json"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if rel == "plugin.json":
                continue
            data = read_json_file(os.path.join(dirpath, name), problems)
            if data is None:
                continue


def check_scripts(root, referenced, problems):
    """Lint scripts: LF endings, `sh -n`, and a grep for common bash-only constructs."""
    candidates = set()
    for rel in referenced:
        path = os.path.join(root, rel.replace("/", os.sep))
        if os.path.isfile(path):
            candidates.add(rel)
    # Any *.sh in the package is a script even if unreferenced (a mistake either way,
    # but the package rules already require referenced files to exist).
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if name.endswith(".sh"):
                candidates.add(os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/"))

    for rel in sorted(candidates):
        path = os.path.join(root, rel.replace("/", os.sep))
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        if b"\r\n" in raw or b"\r" in raw:
            problems.add(rel, "script must use LF line endings, found CR")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            problems.add(rel, "script is not valid UTF-8")
            continue
        for pattern, label in BASH_PATTERNS:
            for lineno, line in enumerate(text.splitlines(), 1):
                # Skip comment lines: patterns inside comments are not code.
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                if pattern.search(line):
                    problems.add(rel, f"line {lineno}: possible bash-only syntax ({label})")
                    break
        try:
            proc = subprocess.run(
                ["sh", "-n", path],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except FileNotFoundError:
            problems.add(rel, "cannot run sh -n (no sh on PATH)")
            continue
        if proc.returncode != 0:
            problems.add(rel, f"sh -n failed: {proc.stderr.strip()}")


def check_package_rules(root, problems):
    """doc/plugins.md package rules applied to the directory that pack.py archives."""
    count = 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            path = os.path.join(dirpath, name)
            if os.path.islink(path):
                problems.add(os.path.relpath(path, root), "symbolic links are not allowed")
                continue
            count += 1
            size = os.path.getsize(path)
            total += size
            if size > MAX_FILE_SIZE:
                problems.add(os.path.relpath(path, root), "file exceeds 20 MiB")
    if count > MAX_ENTRIES:
        problems.add(root, f"{count} entries exceeds the {MAX_ENTRIES} limit")
    if total > MAX_TOTAL_SIZE:
        problems.add(root, f"unpacked size {total} exceeds the 50 MiB limit")


def check_plugin_dir(plugin_dir):
    problems = Problems()
    root = os.path.abspath(plugin_dir)
    if not os.path.isdir(root):
        problems.add(plugin_dir, "not a directory")
        return problems

    manifest_path = os.path.join(root, "plugin.json")
    manifest = read_json_file(manifest_path, problems)
    referenced = set()
    script_paths = set()
    plugin_id = None
    if manifest is not None:
        referenced, script_paths = check_manifest(manifest, root, problems)
        plugin_id = manifest.get("id") if isinstance(manifest, dict) else None
        check_data_files(root, manifest, problems)

    # Directory name must equal plugin.json id.
    if plugin_id and os.path.basename(root) != plugin_id:
        problems.add("plugin.json", f"id {plugin_id!r} does not match directory name {os.path.basename(root)!r}")

    # Referenced files must exist inside the plugin directory.
    for rel in sorted(referenced | script_paths):
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            problems.add("plugin.json", f"referenced file missing: {rel}")

    for required in ("README.md", "LICENSE"):
        path = os.path.join(root, required)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            problems.add(root, f"{required} is missing or empty")

    check_scripts(root, script_paths, problems)
    check_package_rules(root, problems)
    return problems


def main(argv):
    if len(argv) != 2:
        print("usage: check.py <plugin-dir>", file=sys.stderr)
        return 2
    problems = check_plugin_dir(argv[1])
    for item in problems.items:
        print(item)
    if problems:
        print(f"{len(problems.items)} problem(s)")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
