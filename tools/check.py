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

import copy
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


# ---- schema 3 -----------------------------------------------------------
# Mirrors PluginManifestParserV3.kt (protocol spec 1.1-1.7). As in the app, the schema 2
# rules are not repeated here: check_manifest runs on a view of the manifest with the
# schema 3 additions taken out and each `program: true` handler replaced by
# PROGRAM_PLACEHOLDER, which the file checks then ignore. The region contracts below are
# copied from doc/schema/regions/*.json in ZeroTermux-Next (branch feature/plugin-v3);
# keep them in step with those files.

SCHEMA3 = 3
SCHEMA3_MIN_APP_VERSION = 6
SCHEMA3_CAPABILITIES = {"read-environments", "read-sessions", "storage", "secrets", "plugin-calls"}
PROGRAM_PLACEHOLDER = "program/placeholder.sh"

SCHEMA3_TOP_KEYS = {
    "schema", "id", "version", "minAppVersion", "name", "summary", "description", "developer", "license",
    "source", "feedback", "icon", "environments", "capabilities", "dependencies", "exports", "requires",
    "contributes", "settings", "intercepts",
}
# Keys of each schema 2 contribution list's items, plus `program` where a script may be replaced.
SCHEMA3_ITEM_KEYS = {
    "colorSchemes": {"id", "name", "file", "script", "program"},
    "extraKeys": {"id", "name", "file", "script", "program"},
    "terminalActions": {"id", "title", "script", "program", "panel", "run", "icon", "kind"},
    "environmentActions": {"id", "title", "script", "program", "panel", "run"},
    "panels": {"id", "title", "schema", "script", "program", "run", "info"},
    "pages": {"id", "title", "file", "script", "program", "run", "info"},
    "infoRows": {"id", "label", "script", "program"},
    "runtimes": {"id", "name", "create", "start", "stop", "status"},
    "backgroundTasks": {"id", "title", "script", "everyMinutes"},
    "services": {"id", "name", "script"},
    "mcpTools": {"id", "name", "description", "inputSchema", "script", "program", "permission"},
    "shortcuts": {"id", "title", "target", "icon"},
    "onBoot": {"id", "title", "script"},
    "secrets": {"name", "description"},
}
SCHEMA3_OLD_CONTRIBUTE_KEYS = set(SCHEMA3_ITEM_KEYS) | {"extraKeyAdditions", "terminalStatus"}
SCHEMA3_NEW_CONTRIBUTE_KEYS = {
    "program", "settingsEntries", "terminalLayouts", "terminalGestures", "terminalKeyboard",
    "terminalToolbar", "terminalDecorations",
}
# Lists whose items may use `program: true` instead of `script`, and whether `script` is then mandatory.
SCHEMA3_PROGRAM_LISTS = {
    "colorSchemes": False,
    "extraKeys": False,
    "terminalActions": False,
    "environmentActions": False,
    "panels": True,
    "pages": True,
    "infoRows": True,
    "mcpTools": True,
}
# Static contributes keys that stand for data the app reads itself, per surface region name.
SCHEMA3_STATIC_KEYS = {
    "terminal.menu": ["terminalActions"],
    "terminal.keys": ["extraKeys", "extraKeyAdditions"],
    "terminal.status": ["terminalStatus"],
    "terminal.colorScheme": ["colorSchemes"],
    "environment.details": ["infoRows", "environmentActions"],
    "home.entries": ["shortcuts"],
    "settings.entries": ["settingsEntries"],
    "terminal.layout": ["terminalLayouts"],
    "terminal.gesture": ["terminalGestures"],
    "terminal.keyboard": ["terminalKeyboard"],
    "terminal.toolbar": ["terminalToolbar"],
    "terminal.decorations": ["terminalDecorations"],
}
# New static key to the region it needs declared in `intercepts` with modify-result.
SCHEMA3_KEY_REGIONS = {
    "settingsEntries": "settings.entries",
    "terminalLayouts": "terminal.layout",
    "terminalGestures": "terminal.gesture",
    "terminalKeyboard": "terminal.keyboard",
    "terminalToolbar": "terminal.toolbar",
    "terminalDecorations": "terminal.decorations",
}
ACTIVATION_LIMIT = 16
SETTINGS_ENTRY_LIMIT = 16
TOOLBAR_ADD_LIMIT = 8
DECORATION_LIMIT = 32
PATTERN_LIMIT = 256
WORD_CHARACTERS_LIMIT = 32
SEND_TEXT_LIMIT = 1024
TERMINAL_GESTURES = {
    "tap", "double-tap", "long-press", "swipe-left", "swipe-right", "swipe-up", "swipe-down", "pinch",
}
TERMINAL_HOST_COMMANDS = {"paste", "new-session", "switch-session", "toggle-keyboard", "font-larger", "font-smaller"}
DECORATION_MATCHES = {"pattern", "osc8-link", "prompt"}
DECORATION_STYLES = {"link", "highlight", "underline", "marker"}
INTERCEPT_ORDERS = {"early", "normal", "late"}
INTERCEPT_PHASES = {"before", "after"}
INTERCEPT_ENGINES = {"js"}

# GPL-3.0 compatible SPDX licenses, as in the app's PluginManifestParserV3 (the FSF list).
# GPL-2.0-only is not among them: it cannot be combined with GPL-3.0.
GPL_COMPATIBLE_LICENSES = {
    "GPL-3.0-only", "GPL-3.0-or-later", "GPL-2.0-or-later",
    "AGPL-3.0-only", "AGPL-3.0-or-later",
    "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later",
    "Apache-2.0", "MIT", "MIT-0", "X11", "ISC", "0BSD", "BSD-2-Clause", "BSD-3-Clause",
    "Zlib", "BSL-1.0", "MPL-2.0", "Artistic-2.0", "Unlicense", "CC0-1.0",
}


