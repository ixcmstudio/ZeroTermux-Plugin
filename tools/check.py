#!/usr/bin/env python3
"""Check a plugin directory against the ZeroTermux-Next plugin protocol (schema 2).

Usage: python3 tools/check.py plugins/<plugin-id>

Checks the manifest (plugin.json), referenced files, protocol data files
(color schemes, extra-keys layouts, panel schemas), package rules from
doc/plugins.md, and gives scripts a first-pass lint (LF endings, `sh -n`,
a small set of bash-only constructs). Findings come in three tiers: format
errors (the app rejects the package), intake requirements (repository rules
such as README, LICENSE and script lint) and warnings (the app accepts or
ignores it, but it is probably a mistake). Exit status is 1 when there is a
format error or an intake requirement problem, 0 otherwise; warnings never
change it. Every finding is one line and all are listed, not only the first.

The manifest, data-file and package rules mirror the app's parsers; see
tools/CHECK_PARITY.md for the rule-by-rule correspondence.
"""

import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit
from xml.etree import ElementTree

# Every rule below mirrors the app (ZeroTermux-Next, plugins/data/PluginManifestParser.kt,
# PluginDataFiles.kt, PluginPages.kt, PluginPackages.kt). tools/CHECK_PARITY.md lists the
# rule-by-rule correspondence, the warnings and the intake requirements.
SCHEMA = 2
MAX_ENTRIES = 2000
MAX_FILE_SIZE = 20 * 1024 * 1024
MAX_TOTAL_SIZE = 50 * 1024 * 1024
MAX_JSON_DEPTH = 100
MAX_ICON_CHARS = 64 * 1024
MIN_BACKGROUND_MINUTES = 15
INT_MIN = -(2**31)
INT_MAX = 2**31 - 1

PLUGIN_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,99}")
CONTRIBUTION_ID_RE = re.compile(r"[a-z0-9_-]{1,100}")
TOOL_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
FIELD_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SEMVER_ID = r"(?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)"
SEMVER_RE = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    rf"(?:-{_SEMVER_ID}(?:\.{_SEMVER_ID})*)?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?"
)
# The app only needs a non-blank environments word; others are warned about.
LOCALE_KEY_RE = re.compile(r"[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})*")
OS_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
PACKAGE_MANAGERS = {"apt", "apk", "dnf", "pacman", "zypper", "xbps", "pkg"}
CAPABILITIES = {"network", "modify-files", "background"}
# `modify-environment` gates a protocol request kind; the rest gate host channel calls.
SPECIAL_CAPABILITIES = {
    "modify-environment",
    "notify",
    "clipboard",
    "share",
    "open",
    "pick-file",
    "save-file",
    "vibrate",
}
# The app ignores unknown contributes keys; check.py warns about them to catch typos.
CONTRIBUTE_KEYS = {
    "colorSchemes",
    "extraKeys",
    "extraKeyAdditions",
    "terminalActions",
    "environmentActions",
    "panels",
    "pages",
    "infoRows",
    "runtimes",
    "backgroundTasks",
    "services",
    "mcpTools",
    "hooks",
    "shortcuts",
    "onBoot",
    "secrets",
    "terminalStatus",
}
HOOK_EVENTS = {
    "environment.created",
    "environment.beforeStart",
    "environment.started",
    "environment.beforeStop",
    "session.opened",
}
RUN_MODES = {"background", "session"}
TERMINAL_ACTION_KINDS = {"action", "toggle"}
MCP_PERMISSIONS = {"read", "operate", "delete"}
ICON_NAMES = {
    "add", "ai", "back", "build", "check", "chevron", "close", "cloud-download",
    "cloud-upload", "copy", "database", "delete", "edit", "expand-more", "export",
    "file-import", "forum", "history", "info", "key", "keyboard", "keyboard-hide",
    "layers", "monitor", "more-vert", "open-in-new", "palette", "paste", "play",
    "plugins", "search", "security-key", "server", "settings", "shield", "speed",
    "stop", "tab-outline", "terminal", "theme-dark", "theme-light", "theme-system",
    "verified", "visibility", "visibility-off",
}  # fmt: skip
MAX_KEY_ROWS = 5
MAX_KEYS_PER_ROW = 14
MAX_KEY_LABEL = 64
ANSI_COLOR_COUNT = 16
# The app also accepts a color without the leading '#'; that is only warned about.
HEX_COLOR_RE = re.compile(r"#?(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})")
# Constructs POSIX sh does not have; `sh -n` cannot see them, so grep for them.
BASH_PATTERNS = [
    (re.compile(r"\[\[[ \t]"), "[[ ... ]] test"),
    (re.compile(r"\bfunction\s+[A-Za-z_]"), "function keyword"),
    (re.compile(r"\b(local|declare|typeset|let|select|coproc)\s"), "bash builtin"),
    (re.compile(r"\(\("), "(( arithmetic"),
    (re.compile(r"\bsource\s"), "source builtin (use . instead)"),
]


class Problems:
    """Findings in three groups.

    errors:   format rules; the app rejects the package for these. Parity tests compare
              only this group.
    intake:   repository intake requirements the app does not check (README, LICENSE,
              directory name, script lint, parseable data files). They fail the run.
    warnings: the app accepts or ignores these, but they are very likely mistakes. They
              are printed and never change the exit status.
    """

    WARNING_NOTE = "the app accepts or ignores this, but it is probably a mistake"

    def __init__(self):
        self.errors = []
        self.intake_items = []
        self.warnings = []

    @staticmethod
    def _push(target, where, message):
        item = f"{where}: {message}"
        # Data files are read twice (as referenced files and in the generic JSON sweep).
        if item not in target:
            target.append(item)

    def add(self, where, message):
        self._push(self.errors, where, message)

    def intake(self, where, message):
        self._push(self.intake_items, where, message)

    def warn(self, where, message):
        self._push(self.warnings, where, message)

    @property
    def items(self):
        """Everything that fails the run: format errors, then intake requirements."""
        return self.errors + [f"intake requirement: {i}" for i in self.intake_items]

    def extend(self, other):
        self.errors.extend(other.errors)
        self.intake_items.extend(other.intake_items)
        self.warnings.extend(other.warnings)

    def __bool__(self):
        return bool(self.errors or self.intake_items)


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def is_int32(value):
    return is_int(value) and INT_MIN <= value <= INT_MAX


def is_number(value):
    """A finite JSON number; bool is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value == value and value not in (float("inf"), float("-inf"))


def present(obj, key):
    """The app treats an explicit JSON null like an absent key."""
    return key in obj and obj[key] is not None


def utf16_length(text):
    """The app measures lengths in UTF-16 units (Kotlin String.length)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def is_iso_control(ch):
    code = ord(ch)
    return code <= 0x1F or 0x7F <= code <= 0x9F


def is_https_url(value):
    if re.search(r"[\s<>\"{}|\\^`]", value):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme.lower() == "https" and bool(parts.hostname)
    except ValueError:
        return False


def exceeds_json_depth(text, max_depth=MAX_JSON_DEPTH):
    """Mirror of the app's exceedsJsonDepth: brackets inside strings do not count."""
    depth = 0
    in_string = False
    escaped = False
    for c in text:
        if in_string:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c in "{[":
            depth += 1
            if depth > max_depth:
                return True
        elif c in "}]":
            depth -= 1
    return False


def check_path(value, where, problems, seen_paths=None):
    """A plugin-relative path: no absolute path, dot segments, empty segments or backslash."""
    if not isinstance(value, str) or not value.strip():
        problems.add(where, "path must be a non-empty string")
        return None
    if value.startswith("/"):
        problems.add(where, f"absolute path not allowed: {value!r}")
        return None
    if re.match(r"^[A-Za-z]:", value):
        problems.warn(where, f"{value!r} looks like a drive path; {Problems.WARNING_NOTE}")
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
    """A localized text object: every value a string, `en` (any letter case) non-blank.

    A tag that is not BCP 47 shaped or an empty translation is only warned about.
    """
    if not isinstance(value, dict):
        problems.add(where, "must be a text object")
        return None
    if required:
        en = next((v for k, v in value.items() if k.lower() == "en"), None)
        if not isinstance(en, str) or not en.strip():
            problems.add(where, "text object requires a non-empty 'en'")
    for key, text in value.items():
        if not key.strip():
            problems.add(where, "language tag must not be blank")
        elif not LOCALE_KEY_RE.fullmatch(key):
            problems.warn(where, f"language tag {key!r} is not a BCP 47 tag; {Problems.WARNING_NOTE}")
        if not isinstance(text, str):
            problems.add(where, f"text for language {key!r} must be a string")
        elif not text.strip() and key.lower() != "en":
            problems.warn(where, f"empty text for language {key!r}; {Problems.WARNING_NOTE}")
    return value


def read_json_text(text, label, problems, report=None):
    report = report or problems.add
    if exceeds_json_depth(text):
        report(label, f"JSON nested deeper than {MAX_JSON_DEPTH} levels")
        return None
    try:
        return json.loads(text)
    except (json.JSONDecodeError, RecursionError) as e:
        report(label, f"invalid JSON: {e}")
        return None


def read_json_file(path, problems, label=None, report=None):
    label = label or path
    report = report or problems.add
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        report(label, f"cannot read: {e}")
        return None
    return read_json_text(text, label, problems, report)


ICON_PATH_RE = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9.,+\-eE\s]+")


def check_icon(full_path, rel, problems):
    check_icon_file(full_path, rel, _Warner(problems))


class _Warner:
    """Routes check_icon findings to warnings, each with the standard note."""

    def __init__(self, problems):
        self.problems = problems

    def warn(self, where, message):
        self.problems.warn(where, f"{message}; {Problems.WARNING_NOTE}")


def check_icon_file(full_path, rel, problems):
    """The plugin icon: a 24x24 SVG of paths only. The app tints it with the theme color, so
    colors, styles, scripts, links and other elements are refused. The app only logs a bad
    icon and falls back to an avatar; this tool reports it so authors notice."""
    with open(full_path, encoding="utf-8") as handle:
        text = handle.read()
    if not text.strip():
        problems.warn(rel, "icon SVG is empty")
        return
    if len(text) > MAX_ICON_CHARS:
        problems.warn(rel, f"icon SVG exceeds {MAX_ICON_CHARS} characters")
        return
    if re.search(r"<!DOCTYPE|<!ENTITY", text, re.I):
        problems.warn(rel, "icon DTD and entity declarations are not allowed")
        return
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as e:
        problems.warn(rel, f"icon is not valid XML: {e}")
        return

    def local(tag):
        return tag.rsplit("}", 1)[-1]

    def namespace_ok(tag):
        return not tag.startswith("{") or tag.startswith("{http://www.w3.org/2000/svg}")

    if local(root.tag) != "svg" or not namespace_ok(root.tag):
        problems.warn(rel, "icon root element must be <svg>")
        return
    for name, value in root.attrib.items():
        if name != "viewBox":
            problems.warn(rel, f"icon: unsupported attribute {name!r} on <svg>")
        elif " ".join(value.split()) != "0 0 24 24":
            problems.warn(rel, 'icon viewBox must be "0 0 24 24"')
    if root.text and root.text.strip():
        problems.warn(rel, "icon: unexpected text content in <svg>")
    paths = 0
    for child in root:
        if local(child.tag) != "path" or not namespace_ok(child.tag):
            problems.warn(rel, f"icon: unsupported element <{local(child.tag)}>")
            continue
        paths += 1
        if len(child) or (child.text and child.text.strip()):
            problems.warn(rel, "icon: <path> must be empty")
        if child.tail and child.tail.strip():
            problems.warn(rel, "icon: unexpected text content in <svg>")
        for name, value in child.attrib.items():
            if name == "fill-rule":
                if value.strip() not in ("evenodd", "nonzero"):
                    problems.warn(rel, f"icon: unsupported fill-rule {value!r}")
            elif name != "d":
                problems.warn(rel, f"icon: unsupported attribute {name!r} on <path>")
        d = child.attrib.get("d", "").strip()
        if not d:
            problems.warn(rel, "icon: <path> is missing a non-empty 'd' attribute")
        elif not ICON_PATH_RE.fullmatch(d) or d[0] not in "Mm":
            problems.warn(rel, "icon: invalid path syntax in <path>")
    if paths == 0:
        problems.warn(rel, "icon: <svg> must contain at least one <path>")