def gpl_compatible_license(license_text):
    """A single listed identifier, `A OR B` when any choice is, `A AND B` when every part is.
    Parentheses and `WITH` exceptions are not read; such expressions are refused."""
    words = license_text.strip().split()
    if len(words) % 2 == 0:
        return False
    ids, operators = words[0::2], set(words[1::2])
    if len(operators) > 1 or operators - {"OR", "AND"}:
        return False
    chosen = any if "OR" in operators else all
    return chosen(i in GPL_COMPATIBLE_LICENSES for i in ids)
REGION_BEHAVIORS = {"observe", "modify-args", "modify-result", "cancel", "replace"}
TERMINAL_KEY_RE = re.compile(
    r"((ctrl|alt|shift|meta)\+)*([a-z0-9]|enter|tab|esc|backspace|delete|up|down|left|right|home|end|"
    r"pageup|pagedown|f([1-9]|1[0-2])|volume-up|volume-down)"
)
REGION_NAME_RE = re.compile(r"[a-z][a-zA-Z0-9]*(\.[a-z][a-zA-Z0-9]*){1,2}")
REGION_MAJOR_RE = re.compile(r"[1-9][0-9]{0,3}")
# name -> (major, category, region is experimental, {behavior: behavior is experimental})
REGION_CONTRACTS = {
    "environment.create": (1, "blocking", False, {"observe": False, "modify-args": False, "cancel": False}),
    "environment.details": (1, "surface", False, {"modify-result": False}),
    "environment.start": (1, "blocking", False, {"observe": False, "modify-args": False, "cancel": False, "replace": False}),
    "environment.stop": (1, "blocking", False, {"observe": False, "replace": False}),
    "home.entries": (1, "surface", False, {"modify-result": False}),
    "plugin.settings": (1, "surface", False, {"modify-result": False}),
    "session.close": (1, "notification", False, {"observe": False}),
    "session.input": (1, "streaming", True, {"observe": False, "modify-args": False, "cancel": False, "replace": False}),
    "session.open": (1, "blocking", False, {"observe": False, "modify-args": False, "cancel": False, "replace": False}),
    "session.output": (1, "streaming", False, {"observe": False, "modify-args": True}),
    "settings.entries": (1, "surface", False, {"modify-result": False}),
    "terminal.colorScheme": (1, "surface", False, {"modify-result": False}),
    "terminal.decorations": (1, "surface", True, {"modify-result": False}),
    "terminal.gesture": (1, "surface", True, {"modify-result": False}),
    "terminal.keyboard": (1, "surface", True, {"modify-result": False}),
    "terminal.keys": (1, "surface", False, {"modify-result": False}),
    "terminal.layout": (1, "surface", True, {"modify-result": False}),
    "terminal.menu": (1, "surface", False, {"modify-result": False}),
    "terminal.status": (1, "surface", False, {"modify-result": False}),
    "terminal.toolbar": (1, "surface", True, {"modify-result": False}),
}

REGION_PROBLEM_MESSAGES = {
    "unknown": "unknown region",
    "version": "region version is not offered by this app",
    "no-behaviors": "may names no behavior",
    "not-offered": "may names a behavior the region does not offer",
    "experimental": "region or behavior is experimental; set experimental to true to accept it",
    "duplicate": "region is declared more than once",
}


def is_schema3(manifest):
    value = manifest.get("schema") if isinstance(manifest, dict) else None
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == SCHEMA3


def parse_region_id(text):
    """(name, major) for `name@major` as the app's RegionId.parse reads it, or None."""
    if not isinstance(text, str):
        return None
    parts = text.split("@")
    if len(parts) != 2:
        return None
    name, major = parts
    if len(name) > 48 or not REGION_NAME_RE.fullmatch(name) or not REGION_MAJOR_RE.fullmatch(major):
        return None
    return name, int(major)


def region_problem(region, may, experimental):
    """The first reason a schema 3 declaration is refused (the app's RegionCatalog.problemWith)."""
    name, major = region
    contract = REGION_CONTRACTS.get(name)
    if contract is None:
        return "unknown"
    if major != contract[0]:
        return "version"
    if not may:
        return "no-behaviors"
    offered = contract[3]
    if not set(may) <= set(offered):
        return "not-offered"
    region_experimental = contract[2]
    if any(region_experimental or offered[b] for b in may) and not experimental:
        return "experimental"
    return None


def as_list(value):
    return value if isinstance(value, list) else []


# Limits of the app's linear-time engine (DecorationPattern.kt): the compiled program, including
# the final match instruction, and the largest count in {n,m}.
PATTERN_PROGRAM_LIMIT = 256
PATTERN_REPEAT_LIMIT = 100


class _PatternRejected(Exception):
    pass


def _pattern_hex(text):
    # Kotlin's toIntOrNull(16): an optional sign, then at least one ASCII hex digit.
    if not re.fullmatch(r"[+-]?[0-9A-Fa-f]+", text):
        raise _PatternRejected(text)
    return int(text, 16)