# ---- manifest readers: each mirrors one read* helper of the app's parser -------------


def read_string(parent, key, where, problems):
    if not present(parent, key):
        problems.add(where, "missing")
        return None
    if not isinstance(parent[key], str):
        problems.add(where, "must be a string")
        return None
    return parent[key]


def read_optional_string(parent, key, where, problems):
    if not present(parent, key):
        return None
    if not isinstance(parent[key], str):
        problems.add(where, "must be a string")
        return None
    return parent[key]


def read_int(parent, key, where, problems):
    if not present(parent, key):
        problems.add(where, "missing")
        return None
    if not is_int32(parent[key]):
        problems.add(where, "must be an integer")
        return None
    return parent[key]


def read_text(parent, key, where, problems):
    if not present(parent, key):
        problems.add(where, "missing")
        return
    check_text_object(parent[key], where, problems)


def read_optional_text(parent, key, where, problems):
    if present(parent, key):
        read_text(parent, key, where, problems)


def read_path(parent, key, where, problems, collect):
    value = read_string(parent, key, where, problems)
    if value is None:
        return None
    return check_path(value, where, problems, collect)


def read_optional_path(parent, key, where, problems, collect):
    value = read_optional_string(parent, key, where, problems)
    if value is None:
        return None
    return check_path(value, where, problems, collect)


def read_run_mode(parent, where, problems):
    if not present(parent, "run"):
        return
    value = parent["run"]
    if not isinstance(value, str):
        problems.add(f"{where}.run", "must be a string")
    elif value not in RUN_MODES:
        problems.add(f"{where}.run", f"must be one of {sorted(RUN_MODES)}")


def read_icon_name(parent, where, problems):
    if not present(parent, "icon"):
        return None
    value = parent["icon"]
    if not isinstance(value, str):
        problems.add(f"{where}.icon", "must be a string")
        return None
    if value not in ICON_NAMES:
        problems.add(f"{where}.icon", f"unknown icon {value!r}")
        return None
    return value


def read_array(parent, key, where, problems):
    if not present(parent, key):
        return None
    if not isinstance(parent[key], list):
        problems.add(where, "must be an array")
        return None
    return parent[key]


def read_item(array, index, where, problems):
    item = array[index]
    if not isinstance(item, dict):
        problems.add(where, "must be an object")
        return None
    return item


def read_contribution_id(item, where, seen, problems):
    value = read_string(item, "id", f"{where}.id", problems)
    if value is None:
        return ""
    if not CONTRIBUTION_ID_RE.fullmatch(value):
        problems.add(f"{where}.id", "bad entry id (1-100 chars of [a-z0-9_-])")
    elif value in seen:
        problems.add(f"{where}.id", f"duplicate id {value!r}")
    else:
        seen.add(value)
    return value


def is_appended_key_text(text):
    return bool(text.strip()) and utf16_length(text) <= MAX_KEY_LABEL and not any(is_iso_control(c) for c in text)


def read_schema(manifest, problems):
    if not present(manifest, "schema"):
        problems.add("plugin.json", "schema is missing")
    elif not is_int(manifest["schema"]):
        problems.add("plugin.json", "schema must be an integer")
    elif manifest["schema"] != SCHEMA:
        problems.add("plugin.json", f"schema must be {SCHEMA}")


def read_environments(manifest, problems):
    value = read_array(manifest, "environments", "plugin.json environments", problems)
    if value is None:
        return
    for i, env in enumerate(value):
        where = f"plugin.json environments[{i}]"
        if not isinstance(env, str):
            problems.add(where, "must be a string")
        elif not env.strip():
            problems.add(where, "must not be blank")
        elif not OS_ID_RE.fullmatch(env.strip()):
            problems.warn(where, f"{env!r} is not an os-release id; {Problems.WARNING_NOTE}")


def read_capabilities(manifest, problems):
    value = read_array(manifest, "capabilities", "plugin.json capabilities", problems)
    if value is None:
        return
    for i, cap in enumerate(value):
        where = f"plugin.json capabilities[{i}]"
        if not isinstance(cap, str):
            problems.add(where, "must be a string")
        elif cap not in CAPABILITIES and cap not in SPECIAL_CAPABILITIES:
            problems.add(where, f"unknown capability {cap!r}")


def read_requires(manifest, problems):
    if not present(manifest, "requires"):
        return
    requires = manifest["requires"]
    if not isinstance(requires, dict):
        problems.add("plugin.json requires", "must be an object")
        return
    if present(requires, "root") and not isinstance(requires["root"], bool):
        problems.add("plugin.json requires.root", "must be a boolean")
    commands = read_array(requires, "commands", "plugin.json requires.commands", problems)
    for i, cmd in enumerate(commands or []):
        where = f"plugin.json requires.commands[{i}]"
        if not isinstance(cmd, dict):
            problems.add(where, "must be an object")
            continue
        name = read_string(cmd, "name", f"{where}.name", problems)
        if name is not None and not name.strip():
            problems.add(f"{where}.name", "must not be blank")
        if not present(cmd, "packages"):
            problems.add(f"{where}.packages", "missing")
            continue
        packages = cmd["packages"]
        if not isinstance(packages, dict):
            problems.add(f"{where}.packages", "must be an object")
            continue
        if not packages:
            problems.warn(f"{where}.packages", f"is empty; {Problems.WARNING_NOTE}")
        for pm, pkg in packages.items():
            if pm not in PACKAGE_MANAGERS:
                problems.add(f"{where}.packages.{pm}", f"unknown package manager {pm!r}")
            elif not isinstance(pkg, str):
                problems.add(f"{where}.packages.{pm}", "must be a string")
            elif not pkg.strip():
                problems.add(f"{where}.packages.{pm}", "package name must not be blank")


def read_dependencies(manifest, self_id, problems):
    value = read_array(manifest, "dependencies", "plugin.json dependencies", problems)
    if value is None:
        return
    seen = set()
    for i, _ in enumerate(value):
        where = f"dependencies[{i}]"
        item = read_item(value, i, where, problems)
        if item is None:
            continue
        dep_id = read_string(item, "id", f"{where}.id", problems)
        if dep_id is not None:
            if not (PLUGIN_ID_RE.fullmatch(dep_id) and "." in dep_id) or dep_id == self_id:
                problems.add(f"{where}.id", "bad dependency id (must be a plugin id other than this plugin)")
            elif dep_id in seen:
                problems.add(f"{where}.id", f"duplicate id {dep_id!r}")
            else:
                seen.add(dep_id)
        min_version = read_string(item, "minVersion", f"{where}.minVersion", problems)
        if min_version is not None and not SEMVER_RE.fullmatch(min_version):
            problems.add(f"{where}.minVersion", "minVersion must be semantic versioning")


def read_exports(manifest, script_paths, problems):
    value = read_array(manifest, "exports", "plugin.json exports", problems)
    if value is None:
        return
    seen = set()
    for i, _ in enumerate(value):
        where = f"exports[{i}]"
        item = read_item(value, i, where, problems)
        if item is None:
            continue
        read_contribution_id(item, where, seen, problems)
        read_path(item, "script", f"{where}.script", problems, script_paths)


def check_manifest(manifest, root, problems):
    """plugin.json rules for schema 2; also collects referenced package paths.

    Returns (data_paths, script_paths): paths referenced by file/schema fields
    versus paths referenced by script fields. Like the app's parser it keeps going
    after the first problem so one run reports everything.
    """
    if not isinstance(manifest, dict):
        problems.add("plugin.json", "must be a JSON object")
        return set(), set()

    read_schema(manifest, problems)

    plugin_id = read_string(manifest, "id", "plugin.json id", problems)
    if plugin_id is not None and not (PLUGIN_ID_RE.fullmatch(plugin_id) and "." in plugin_id):
        problems.add("plugin.json id", "id must be 3-100 chars of [a-z0-9._-] starting alphanumeric and contain a dot")
    version = read_string(manifest, "version", "plugin.json version", problems)
    if version is not None and not SEMVER_RE.fullmatch(version):
        problems.add("plugin.json version", "version must be semantic versioning")
    min_app = read_int(manifest, "minAppVersion", "plugin.json minAppVersion", problems)
    # The app accepts any integer; a version below 1 can never be right.
    if min_app is not None and min_app < 1:
        problems.warn("plugin.json minAppVersion", f"minAppVersion {min_app} is below 1; {Problems.WARNING_NOTE}")

    for field in ("name", "summary", "description"):
        read_text(manifest, field, f"plugin.json {field}", problems)
    for field in ("developer", "license"):
        value = read_string(manifest, field, f"plugin.json {field}", problems)
        if value is not None and not value.strip():
            problems.add(f"plugin.json {field}", "must be a non-empty string")
    source = read_string(manifest, "source", "plugin.json source", problems)
    if source is not None and not is_https_url(source):
        problems.add("plugin.json source", "source must be a full https URL")
    feedback = read_optional_string(manifest, "feedback", "plugin.json feedback", problems)
    if feedback is not None and not is_https_url(feedback):
        problems.add("plugin.json feedback", "feedback must be a full https URL")

    referenced = set()
    script_paths = set()
    # The app installs a plugin whose icon is missing or invalid and shows an initial instead.
    icon_path = read_optional_path(manifest, "icon", "plugin.json icon", problems, None)
    if icon_path:
        if os.path.isfile(os.path.join(root, icon_path)):
            check_icon(os.path.join(root, icon_path), icon_path, problems)
        else:
            problems.warn("plugin.json icon", f"icon file missing: {icon_path}; {Problems.WARNING_NOTE}")

    contributes = check_contributions(manifest, referenced, script_paths, problems)
    ui_target_ids = contributes["ui_target_ids"]
    settings = read_optional_string(manifest, "settings", "plugin.json settings", problems)
    if settings is not None and settings not in ui_target_ids:
        problems.add("plugin.json settings", f"settings {settings!r} does not name a contributed panel or page")

    read_environments(manifest, problems)
    read_capabilities(manifest, problems)
    read_dependencies(manifest, plugin_id, problems)
    read_exports(manifest, script_paths, problems)
    read_requires(manifest, problems)
    return referenced, script_paths