class _PatternParser:
    """The app's pattern grammar (DecorationPattern.kt, Parser). Builds only the shape the size needs."""

    def __init__(self, pattern):
        self.p = pattern
        self.n = len(pattern)
        self.i = 0

    def fail(self):
        raise _PatternRejected(self.p)

    def parse(self):
        if self.p.startswith("(?i)"):
            self.i = 4
        tree = self.alternation()
        if self.i < self.n:
            self.fail()
        return tree

    def alternation(self):
        items = [self.concat()]
        while self.i < self.n and self.p[self.i] == "|":
            self.i += 1
            items.append(self.concat())
        return items[0] if len(items) == 1 else ("alt", items)

    def concat(self):
        items = []
        while self.i < self.n and self.p[self.i] not in "|)":
            if self.p.startswith("\\Q", self.i):
                self.quoted(items)
                continue
            items.append(self.repeat(self.atom()))
        return items[0] if len(items) == 1 else ("concat", items)

    def quoted(self, items):
        self.i += 2
        end = self.p.find("\\E", self.i)
        if end < 0:
            end = self.n
        items.extend([("chars",)] * (end - self.i))
        self.i = end if end == self.n else end + 2

    def repeat(self, item):
        if self.i >= self.n:
            return item
        c = self.p[self.i]
        if c in "*+?":
            self.i += 1
            lo, hi = (0, -1) if c == "*" else (1, -1) if c == "+" else (0, 1)
        elif c == "{":
            lo, hi = self.counted()
        else:
            return item
        if item[0] == "assert":
            self.fail()
        if self.i < self.n and self.p[self.i] == "?":
            self.i += 1
        elif self.i < self.n and self.p[self.i] == "+":
            self.fail()
        if self.i < self.n and self.p[self.i] in "*+?{":
            self.fail()
        return ("repeat", item, lo, hi)

    def counted(self):
        self.i += 1
        lo = self.number()
        if lo is None:
            self.fail()
        hi = lo
        if self.i < self.n and self.p[self.i] == ",":
            self.i += 1
            hi = self.number()
            if hi is None:
                hi = -1
        if self.i >= self.n or self.p[self.i] != "}":
            self.fail()
        self.i += 1
        if lo > PATTERN_REPEAT_LIMIT or hi > PATTERN_REPEAT_LIMIT or 0 <= hi < lo:
            self.fail()
        return lo, hi

    def number(self):
        start = self.i
        while self.i < self.n and "0" <= self.p[self.i] <= "9":
            self.i += 1
        if self.i == start or self.i - start > 4:
            return None
        return int(self.p[start:self.i])

    def atom(self):
        c = self.p[self.i]
        if c == "(":
            return self.group()
        if c == "[":
            self.char_class()
            return ("chars",)
        if c == "\\":
            return self.escape()
        if c in "*+?{":
            self.fail()
        self.i += 1
        if c == ".":
            return ("any",)
        return ("assert",) if c in "^$" else ("chars",)

    def group(self):
        self.i += 1
        if self.p.startswith("?:", self.i):
            self.i += 2
        elif self.p.startswith("?<", self.i) and self.i + 2 < self.n and _is_letter(self.p[self.i + 2]):
            close = self.p.find(">", self.i)
            if close < 0 or not all(_is_letter(ch) or _is_digit(ch) for ch in self.p[self.i + 2:close]):
                self.fail()
            self.i = close + 1
        elif self.i < self.n and self.p[self.i] == "?":
            self.fail()
        # A group returns its contents as they are, so (^)* is still a quantified anchor.
        inner = self.alternation()
        if self.i >= self.n or self.p[self.i] != ")":
            self.fail()
        self.i += 1
        return inner

    def escape(self):
        self.i += 1
        if self.i >= self.n:
            self.fail()
        c = self.p[self.i]
        self.i += 1
        if c in "dDwWsS":
            return ("chars",)
        if c in "bBAzZ":
            return ("assert",)
        self.i -= 1
        self.escaped_char()
        return ("chars",)

    def escaped_char(self):
        c = self.p[self.i]
        self.i += 1
        if c in "tnrfae":
            return 0
        if c == "x":
            return self.hex_value()
        if c == "u":
            return self.fixed_hex(4)
        if _is_letter(c) or _is_digit(c):
            self.fail()
        return 0

    def hex_value(self):
        if self.i < self.n and self.p[self.i] == "{":
            close = self.p.find("}", self.i)
            if close < 0 or close == self.i + 1 or close - self.i > 5:
                self.fail()
            value = _pattern_hex(self.p[self.i + 1:close])
            if value > 0xFFFF:
                self.fail()
            self.i = close + 1
            return value
        return self.fixed_hex(2)

    def fixed_hex(self, digits):
        if self.i + digits > self.n:
            self.fail()
        value = _pattern_hex(self.p[self.i:self.i + digits])
        self.i += digits
        return value

    def char_class(self):
        self.i += 1
        if self.i < self.n and self.p[self.i] == "^":
            self.i += 1
        first = True
        while True:
            if self.i >= self.n:
                self.fail()
            c = self.p[self.i]
            if c == "]" and not first:
                self.i += 1
                return
            if c in "][" or self.p.startswith("&&", self.i):
                self.fail()
            first = False
            low = self.class_member()
            if low is None:
                continue
            if self.i + 1 < self.n and self.p[self.i] == "-" and self.p[self.i + 1] != "]":
                self.i += 1
                high = self.class_member()
                if high is None or high < low:
                    self.fail()

    def class_member(self):
        """One member's code, or None after a shorthand such as \\d was taken."""
        if self.p[self.i] != "\\":
            self.i += 1
            return ord(self.p[self.i - 1])
        self.i += 1
        if self.i >= self.n:
            self.fail()
        if self.p[self.i] in "dDwWsS":
            self.i += 1
            return None
        return self.escaped_char()


def _is_letter(ch):
    return "a" <= ch <= "z" or "A" <= ch <= "Z"


def _is_digit(ch):
    return "0" <= ch <= "9"


def _pattern_program_size(node):
    """Instructions the app's compiler emits for [node], without emitting them (repeats can be huge)."""
    kind = node[0]
    if kind in ("chars", "any", "assert"):
        return 1
    if kind == "concat":
        return sum(_pattern_program_size(item) for item in node[1])
    if kind == "alt":
        items = node[1]
        return sum(_pattern_program_size(item) for item in items) + 2 * (len(items) - 1)
    _, item, lo, hi = node
    size = _pattern_program_size(item)
    if hi < 0:
        # e+ is the copies plus one loop split; e* is a split, the body and a jump back.
        return lo * size + 1 if lo > 0 else size + 2
    return lo * size + (hi - lo) * (size + 1)