def check_contributions(manifest, referenced, script_paths, problems):
    """Returns {"ui_target_ids": set} for the cross references the caller still has to check."""
    empty = {"ui_target_ids": set()}
    if not present(manifest, "contributes"):
        return empty
    contributes = manifest["contributes"]
    if not isinstance(contributes, dict):
        problems.add("contributes", "must be an object")
        return empty
    for key in contributes:
        if key not in CONTRIBUTE_KEYS:
            problems.warn("plugin.json", f"unknown contributes key {key!r}; {Problems.WARNING_NOTE}")

    def array(key):
        return read_array(contributes, key, f"contributes.{key}", problems)

    def each(key):
        """Yield (where, item, index) for every object entry of contributes.<key>."""
        entries = array(key)
        for i in range(len(entries or [])):
            where = f"contributes.{key}[{i}]"
            item = read_item(entries, i, where, problems)
            if item is not None:
                yield where, item

    # panels, then pages (page ids may not repeat a panel id), then everything that
    # references them, in the same order as the app's readContributions.
    panel_ids = set()
    seen = set()
    for where, item in each("panels"):
        pid = read_contribution_id(item, where, seen, problems)
        if pid:
            panel_ids.add(pid)
        read_text(item, "title", f"{where}.title", problems)
        read_path(item, "schema", f"{where}.schema", problems, referenced)
        read_path(item, "script", f"{where}.script", problems, script_paths)
        read_run_mode(item, where, problems)
        read_optional_text(item, "info", f"{where}.info", problems)

    page_ids = set()
    seen = set()
    for where, item in each("pages"):
        pid = read_contribution_id(item, where, seen, problems)
        if pid and pid in panel_ids:
            problems.add(f"{where}.id", f"duplicate id {pid!r}")
        if pid:
            page_ids.add(pid)
        read_text(item, "title", f"{where}.title", problems)
        read_path(item, "file", f"{where}.file", problems, referenced)
        read_path(item, "script", f"{where}.script", problems, script_paths)
        read_run_mode(item, where, problems)
        read_optional_text(item, "info", f"{where}.info", problems)

    ui_target_ids = panel_ids | page_ids

    terminal_ids = read_terminal_actions(each, ui_target_ids, script_paths, problems)
    environment_ids = read_environment_actions(each, ui_target_ids, script_paths, problems)
    shortcut_targets = ui_target_ids | terminal_ids | environment_ids

    for key in ("colorSchemes", "extraKeys"):
        seen = set()
        for where, item in each(key):
            read_contribution_id(item, where, seen, problems)
            read_text(item, "name", f"{where}.name", problems)
            read_optional_path(item, "file", f"{where}.file", problems, referenced)
            read_optional_path(item, "script", f"{where}.script", problems, script_paths)
            if present(item, "file") == present(item, "script"):
                problems.add(where, "exactly one of file or script is required")

    seen = set()
    for where, item in each("extraKeyAdditions"):
        read_contribution_id(item, where, seen, problems)
        read_text(item, "name", f"{where}.name", problems)
        read_extra_key_specs(item, f"{where}.keys", ui_target_ids, script_paths, problems)

    seen = set()
    for where, item in each("infoRows"):
        read_contribution_id(item, where, seen, problems)
        read_text(item, "label", f"{where}.label", problems)
        read_path(item, "script", f"{where}.script", problems, script_paths)

    seen = set()
    for where, item in each("runtimes"):
        read_contribution_id(item, where, seen, problems)
        read_text(item, "name", f"{where}.name", problems)
        for field in ("create", "start", "stop", "status"):
            read_path(item, field, f"{where}.{field}", problems, script_paths)

    seen = set()
    for where, item in each("backgroundTasks"):
        every = read_int(item, "everyMinutes", f"{where}.everyMinutes", problems)
        if every is not None and every < MIN_BACKGROUND_MINUTES:
            problems.add(f"{where}.everyMinutes", f"must be an integer >= {MIN_BACKGROUND_MINUTES}")
        read_contribution_id(item, where, seen, problems)
        read_text(item, "title", f"{where}.title", problems)
        read_path(item, "script", f"{where}.script", problems, script_paths)

    seen = set()
    for where, item in each("services"):
        read_contribution_id(item, where, seen, problems)
        read_text(item, "name", f"{where}.name", problems)
        read_path(item, "script", f"{where}.script", problems, script_paths)

    seen = set()
    for where, item in each("mcpTools"):
        name = read_string(item, "name", f"{where}.name", problems)
        if name is not None and not TOOL_NAME_RE.fullmatch(name):
            problems.add(f"{where}.name", "tool name must be 1-64 chars of [A-Za-z0-9_-]")
        read_contribution_id(item, where, seen, problems)
        read_text(item, "description", f"{where}.description", problems)
        if not present(item, "inputSchema"):
            problems.add(f"{where}.inputSchema", "missing")
        elif not isinstance(item["inputSchema"], dict):
            problems.add(f"{where}.inputSchema", "must be an object")
        read_path(item, "script", f"{where}.script", problems, script_paths)
        permission = read_string(item, "permission", f"{where}.permission", problems)
        if permission is not None and permission not in MCP_PERMISSIONS:
            problems.add(f"{where}.permission", f"must be one of {sorted(MCP_PERMISSIONS)}")

    if present(contributes, "hooks"):
        hooks = contributes["hooks"]
        if not isinstance(hooks, dict):
            problems.add("contributes.hooks", "must be an object")
        else:
            for event in hooks:
                where = f"contributes.hooks.{event}"
                if event not in HOOK_EVENTS:
                    problems.add(where, f"unknown hook event {event!r}")
                else:
                    read_path(hooks, event, where, problems, script_paths)

    seen = set()
    for where, item in each("shortcuts"):
        read_contribution_id(item, where, seen, problems)
        read_text(item, "title", f"{where}.title", problems)
        target = read_string(item, "target", f"{where}.target", problems)
        if target is not None and target not in shortcut_targets:
            problems.add(f"{where}.target", f"unknown panel, page or action {target!r}")
        read_icon_name(item, where, problems)

    seen = set()
    for where, item in each("onBoot"):
        read_contribution_id(item, where, seen, problems)
        read_optional_text(item, "title", f"{where}.title", problems)
        read_path(item, "script", f"{where}.script", problems, script_paths)

    seen = set()
    for where, item in each("secrets"):
        name = read_string(item, "name", f"{where}.name", problems)
        if name:
            if not CONTRIBUTION_ID_RE.fullmatch(name):
                problems.add(f"{where}.name", "secret name must be 1-100 chars of [a-z0-9_-]")
            elif name in seen:
                problems.add(f"{where}.name", f"duplicate id {name!r}")
            else:
                seen.add(name)
        read_text(item, "description", f"{where}.description", problems)

    if present(contributes, "terminalStatus"):
        status = contributes["terminalStatus"]
        if not isinstance(status, dict):
            problems.add("contributes.terminalStatus", "must be an object")
        else:
            read_path(status, "script", "contributes.terminalStatus.script", problems, script_paths)

    return {"ui_target_ids": ui_target_ids}


def read_action_target(item, where, ui_target_ids, script_paths, problems):
    script = read_optional_path(item, "script", f"{where}.script", problems, script_paths)
    panel = read_optional_string(item, "panel", f"{where}.panel", problems)
    if script is None and panel is None:
        problems.add(where, "exactly one of script or panel is required")
    if script is not None and panel is not None:
        problems.add(where, "exactly one of script or panel is required, not both")
    if panel is not None and panel not in ui_target_ids:
        problems.add(f"{where}.panel", f"unknown panel or page {panel!r}")
    return script


def read_terminal_actions(each, ui_target_ids, script_paths, problems):
    ids = set()
    seen = set()
    for where, item in each("terminalActions"):
        script = read_action_target(item, where, ui_target_ids, script_paths, problems)
        kind = None
        if present(item, "kind"):
            if not isinstance(item["kind"], str):
                problems.add(f"{where}.kind", "must be a string")
            elif item["kind"] not in TERMINAL_ACTION_KINDS:
                problems.add(f"{where}.kind", f"must be one of {sorted(TERMINAL_ACTION_KINDS)}")
            else:
                kind = item["kind"]
        if kind == "toggle" and script is None:
            problems.add(where, "a toggle action needs a script")
        tid = read_contribution_id(item, where, seen, problems)
        if tid:
            ids.add(tid)
        read_text(item, "title", f"{where}.title", problems)
        read_run_mode(item, where, problems)
        read_icon_name(item, where, problems)
    return ids


def read_environment_actions(each, ui_target_ids, script_paths, problems):
    ids = set()
    seen = set()
    for where, item in each("environmentActions"):
        read_action_target(item, where, ui_target_ids, script_paths, problems)
        eid = read_contribution_id(item, where, seen, problems)
        if eid:
            ids.add(eid)
        read_text(item, "title", f"{where}.title", problems)
        read_run_mode(item, where, problems)
    return ids


def read_key_display(key, where, problems):
    has_label = present(key, "label")
    if has_label:
        read_text(key, "label", f"{where}.label", problems)
    icon = read_icon_name(key, where, problems)
    if not has_label and icon is None:
        problems.add(where, "an action key needs a label or an icon")


def read_extra_key_specs(item, where, ui_target_ids, script_paths, problems):
    if not present(item, "keys"):
        problems.add(where, "missing")
        return
    keys = item["keys"]
    if not isinstance(keys, list):
        problems.add(where, "must be an array")
        return
    if not keys:
        problems.add(where, "must not be empty")
        return
    for j, key in enumerate(keys):
        key_where = f"{where}[{j}]"
        if not isinstance(key, dict):
            problems.add(key_where, "must be an object")
            continue
        if not present(key, "type"):
            problems.add(f"{key_where}.type", "missing")
            continue
        ktype = key["type"]
        if not isinstance(ktype, str):
            problems.add(f"{key_where}.type", "must be a string")
        elif ktype == "text":
            text = read_string(key, "text", f"{key_where}.text", problems)
            if text is not None and not is_appended_key_text(text.strip()):
                problems.add(
                    f"{key_where}.text",
                    f"must be non-blank, at most {MAX_KEY_LABEL} characters, without control characters",
                )
        elif ktype == "script":
            read_key_display(key, key_where, problems)
            read_path(key, "script", f"{key_where}.script", problems, script_paths)
            read_run_mode(key, key_where, problems)
        elif ktype == "page":
            page = read_string(key, "page", f"{key_where}.page", problems)
            if page is not None and page not in ui_target_ids:
                problems.add(f"{key_where}.page", f"unknown panel or page {page!r}")
            read_key_display(key, key_where, problems)
        else:
            problems.add(f"{key_where}.type", f"unknown key type {ktype!r}")


# ---- data files -----------------------------------------------------------------------


def check_color(value, label, path, problems):
    if not isinstance(value, str) or not HEX_COLOR_RE.fullmatch(value):
        problems.add(path, f"{label} must be a #RRGGBB or #AARRGGBB color")
    elif not value.startswith("#"):
        problems.warn(path, f"{label} {value!r} has no leading '#'; {Problems.WARNING_NOTE}")


def check_color_scheme(data, path, problems):
    if not isinstance(data, dict):
        problems.add(path, "color scheme must be a JSON object")
        return
    for field in ("foreground", "background"):
        check_color(data.get(field), field, path, problems)
    if present(data, "cursor"):
        check_color(data["cursor"], "cursor", path, problems)
    ansi = data.get("ansi")
    if not isinstance(ansi, list) or len(ansi) != ANSI_COLOR_COUNT:
        problems.add(path, f"ansi must be an array of exactly {ANSI_COLOR_COUNT} colors")
    else:
        for i, color in enumerate(ansi):
            check_color(color, f"ansi[{i}]", path, problems)


def check_extra_keys(data, path, problems):
    if isinstance(data, dict):
        rows = data.get("rows")
    else:
        rows = data
    if not isinstance(rows, list):
        problems.add(path, "extra-keys file must be a rows array or {\"rows\": [...]}")
        return
    kept = 0
    for i, row in enumerate(rows):
        if not isinstance(row, list):
            problems.add(path, f"row {i} must be an array")
            continue
        if len(row) > MAX_KEYS_PER_ROW:
            problems.add(path, f"row {i} has more than {MAX_KEYS_PER_ROW} keys")
        for j, key in enumerate(row):
            text = key.strip() if isinstance(key, str) else None
            if (
                text is None
                or not text
                or utf16_length(text) > MAX_KEY_LABEL
                or any(is_iso_control(c) for c in text)
            ):
                problems.add(
                    path,
                    f"row {i} key {j} must be a non-empty string <= {MAX_KEY_LABEL} chars without control characters",
                )
        # The app drops empty rows before counting.
        if row:
            kept += 1
    if kept > MAX_KEY_ROWS:
        problems.add(path, f"extra-keys layout allows at most {MAX_KEY_ROWS} rows")
    if kept == 0:
        problems.add(path, "extra-keys layout needs at least one non-empty row")


def check_panel_schema(data, path, problems):
    if not isinstance(data, dict):
        problems.add(path, "panel schema must be a JSON object")
        return
    kind = data.get("kind")
    if kind not in ("form", "list"):
        problems.add(path, "kind must be \"form\" or \"list\"")
        return
    # The app drops a malformed submit/confirm text silently; warn instead of reject.
    for opt in ("submit", "confirm"):
        if present(data, opt):
            sub = Problems()
            check_text_object(data[opt], f"{path} {opt}", sub)
            if sub.errors:
                problems.warn(f"{path} {opt}", f"is not a valid text object; {Problems.WARNING_NOTE}")
            problems.warnings.extend(w for w in sub.warnings if w not in problems.warnings)
    fields = data.get("fields")
    if kind == "form" and (not isinstance(fields, list) or not fields):
        problems.add(path, "a form panel needs at least one field")
        return
    if fields is None:
        return
    if not isinstance(fields, list):
        problems.warn(path, f"fields is not an array and is ignored; {Problems.WARNING_NOTE}")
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
        elif key.startswith("__"):
            problems.add(where, "keys starting with __ are reserved")
        elif key in seen_keys:
            problems.warn(where, f"duplicate field key {key!r}; {Problems.WARNING_NOTE}")
        else:
            seen_keys.add(key)
        read_text(field, "label", f"{where}.label", problems)
        ftype = field.get("type", "text")
        if ftype not in ("text", "toggle", "choice"):
            problems.add(where, f"unknown field type {ftype!r}")
            continue
        if ftype == "choice":
            options = field.get("options")
            # options may be omitted: panel.load then supplies them.
            if options is None:
                continue
            if not isinstance(options, list):
                problems.warn(where, f"options is not an array and is ignored; {Problems.WARNING_NOTE}")
                continue
            for j, option in enumerate(options):
                ow = f"{where}.options[{j}]"
                if not isinstance(option, dict):
                    problems.add(ow, "must be an object")
                    continue
                value = option.get("value")
                if not isinstance(value, str) or not value.strip():
                    problems.add(ow, "value must be a non-empty string")
                read_text(option, "label", f"{ow}.label", problems)