def valid_decoration_pattern(pattern):
    """Whether the app's DecorationPattern accepts [pattern]: its syntax, length and program size."""
    if not pattern or utf16_length(pattern) > PATTERN_LIMIT:
        return False
    try:
        tree = _PatternParser(pattern).parse()
    except _PatternRejected:
        return False
    # The compiler appends one match instruction and fails once the program passes the limit.
    return _pattern_program_size(tree) + 1 <= PATTERN_PROGRAM_LIMIT


class _Schema3:
    """Reads the schema 3 additions and builds the schema 2 view; problems go to the shared Problems."""

    def __init__(self, manifest, problems):
        self.manifest = manifest
        self.problems = problems
        contributes = manifest.get("contributes")
        self.contributes = contributes if isinstance(contributes, dict) else None
        self.has_program = self.contributes is not None and isinstance(self.contributes.get("program"), dict)
        self.referenced = set()
        self.scripts = set()
        self.program_uses = []
        self.intercepts = []
        self.engine_used = False
        self.schema3_caps = set()

    def add(self, where, message):
        self.problems.add(where, message)

    def rule(self, where):
        self.add(where, "is not a value the app accepts here")

    def unknown(self, obj, allowed, where):
        for key in obj:
            if key not in allowed:
                self.add(where, f"unknown key {key!r}")

    def objects(self, values, where):
        """(item, path) for each object in `values`; other elements are reported."""
        result = []
        for i, item in enumerate(values):
            path = f"{where}[{i}]"
            if isinstance(item, dict):
                result.append((item, path))
            else:
                self.add(path, "must be an object")
        return result

    def array(self, parent, key, where):
        """The list under `key`, or None when absent; a present non-array is reported."""
        if not present(parent, key):
            return None
        value = parent[key]
        if not isinstance(value, list):
            self.add(where, "must be an array")
            return None
        return value

    def string(self, obj, key, where):
        if not present(obj, key):
            self.add(where, "missing")
            return None
        if not isinstance(obj[key], str):
            self.add(where, "must be a string")
            return None
        return obj[key]

    def optional_string(self, obj, key, where):
        return self.string(obj, key, where) if present(obj, key) else None

    def text(self, obj, key, where):
        if not present(obj, key):
            self.add(f"{where}.{key}", "missing")
            return
        check_text_object(obj[key], f"{where}.{key}", self.problems)

    def path(self, obj, key, where, collect):
        """A required package path; `collect` gets it when valid."""
        if not present(obj, key):
            self.add(where, "missing")
            return None
        return check_path(obj[key], where, self.problems, collect)

    def optional_bool(self, obj, key, where):
        if not present(obj, key):
            return None
        if not isinstance(obj[key], bool):
            self.add(where, "must be true or false")
            return None
        return obj[key]

    def program_flag(self, item, where):
        if not present(item, "program"):
            return False
        if not isinstance(item["program"], bool):
            self.add(f"{where}.program", "must be true or false")
            return False
        return item["program"]

    def run_mode(self, item, where):
        if not present(item, "run"):
            return None
        value = item["run"]
        if not isinstance(value, str):
            self.add(f"{where}.run", "must be a string")
            return None
        if value not in RUN_MODES:
            self.add(f"{where}.run", f"unknown run mode {value!r}")
            return None
        return value

    def contribution_id(self, item, where, seen):
        return read_contribution_id(item, where, seen, self.problems)

    def icon(self, item, where):
        if not present(item, "icon"):
            return
        value = item["icon"]
        if not isinstance(value, str):
            self.add(f"{where}.icon", "must be a string")
        elif value not in ICON_NAMES:
            self.add(f"{where}.icon", f"unknown icon {value!r}")

    def after(self, item, where):
        if item.get("after") is None:
            return
        value = item["after"]
        if not isinstance(value, str) or not CONTRIBUTION_ID_RE.fullmatch(value):
            self.rule(f"{where}.after")

    def ids(self, key):
        """The string ids of the objects in contributes[key]."""
        if self.contributes is None:
            return set()
        return {item["id"] for item in as_list(self.contributes.get(key))
                if isinstance(item, dict) and isinstance(item.get("id"), str)}

    def ui_ids(self):
        return self.ids("panels") | self.ids("pages")

    # -- the handler rules (PluginManifestParserV3.resolveHandler) --------------

    def resolve_handler(self, item, where, mandatory):
        """Applies the script / program rules to one item of the view; returns whether the program handles it."""
        raw = item.get("program")
        if raw is None:
            program = False
        elif isinstance(raw, bool):
            program = raw
        else:
            self.add(f"{where}.program", "must be true or false")
            program = False
        item.pop("program", None)
        has_script = present(item, "script")
        if not program:
            if mandatory and not has_script:
                self.add(where, "needs a script, or program: true")
                item["script"] = PROGRAM_PLACEHOLDER
            return False
        self.program_uses.append(where)
        if has_script:
            self.add(where, "has both script and program: true")
        if item.get("run") == "session":
            self.add(where, "run session cannot be used with program: true")
        if present(item, "panel"):
            self.add(where, "has both panel and program: true")
        elif not has_script:
            item["script"] = PROGRAM_PLACEHOLDER
        return True

    def build_view(self):
        view = copy.deepcopy(self.manifest)
        view["schema"] = 2
        view.pop("intercepts", None)
        caps = view.get("capabilities")
        if isinstance(caps, list):
            for i, word in enumerate(caps):
                if isinstance(word, str) and word in SCHEMA3_CAPABILITIES:
                    caps[i] = "network"
        for i, item in enumerate(as_list(view.get("exports"))):
            if isinstance(item, dict):
                self.resolve_handler(item, f"plugin.json exports[{i}]", True)
        contributes = view.get("contributes")
        if isinstance(contributes, dict):
            contributes.pop("hooks", None)
            for key in SCHEMA3_NEW_CONTRIBUTE_KEYS:
                contributes.pop(key, None)
            for key, mandatory in SCHEMA3_PROGRAM_LISTS.items():
                for i, item in enumerate(as_list(contributes.get(key))):
                    if isinstance(item, dict):
                        self.resolve_handler(item, f"plugin.json contributes.{key}[{i}]", mandatory)
            for i, addition in enumerate(as_list(contributes.get("extraKeyAdditions"))):
                if not isinstance(addition, dict):
                    continue
                for j, key_item in enumerate(as_list(addition.get("keys"))):
                    if isinstance(key_item, dict) and key_item.get("type") == "script":
                        self.resolve_handler(
                            key_item, f"plugin.json contributes.extraKeyAdditions[{i}].keys[{j}]", True,
                        )
        return view

    # -- the schema 3 reads --------------------------------------------------

    def read(self):
        manifest = self.manifest
        min_app = manifest.get("minAppVersion")
        if is_int(min_app) and min_app < SCHEMA3_MIN_APP_VERSION:
            self.add("plugin.json minAppVersion", f"schema 3 needs minAppVersion {SCHEMA3_MIN_APP_VERSION} or higher")
        self.check_known_keys()
        self.read_capabilities()
        view = self.build_view()
        self.read_exports_extras()
        self.read_intercepts()
        self.check_engine_license()
        self.read_program()
        ui_ids = self.ui_ids()
        settings_entries = self.read_settings_entries(ui_ids)
        layouts = self.read_layouts()
        gestures = self.read_gestures(ui_ids)
        keyboard = self.read_keyboard(ui_ids)
        toolbar = self.read_toolbar(ui_ids)
        decorations = self.read_decorations(ui_ids)
        self.check_secrets_capability()
        if not self.has_program:
            for where in self.program_uses:
                self.add(where, "uses program: true, but plugin.json has no contributes.program")
        self.require_declared(settings_entries > 0, "settingsEntries")
        self.require_declared(layouts > 0, "terminalLayouts")
        self.require_declared(gestures, "terminalGestures")
        self.require_declared(keyboard, "terminalKeyboard")
        self.require_declared(toolbar, "terminalToolbar")
        self.require_declared(decorations > 0, "terminalDecorations")
        return view

    def check_known_keys(self):
        manifest = self.manifest
        self.unknown(manifest, SCHEMA3_TOP_KEYS, "plugin.json")
        for item, where in self.objects(as_list(manifest.get("dependencies")), "plugin.json dependencies"):
            self.unknown(item, {"id", "minVersion"}, where)
        for item, where in self.objects(as_list(manifest.get("exports")), "plugin.json exports"):
            self.unknown(item, {"id", "script", "program", "description", "inputSchema", "outputSchema"}, where)
        requires = manifest.get("requires")
        if isinstance(requires, dict):
            self.unknown(requires, {"root", "commands"}, "plugin.json requires")
            for item, where in self.objects(as_list(requires.get("commands")), "plugin.json requires.commands"):
                self.unknown(item, {"name", "packages"}, where)
        contributes = self.contributes
        if contributes is None:
            return
        for key in contributes:
            if key == "hooks":
                self.add("plugin.json contributes.hooks", "is replaced by intercepts in schema 3")
            elif key not in SCHEMA3_OLD_CONTRIBUTE_KEYS and key not in SCHEMA3_NEW_CONTRIBUTE_KEYS:
                self.add(f"plugin.json contributes.{key}", "unknown key")
        for key, allowed in SCHEMA3_ITEM_KEYS.items():
            for item, where in self.objects(as_list(contributes.get(key)), f"plugin.json contributes.{key}"):
                self.unknown(item, allowed, where)
        for item, where in self.objects(as_list(contributes.get("extraKeyAdditions")),
                                        "plugin.json contributes.extraKeyAdditions"):
            self.unknown(item, {"id", "name", "keys"}, where)
            for key_item, key_where in self.objects(as_list(item.get("keys")), f"{where}.keys"):
                allowed = {
                    "text": {"type", "text"},
                    "script": {"type", "script", "program", "label", "icon", "run"},
                    "page": {"type", "page", "label", "icon"},
                }.get(key_item.get("type"))
                if allowed is not None:
                    self.unknown(key_item, allowed, key_where)
        status = contributes.get("terminalStatus")
        if isinstance(status, dict):
            self.unknown(status, {"script"}, "plugin.json contributes.terminalStatus")

    def read_capabilities(self):
        caps = self.manifest.get("capabilities")
        if isinstance(caps, list):
            self.schema3_caps = {w for w in caps if isinstance(w, str) and w in SCHEMA3_CAPABILITIES}

    def check_secrets_capability(self):
        secrets = self.contributes.get("secrets") if self.contributes is not None else None
        if isinstance(secrets, list) and secrets and "secrets" not in self.schema3_caps:
            self.add("plugin.json contributes.secrets", "needs the secrets capability")

    def read_exports_extras(self):
        for item, where in self.objects(as_list(self.manifest.get("exports")), "plugin.json exports"):
            if present(item, "description"):
                self.text(item, "description", where)
            for key in ("inputSchema", "outputSchema"):
                if present(item, key) and not isinstance(item[key], dict):
                    self.add(f"{where}.{key}", "must be an object")

    # -- intercepts ----------------------------------------------------------

    def read_intercepts(self):
        if not present(self.manifest, "intercepts"):
            return
        values = self.manifest["intercepts"]
        if not isinstance(values, list):
            self.add("plugin.json intercepts", "must be an array")
            return
        seen = set()
        for i, item in enumerate(values):
            where = f"plugin.json intercepts[{i}]"
            if not isinstance(item, dict):
                self.add(where, "must be an object")
                continue
            self.unknown(item, {"region", "may", "order", "experimental", "script", "phases", "engine"}, where)
            region_text = self.string(item, "region", f"{where}.region")
            region = parse_region_id(region_text) if region_text is not None else None
            if region_text is not None and region is None:
                self.add(f"{where}.region", "must be name@major, such as terminal.menu@1")
            may, raw_count = self.read_may(item, where)
            if present(item, "order"):
                order = item["order"]
                if not isinstance(order, str):
                    self.add(f"{where}.order", "must be a string")
                elif order not in INTERCEPT_ORDERS:
                    self.add(f"{where}.order", f"unknown order {order!r}")
            experimental = bool(self.optional_bool(item, "experimental", f"{where}.experimental"))
            engine = self.read_engine(item, where)
            script = None
            if present(item, "script"):
                # An engine script is JavaScript the app runs itself: it must exist, but it is
                # not a shell script, so it stays out of the script lint.
                script = check_path(
                    item["script"], f"{where}.script", self.problems,
                    self.referenced if present(item, "engine") else self.scripts)
            if engine is not None and script is None and not present(item, "script"):
                self.add(f"{where}.script", "missing; an engine runs a script")
            if region is None:
                continue
            duplicate = region in seen
            seen.add(region)
            problem = "duplicate" if duplicate else region_problem(region, may, experimental)
            # An all-unknown `may` was already reported word by word; do not add a second no-behaviors.
            if problem is not None and not (problem == "no-behaviors" and raw_count > 0):
                self.add(where, REGION_PROBLEM_MESSAGES[problem])
            contract = REGION_CONTRACTS.get(region[0])
            category = contract[1] if contract is not None and contract[0] == region[1] else None
            if engine is not None:
                self.check_engine_entry(item, where, may, category)
                self.engine_used = True
            else:
                self.read_phases(item, where, script, may, category)
                if script is None:
                    self.check_program_handled(region, category, where)
            self.intercepts.append({"region": region, "may": may, "script": script})

    def check_engine_license(self):
        """An engine script calls the host through bindings inside the app, so plugin and app are
        one program under the GPL and the plugin's license must be compatible with GPL-3.0."""
        license_text = self.manifest.get("license")
        if self.engine_used and isinstance(license_text, str) and not gpl_compatible_license(license_text):
            self.add("plugin.json license", "must be GPL-3.0 compatible when an intercept uses an engine")

    def read_engine(self, item, where):
        """`engine` names the app's own engine for the entry's script; only `js` exists."""
        if not present(item, "engine"):
            return None
        word = item["engine"]
        if not isinstance(word, str):
            self.add(f"{where}.engine", "must be a string")
            return None
        if word not in INTERCEPT_ENGINES:
            self.add(f"{where}.engine", f"unknown engine {word!r}")
            return None
        return word

    def check_engine_entry(self, item, where, may, category):
        """The engine runs on the terminal's streams only, to rewrite or drop chunks, for every
        chunk, so there are no phases."""
        if present(item, "phases"):
            self.add(f"{where}.phases", "an engine script runs for every chunk and takes no phases")
        if category is None:
            return
        if category != "streaming":
            self.add(f"{where}.engine", "an engine is only allowed for session.input@1 and session.output@1")
        elif not (may & {"modify-args", "cancel"}):
            self.add(f"{where}.may", "an engine script must rewrite or drop chunks: needs modify-args or cancel")

    def read_may(self, item, where):
        if not present(item, "may"):
            self.add(f"{where}.may", "missing")
            return set(), 1
        values = item["may"]
        if not isinstance(values, list):
            self.add(f"{where}.may", "must be an array")
            return set(), 1
        may = []
        for j, word in enumerate(values):
            path = f"{where}.may[{j}]"
            if not isinstance(word, str):
                self.add(path, "must be a string")
            elif word not in REGION_BEHAVIORS:
                self.add(path, f"unknown behavior {word!r}")
            elif word in may:
                self.add(path, f"repeated behavior {word!r}")
            else:
                may.append(word)
        return set(may), len(values)

    def read_phases(self, item, where, script, may, category):
        if script is None:
            if present(item, "phases"):
                self.add(f"{where}.phases", "needs a script")
            return
        if category in ("streaming", "surface"):
            self.add(f"{where}.script", "a script is not allowed for this region")
            return
        values = item.get("phases")
        if not isinstance(values, list) or not values:
            self.add(f"{where}.phases", "must be a non-empty array of before and after")
            return
        phases = []
        valid = True
        for word in values:
            if word not in INTERCEPT_PHASES or word in phases:
                valid = False
            else:
                phases.append(word)
        needs_before = bool(may & {"modify-args", "cancel", "replace"})
        needs_after = "modify-result" in may
        consistent = (
            valid
            and (category != "notification" or phases == ["after"])
            and (not needs_before or "before" in phases)
            and (not needs_after or "after" in phases)
        )
        if not consistent:
            self.add(
                f"{where}.phases",
                "does not match the behaviors: modify-args, cancel and replace need before, "
                "modify-result needs after, and a notification region takes after only",
            )

    def check_program_handled(self, region, category, where):
        if category is None:
            return
        covered = category == "surface" and self.static_data_present(region[0])
        if covered or self.has_program:
            return
        if category == "surface":
            self.add(where, "has no script, no static data for the region, and no program")
        else:
            self.add(where, "needs contributes.program, because the intercept has no script")

    def static_data_present(self, name):
        if name == "plugin.settings":
            return present(self.manifest, "settings")
        if self.contributes is None:
            return False
        for key in SCHEMA3_STATIC_KEYS.get(name, []):
            value = self.contributes.get(key)
            if isinstance(value, dict) or (isinstance(value, list) and value):
                return True
        return False

    # -- program ---------------------------------------------------------------

    def read_program(self):
        if self.contributes is None or not present(self.contributes, "program"):
            return
        where = "plugin.json contributes.program"
        obj = self.contributes["program"]
        if not isinstance(obj, dict):
            self.add(where, "must be an object")
            return
        self.unknown(obj, {"script", "activation"}, where)
        self.path(obj, "script", f"{where}.script", self.scripts)
        if not present(obj, "activation"):
            return
        values = obj["activation"]
        if not isinstance(values, list):
            self.add(f"{where}.activation", "must be an array")
            return
        if len(values) > ACTIVATION_LIMIT:
            self.add(f"{where}.activation", f"at most {ACTIVATION_LIMIT} entries")
        chosen = []
        for i, word in enumerate(values):
            path = f"{where}.activation[{i}]"
            if not isinstance(word, str):
                self.add(path, "must be a string")
            elif word in chosen or not self.activation_usable(word):
                self.add(path, f"{word!r} is not environment.started or a region declared without a script")
            else:
                chosen.append(word)

    def activation_usable(self, word):
        if word == "environment.started":
            return True
        if not word.startswith("region:"):
            return False
        region = parse_region_id(word[len("region:"):])
        return region is not None and any(i["region"] == region and i["script"] is None for i in self.intercepts)

    # -- new contributes keys --------------------------------------------------

    def require_declared(self, used, key):
        if not used:
            return
        name = SCHEMA3_KEY_REGIONS[key]
        declared = any(i["region"][0] == name and "modify-result" in i["may"] for i in self.intercepts)
        if not declared:
            self.add(f"plugin.json contributes.{key}", f"needs an intercepts entry for {name}@1 with modify-result")

    def terminal_object(self, key):
        """The object under contributes[key]; None when absent or not an object."""
        if self.contributes is None or not present(self.contributes, key):
            return None
        obj = self.contributes[key]
        if not isinstance(obj, dict):
            self.add(f"plugin.json contributes.{key}", "must be an object")
            return None
        return obj

    def action_at(self, value, where, ui_ids):
        """One fixed host action; anything else is refused."""
        if not isinstance(value, dict):
            self.add(where, "must be an object")
            return
        self.unknown(value, {"kind", "text", "target", "command"}, where)
        kind = value.get("kind")
        if kind == "send-text":
            text = value.get("text")
            if not isinstance(text, str) or not text or utf16_length(text) > SEND_TEXT_LIMIT:
                self.rule(f"{where}.text")
        elif kind == "run-action":
            self.target_of(value, where, self.ids("terminalActions"))
        elif kind == "open-page":
            self.target_of(value, where, ui_ids)
        elif kind == "host-command":
            command = value.get("command")
            if not isinstance(command, str) or command not in TERMINAL_HOST_COMMANDS:
                self.rule(f"{where}.command")
        else:
            self.rule(f"{where}.kind")

    def target_of(self, value, where, allowed):
        target = value.get("target")
        if not isinstance(target, str) or target not in allowed:
            self.rule(f"{where}.target")

    def action_or_none(self, item, where, ui_ids):
        """`action` is required in bindings; JSON null removes the default."""
        if "action" not in item:
            self.add(f"{where}.action", "missing")
            return
        if item["action"] is None:
            return
        self.action_at(item["action"], f"{where}.action", ui_ids)

    def read_settings_entries(self, ui_ids):
        where = "plugin.json contributes.settingsEntries"
        values = self.array(self.contributes or {}, "settingsEntries", where)
        if values is None:
            return 0
        if len(values) > SETTINGS_ENTRY_LIMIT:
            self.add(where, f"at most {SETTINGS_ENTRY_LIMIT} entries")
        seen = set()
        kept = 0
        for item, path in self.objects(values, where):
            self.unknown(item, {"id", "title", "kind", "page", "script", "program", "run"}, path)
            self.contribution_id(item, path, seen)
            self.text(item, "title", path)
            kind_text = self.string(item, "kind", f"{path}.kind")
            kind = kind_text if kind_text in ("page", "toggle", "action") else None
            if kind_text is not None and kind is None:
                self.add(f"{path}.kind", f"unknown kind {kind_text!r}")
            program = self.program_flag(item, path)
            script = None
            if present(item, "script"):
                script = check_path(item["script"], f"{path}.script", self.problems, self.scripts)
            page = self.optional_string(item, "page", f"{path}.page")
            run = self.run_mode(item, path)
            if kind == "page":
                if page is None:
                    self.add(f"{path}.page", "missing")
                elif page not in ui_ids:
                    self.add(f"{path}.page", f"{page!r} names no panel or page")
                if script is not None or program:
                    self.add(path, "has both a handler and kind page")
                if present(item, "run"):
                    self.add(f"{path}.run", "unknown key 'run'")
            elif kind in ("toggle", "action"):
                if present(item, "page"):
                    self.add(f"{path}.page", "unknown key 'page'")
                if (script is not None) == program:
                    self.add(path, "needs exactly one of script or program: true")
                if program:
                    self.program_uses.append(path)
                if present(item, "run"):
                    if kind == "toggle":
                        self.add(f"{path}.run", "unknown key 'run'")
                    elif program and run == "session":
                        self.add(path, "run session cannot be used with program: true")
            if kind is not None:
                kept += 1
        return kept

    def read_layouts(self):
        where = "plugin.json contributes.terminalLayouts"
        values = self.array(self.contributes or {}, "terminalLayouts", where)
        if values is None:
            return 0
        seen = set()
        kept = 0
        for item, path in self.objects(values, where):
            self.unknown(item, {"id", "name", "file"}, path)
            self.contribution_id(item, path, seen)
            self.text(item, "name", path)
            if self.path(item, "file", f"{path}.file", self.referenced) is not None:
                kept += 1
        return kept

    def read_gestures(self, ui_ids):
        obj = self.terminal_object("terminalGestures")
        if obj is None:
            return False
        base = "plugin.json contributes.terminalGestures"
        self.unknown(obj, {"bindings", "selection"}, base)
        values = self.array(obj, "bindings", f"{base}.bindings")
        seen = set()
        for item, path in self.objects(as_list(values), f"{base}.bindings"):
            self.unknown(item, {"gesture", "action"}, path)
            gesture = self.string(item, "gesture", f"{path}.gesture")
            if gesture is not None:
                if gesture not in TERMINAL_GESTURES or gesture in seen:
                    self.rule(f"{path}.gesture")
                seen.add(gesture)
            self.action_or_none(item, path, ui_ids)
        if present(obj, "selection"):
            selection = obj["selection"]
            if not isinstance(selection, dict):
                self.add(f"{base}.selection", "must be an object")
            else:
                self.unknown(selection, {"wordCharacters"}, f"{base}.selection")
                word_characters = self.optional_string(
                    selection, "wordCharacters", f"{base}.selection.wordCharacters",
                )
                if word_characters is not None and (
                    utf16_length(word_characters) > WORD_CHARACTERS_LIMIT
                    or any(is_iso_control(ch) for ch in word_characters)
                ):
                    self.rule(f"{base}.selection.wordCharacters")
        return True

    def read_keyboard(self, ui_ids):
        obj = self.terminal_object("terminalKeyboard")
        if obj is None:
            return False
        base = "plugin.json contributes.terminalKeyboard"
        self.unknown(obj, {"showOnOpen", "suggestions", "keys"}, base)
        values = self.array(obj, "keys", f"{base}.keys")
        seen = set()
        for item, path in self.objects(as_list(values), f"{base}.keys"):
            self.unknown(item, {"key", "action"}, path)
            key = self.string(item, "key", f"{path}.key")
            if key is not None:
                if not TERMINAL_KEY_RE.fullmatch(key) or key in seen:
                    self.rule(f"{path}.key")
                seen.add(key)
            self.action_or_none(item, path, ui_ids)
        self.optional_bool(obj, "showOnOpen", f"{base}.showOnOpen")
        self.optional_bool(obj, "suggestions", f"{base}.suggestions")
        return True

    def read_toolbar(self, ui_ids):
        obj = self.terminal_object("terminalToolbar")
        if obj is None:
            return False
        base = "plugin.json contributes.terminalToolbar"
        self.unknown(obj, {"remove", "move", "add"}, base)
        for i, value in enumerate(as_list(self.array(obj, "remove", f"{base}.remove"))):
            if not isinstance(value, str) or not CONTRIBUTION_ID_RE.fullmatch(value):
                self.rule(f"{base}.remove[{i}]")
        for item, path in self.objects(as_list(self.array(obj, "move", f"{base}.move")), f"{base}.move"):
            self.unknown(item, {"id", "after"}, path)
            self.string(item, "id", f"{path}.id")
            self.after(item, path)
        adds = as_list(self.array(obj, "add", f"{base}.add"))
        if len(adds) > TOOLBAR_ADD_LIMIT:
            self.rule(f"{base}.add")
        seen = set()
        for item, path in self.objects(adds, f"{base}.add"):
            self.unknown(item, {"id", "label", "icon", "action", "after"}, path)
            self.contribution_id(item, path, seen)
            self.text(item, "label", path)
            self.icon(item, path)
            if present(item, "action"):
                self.action_at(item["action"], f"{path}.action", ui_ids)
            else:
                self.add(f"{path}.action", "missing")
            self.after(item, path)
        return True

    def read_decorations(self, ui_ids):
        where = "plugin.json contributes.terminalDecorations"
        values = self.array(self.contributes or {}, "terminalDecorations", where)
        if values is None:
            return 0
        if len(values) > DECORATION_LIMIT:
            self.rule(where)
        seen = set()
        kept = 0
        for item, path in self.objects(values, where):
            self.unknown(item, {"id", "match", "pattern", "style", "action"}, path)
            self.contribution_id(item, path, seen)
            match = self.string(item, "match", f"{path}.match")
            if match is not None and match not in DECORATION_MATCHES:
                self.rule(f"{path}.match")
            style = self.string(item, "style", f"{path}.style")
            if style is not None and style not in DECORATION_STYLES:
                self.rule(f"{path}.style")
            pattern = self.optional_string(item, "pattern", f"{path}.pattern")
            if match == "pattern" and pattern is None:
                self.add(f"{path}.pattern", "missing")
            if match is not None and match != "pattern" and pattern is not None:
                self.rule(f"{path}.pattern")
            if pattern is not None and not valid_decoration_pattern(pattern):
                self.rule(f"{path}.pattern")
            if present(item, "action"):
                self.action_at(item["action"], f"{path}.action", ui_ids)
            if match is not None and style is not None:
                kept += 1
        return kept


def check_manifest_v3(manifest, root, problems):
    """plugin.json rules for schema 3. Returns (referenced, script_paths, view) like check_manifest."""
    reader = _Schema3(manifest, problems)
    view = reader.read()
    referenced, script_paths = check_manifest(view, root, problems)
    return referenced | reader.referenced, (script_paths | reader.scripts) - {PROGRAM_PLACEHOLDER}, view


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
        if is_schema3(manifest):
            referenced, script_paths, data_manifest = check_manifest_v3(manifest, root, problems)
        else:
            referenced, script_paths = check_manifest(manifest, root, problems)
            data_manifest = manifest
        plugin_id = manifest.get("id") if isinstance(manifest, dict) else None
        check_data_files(root, data_manifest, problems)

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