PAGE_COMPONENT_KEYS = {
    "heading": {"type", "id", "text"},
    "info": {"type", "id", "label", "value"},
    "action": {"type", "id", "title", "icon", "action", "value"},
    "text": {"type", "id", "label", "multiline", "password", "placeholder", "value"},
    "number": {"type", "id", "label", "min", "max", "step", "value"},
    "toggle": {"type", "id", "label", "value"},
    "radio": {"type", "id", "label", "options", "value"},
    "multiselect": {"type", "id", "label", "options", "value"},
    "slider": {"type", "id", "label", "min", "max", "step", "value"},
    "list": {"type", "id", "title", "action"},
    "buttons": {"type", "id", "buttons"},
    "progress": {"type", "id", "label", "value"},
    "empty": {"type", "id", "text"},
}


def reject_unknown_keys(obj, allowed, where, problems):
    extra = set(obj) - allowed
    if extra:
        problems.add(where, f"unknown keys {sorted(extra)}; allowed: {sorted(allowed)}")


def check_page_action(action, where, ui_target_ids, problems, required=True):
    """A page action object; `required` makes an absent value a problem (optional on lists)."""
    if action is None:
        if required:
            problems.add(where, "missing; an action is required here")
        return
    if not isinstance(action, dict):
        problems.add(where, "action must be an object")
        return
    atype = action.get("type")
    if not isinstance(atype, str):
        problems.add(f"{where}.type", "missing or not a string")
    elif atype in ("submit", "back"):
        reject_unknown_keys(action, {"type"}, where, problems)
    elif atype == "page":
        reject_unknown_keys(action, {"type", "page"}, where, problems)
        page = action.get("page")
        if not isinstance(page, str):
            problems.add(f"{where}.page", "missing or not a string; it names a page or panel id")
        elif page not in ui_target_ids:
            problems.add(f"{where}.page", f"unknown panel or page {page!r}")
    elif atype == "confirm":
        reject_unknown_keys(action, {"type", "text", "action"}, where, problems)
        read_text(action, "text", f"{where}.text", problems)
        check_page_action(action.get("action"), f"{where}.action", ui_target_ids, problems)
    else:
        problems.add(f"{where}.type", f"unknown action type {atype!r}")


def check_page_options(comp, where, problems):
    if not present(comp, "options"):
        return
    options = comp["options"]
    if not isinstance(options, list):
        problems.add(f"{where}.options", "must be an array of {\"value\", \"label\"} objects")
        return
    for i, option in enumerate(options):
        ow = f"{where}.options[{i}]"
        if not isinstance(option, dict):
            problems.add(ow, "must be an object with \"value\" and \"label\"")
            continue
        reject_unknown_keys(option, {"value", "label"}, ow, problems)
        value = option.get("value")
        if not isinstance(value, str) or not value.strip():
            problems.add(f"{ow}.value", "must be a non-blank string")
        read_text(option, "label", f"{ow}.label", problems)


def check_page_number(comp, key, where, problems, required=False):
    if not present(comp, key):
        if required:
            problems.add(f"{where}.{key}", "missing; a number is required")
        return None
    if not is_number(comp[key]):
        problems.add(f"{where}.{key}", "must be a finite number")
        return None
    return comp[key]


def check_page_bool(comp, key, where, problems):
    if present(comp, key) and not isinstance(comp[key], bool):
        problems.add(f"{where}.{key}", "must be true or false")
        return None
    return comp.get(key)


def check_page_string(comp, key, where, problems):
    if present(comp, key) and not isinstance(comp[key], str):
        problems.add(f"{where}.{key}", "must be a string")


def check_page_schema(data, path, ui_target_ids, problems):
    if not isinstance(data, dict):
        problems.add(path, "page file must be a JSON object")
        return
    reject_unknown_keys(data, {"components"}, path, problems)
    components = data.get("components")
    if not isinstance(components, list):
        problems.add(path, "components must be an array")
        return
    if not components:
        problems.add(path, "components must be a non-empty array")
        return
    seen_ids = set()
    for i, comp in enumerate(components):
        where = f"{path} components[{i}]"
        if not isinstance(comp, dict):
            problems.add(where, "must be an object")
            continue
        ctype = comp.get("type")
        if not isinstance(ctype, str):
            problems.add(f"{where}.type", "missing or not a string")
            continue
        allowed = PAGE_COMPONENT_KEYS.get(ctype)
        if allowed is None:
            problems.add(f"{where}.type", f"unknown component type {ctype!r}")
            continue
        reject_unknown_keys(comp, allowed, where, problems)
        cid = comp.get("id")
        if not isinstance(cid, str) or not FIELD_KEY_RE.fullmatch(cid):
            problems.add(f"{where}.id", "id must be 1-64 chars of letters, digits, - or _")
            continue
        if cid in seen_ids:
            problems.add(f"{where}.id", f"duplicate component id {cid!r}")
        seen_ids.add(cid)
        check_page_component(ctype, comp, where, ui_target_ids, problems)


def check_page_component(ctype, comp, where, ui_target_ids, problems):
    def text(key, required=True):
        if required or present(comp, key):
            read_text(comp, key, f"{where}.{key}", problems)

    if ctype in ("heading", "empty"):
        text("text")
    elif ctype == "info":
        text("label")
        text("value", False)
    elif ctype == "action":
        text("title")
        text("value", False)
        read_icon_name(comp, where, problems)
        check_page_action(comp.get("action"), f"{where}.action", ui_target_ids, problems)
    elif ctype == "text":
        text("label")
        multiline = check_page_bool(comp, "multiline", where, problems)
        password = check_page_bool(comp, "password", where, problems)
        if multiline and password:
            problems.add(f"{where}.password", "\"password\" cannot combine with \"multiline\"")
        text("placeholder", False)
        check_page_string(comp, "value", where, problems)
    elif ctype == "number":
        text("label")
        for key in ("min", "max", "step", "value"):
            check_page_number(comp, key, where, problems)
    elif ctype == "toggle":
        text("label")
        check_page_bool(comp, "value", where, problems)
    elif ctype == "radio":
        text("label")
        check_page_options(comp, where, problems)
        check_page_string(comp, "value", where, problems)
    elif ctype == "multiselect":
        text("label")
        check_page_options(comp, where, problems)
        value = comp.get("value")
        if value is not None:
            if not isinstance(value, list):
                problems.add(f"{where}.value", "must be an array of strings")
            else:
                for k, item in enumerate(value):
                    if not isinstance(item, str):
                        problems.add(f"{where}.value[{k}]", "must be a string")
    elif ctype == "slider":
        text("label")
        low = check_page_number(comp, "min", where, problems, required=True)
        high = check_page_number(comp, "max", where, problems, required=True)
        if low is not None and high is not None and low >= high:
            problems.add(f"{where}.max", "\"max\" must be greater than \"min\"")
        step = check_page_number(comp, "step", where, problems)
        if step is not None and step <= 0:
            problems.add(f"{where}.step", "\"step\" must be a positive number")
        check_page_number(comp, "value", where, problems)
    elif ctype == "list":
        text("title", False)
        check_page_action(comp.get("action"), f"{where}.action", ui_target_ids, problems, required=False)
    elif ctype == "buttons":
        buttons = comp.get("buttons")
        if not isinstance(buttons, list) or not buttons:
            problems.add(f"{where}.buttons", "missing or empty; a button row needs at least one button")
            return
        for j, btn in enumerate(buttons):
            bw = f"{where}.buttons[{j}]"
            if not isinstance(btn, dict):
                problems.add(bw, "must be an object with \"label\" and \"action\"")
                continue
            reject_unknown_keys(btn, {"label", "icon", "action"}, bw, problems)
            read_text(btn, "label", f"{bw}.label", problems)
            read_icon_name(btn, bw, problems)
            check_page_action(btn.get("action"), f"{bw}.action", ui_target_ids, problems)
    elif ctype == "progress":
        text("label", False)
        check_page_number(comp, "value", where, problems)


def check_data_files(root, manifest, problems):
    """Validate files the manifest points at plus every JSON data file in the package."""
    contributes = manifest.get("contributes")
    if not isinstance(contributes, dict):
        contributes = {}

    def entries(key):
        value = contributes.get(key)
        return value if isinstance(value, list) else []

    read_files = set()

    def read_listed(key, field, check):
        for item in entries(key):
            file = item.get(field) if isinstance(item, dict) else None
            if isinstance(file, str):
                read_files.add(file)
                data = read_json_file(os.path.join(root, file.replace("/", os.sep)), problems, file)
                if data is not None:
                    check(data, file)

    # Script-sourced color schemes and key layouts generate their data at run time and
    # have no static file to check.
    read_listed("colorSchemes", "file", lambda d, f: check_color_scheme(d, f, problems))
    read_listed("extraKeys", "file", lambda d, f: check_extra_keys(d, f, problems))
    read_listed("panels", "schema", lambda d, f: check_panel_schema(d, f, problems))
    ui_target_ids = {
        item.get("id")
        for key in ("panels", "pages")
        for item in entries(key)
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    read_listed("pages", "file", lambda d, f: check_page_schema(d, f, ui_target_ids, problems))

    # Every other .json file must at least parse; plugin-private data files
    # (mirror lists etc.) get a generic shape check by the plugin itself.
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(".json"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            if rel == "plugin.json" or rel in read_files:
                continue
            read_json_file(os.path.join(dirpath, name), problems, rel, problems.intake)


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
            problems.intake(rel, "script must use LF line endings, found CR")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            problems.intake(rel, "script is not valid UTF-8")
            continue
        for pattern, label in BASH_PATTERNS:
            for lineno, line in enumerate(text.splitlines(), 1):
                # Skip comment lines: patterns inside comments are not code.
                stripped = line.lstrip()
                if stripped.startswith("#"):
                    continue
                if pattern.search(line):
                    problems.intake(rel, f"line {lineno}: possible bash-only syntax ({label})")
                    break
        try:
            proc = subprocess.run(
                ["sh", "-n", path],
                capture_output=True,
                text=True,
                timeout=30,
            )
        except FileNotFoundError:
            problems.intake(rel, "cannot run sh -n (no sh on PATH)")
            continue
        if proc.returncode != 0:
            problems.intake(rel, f"sh -n failed: {proc.stderr.strip()}")


def check_package_rules(root, problems):
    """doc/plugins.md package rules applied to the directory that pack.py archives."""
    count = 0
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            # The same containment rule the app applies to zip entry names.
            if "\\" in name or any(seg in ("", ".", "..") for seg in rel.split("/")):
                problems.add(rel, "illegal package entry name")
            if os.path.islink(path):
                problems.add(rel, "symbolic links are not allowed")
                continue
            count += 1
            size = os.path.getsize(path)
            total += size
            if size > MAX_FILE_SIZE:
                problems.add(rel, "file exceeds 20 MiB")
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
        problems.intake("plugin.json", f"id {plugin_id!r} does not match directory name {os.path.basename(root)!r}")

    # Referenced files must exist inside the plugin directory.
    for rel in sorted(referenced | script_paths):
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            problems.add("plugin.json", f"referenced file missing: {rel}")

    for required in ("README.md", "LICENSE"):
        path = os.path.join(root, required)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            problems.intake(required, "is missing or empty")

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
    for item in problems.warnings:
        print(f"warning: {item}")
    if problems:
        print(f"{len(problems.items)} problem(s), {len(problems.warnings)} warning(s)")
        return 1
    print(f"OK ({len(problems.warnings)} warning(s))" if problems.warnings else "OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
