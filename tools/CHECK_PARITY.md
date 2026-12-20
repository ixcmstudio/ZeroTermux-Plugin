# check.py and the app: rule correspondence

`tools/check.py` must reach the same verdict as the app's installer on every package.
This file lists each app rule next to the check.py function that implements it, so a
comparison test can be built from it, and records where check.py only warns or reports repository intake requirements.

App sources (ZeroTermux-Next, `app/src/main/java/dev/zerotermux/`):

- `plugins/data/PluginManifestParser.kt` (manifest, schema 2)
- `plugins/data/PluginManifestParserV3.kt`, `plugins/PluginManifestSchema3.kt` (manifest, schema 3)
- `region/RegionContracts.kt` and the contracts in `doc/schema/regions/` of ZeroTermux-Next (region names and behaviors)
- `plugins/data/PluginDataFiles.kt` (color schemes, key layouts, panel schemas)
- `plugins/data/PluginPages.kt` (page files)
- `plugins/data/PluginPackages.kt` (package checks), `common/PathIcon.kt` (icon)
- `plugins/PluginManifest.kt`, `PluginVersion.kt`, `PluginRequires.kt`, `PluginIcon.kt`,
  `host/PluginHostCall.kt` (id patterns, enumerations)

## Contract

check.py groups its findings in three tiers, printed separately:

- **Format errors** (printed as plain lines). Rules the app enforces. These alone decide parity.
- **Intake requirements** (printed with the prefix `intake requirement:`). Repository rules
  the app does not check. They fail the run but are not part of parity.
- **Warnings** (printed with the prefix `warning:`). Things the app accepts or ignores but that
  are very likely mistakes. They never change the exit status.

For every package P:

1. The app rejects P if and only if check.py reports at least one format error.
2. Intake requirements and warnings are ignored by the comparison.

Where a rule is looser in the app than the documentation, check.py follows the app for the
verdict and emits a warning. The cases carrying `warnings` in `tools/tests/cases/` pin that.

## Comparison test (to build once the app side can load a package from a directory)

`tools/tests/cases/*.json` are fixed cases. Each has `manifest` (the full plugin.json),
`files` (extra package files; path to JSON value or string), `expect` (`"ok"` or format error
substrings) and optionally `warnings`, `intake` and `omit`. `tools/test_check_cases.py` shows
how a case is turned into a plugin directory (stub scripts for every `*.sh` path in the
manifest, plus README.md and LICENSE unless omitted).

The app-side test builds the same package in memory and runs, in this order:
`parsePluginManifest`, then the `validateDataFiles` steps (`PluginDataFiles.parseColorScheme`,
`parseKeyLayout`, `parsePanelSchema`, `PluginPages.parse`), plus the `referencedFiles`
existence check. Expected outcome per case:

| `expect` | App must |
| --- | --- |
| `"ok"` (with or without `warnings`, `intake`) | accept |
| list of substrings | reject |

The app-side pass uses `appVersionCode` at or above the manifest's `minAppVersion`.
The version gate (`NewerAppRequired`) is app state, not package content, and has no case.

## Rules

Column "check.py" names the function in `tools/check.py`. "Same" means the same verdict.

### JSON documents

| App rule | check.py | Notes |
| --- | --- | --- |
| `parseJsonDocument`: exactly one JSON value, nesting depth at most 100 (brackets inside strings do not count) | `read_json_text`, `exceeds_json_depth` | Same. Applied to plugin.json and every `.json` file in the package |
| Manifest must be a JSON object | `check_manifest` | Same |

### Manifest top level (`readManifest`)

| App rule | check.py | Notes |
| --- | --- | --- |
| `schema` present, integer, equals 2 (schema 3 goes to `check_manifest_v3`) | `read_schema`, `is_schema3` | Same. A float such as 2.0 is rejected by both |
| `id` string, `[a-z0-9][a-z0-9._-]{2,99}` and contains a dot | `check_manifest` | Same |
| `version` string, semantic versioning (no leading zeros, prerelease identifiers numeric without leading zero or alphanumeric, optional build metadata) | `SEMVER_RE` | Same |
| `minAppVersion` integer within the 32-bit range | `read_int` | Same; a value below 1 is only a warning |
| `name`, `summary`, `description` text objects | `read_text` | See text objects |
| `developer`, `license` non-blank strings | `check_manifest` | Same |
| `source` https URL with a host | `is_https_url` | Same for ordinary URLs; Java `URI` parsing edge cases are approximated |
| `feedback` optional https URL | `check_manifest` | Same |
| `icon` optional package path | `read_optional_path` | Path rule is the same. The icon file itself only produces warnings, see below |
| `environments` optional array of strings, each non-blank after trimming | `read_environments` | Same; a word that is not an os-release id (`[A-Za-z0-9][A-Za-z0-9._-]*`) is only a warning |
| `capabilities` optional array of strings; allowed `network`, `modify-files`, `background`, `modify-environment`, `notify`, `clipboard`, `share`, `open`, `pick-file`, `save-file`, `vibrate` | `read_capabilities`, `CAPABILITIES`, `SPECIAL_CAPABILITIES` | Same |
| `requires` object; `root` boolean; `commands` array of objects with non-blank `name` and object `packages`; package keys `apt`, `apk`, `pkg`, `pacman`, `dnf`, `zypper`, `xbps`; values non-blank strings | `read_requires` | Same; an empty `packages` object is only a warning |
| `dependencies` optional array; each `id` a plugin id other than the plugin itself, no duplicates; `minVersion` semantic version | `read_dependencies` | Same |
| `exports` optional array; each entry has a contribution `id` (unique) and a package path `script` | `read_exports` | Same |
| `settings` optional string naming a panel or page | `check_manifest` | Same |
| `contributes` optional object | `check_contributions` | Same; unknown keys under `contributes` are only warned about (the app ignores them) |

### Text objects (`readText`, `parseLocalized`, `PluginPages.readText`)

| App rule | check.py | Notes |
| --- | --- | --- |
| Value is an object; every language value is a string; a tag is not blank | `check_text_object` | Same |
| An `en` key (any letter case) with non-blank text | `check_text_object` | Same |
| Any non-blank tag, any string value | `check_text_object` | Same; a tag that is not BCP 47 shaped (`LOCALE_KEY_RE`) or an empty non-en text is only a warning |

### Contributions (`readContributions` and the per-key readers)

Every contribution list must be an array of objects. Ids use `[a-z0-9_-]{1,100}` and are unique within their list.

| Key | App reader | check.py | Rules |
| --- | --- | --- | --- |
| `panels` | `readPanels` | `check_contributions` | `id`, `title`, `schema` path, `script` path, optional `run`, optional `info` text |
| `pages` | `readPages` | `check_contributions` | Same as panels with `file`; a page id may not repeat a panel id |
| `terminalActions` | `readTerminalActions` | `read_terminal_actions`, `read_action_target` | Exactly one of `script` or `panel`; `panel` names a panel or page; `kind` is `action` or `toggle`; `toggle` needs `script`; `title`; optional `run`, `icon` |
| `environmentActions` | `readEnvironmentActions` | `read_environment_actions` | As terminal actions without `kind` and `icon` |
| `colorSchemes`, `extraKeys` | `readColorSchemes`, `readExtraKeys`, `readDataSource` | `check_contributions` | `name` text; exactly one of `file` or `script` (presence decides) |
| `extraKeyAdditions` | `readExtraKeyAdditions`, `readExtraKeySpec` | `read_extra_key_specs`, `read_key_display` | `name` text; `keys` non-empty array of `text` (trimmed, non-blank, at most 64 UTF-16 units, no control characters), `script` (path, label and/or icon, optional run) or `page` (known page or panel, label and/or icon) |
| `infoRows` | `readInfoRows` | `check_contributions` | `label` text, `script` path |
| `runtimes` | `readRuntimes` | `check_contributions` | `name` text; `create`, `start`, `stop`, `status` paths |
| `backgroundTasks` | `readBackgroundTasks` | `check_contributions` | `everyMinutes` integer at least 15; `title`; `script` |
| `services` | `readServices` | `check_contributions` | `name` text, `script` path |
| `mcpTools` | `readMcpTools` | `check_contributions` | `name` matching `[A-Za-z0-9_-]{1,64}`; `description` text; `inputSchema` object; `script`; `permission` required, one of `read`, `operate`, `delete` |
| `hooks` | `readHooks` | `check_contributions` | Object whose keys are `environment.created`, `environment.beforeStart`, `environment.started`, `environment.beforeStop`, `session.opened`; values are package paths |
| `shortcuts` | `readShortcuts` | `check_contributions` | `title` text; `target` names a panel, page, terminal action or environment action; optional `icon` |
| `onBoot` | `readOnBoot` | `check_contributions` | optional `title` text; `script` path |
| `secrets` | `readSecrets` | `check_contributions` | `name` (contribution id format, unique) and `description` text |
| `terminalStatus` | `readTerminalStatus` | `check_contributions` | Object with a `script` path |

Other shared rules:

| App rule | check.py | Notes |
| --- | --- | --- |
| Package path: non-blank, no leading `/`, no backslash, no empty, `.` or `..` segments | `check_path` | Same; a drive-letter prefix such as `C:x` is only a warning |
| `run` is `background` or `session` | `read_run_mode` | Same |
| Icon names are the app's `PluginIcon` wire names | `ICON_NAMES` | Same. Keep in sync with `PluginIcon.kt` |
| Explicit JSON null counts as absent | `present` | Same |
| Every file named by a path field exists in the package | `check_plugin_dir`, `referencedFiles` | Same set of fields, including `hooks`, `onBoot`, `terminalStatus`, `exports`, `services`, `mcpTools`, key-addition scripts and scripts of `colorSchemes`/`extraKeys` |
| Every problem is collected; no early exit | `Problems` | Same behaviour |

### Data files (`PluginDataFiles`, `validateDataFiles`)

| App rule | check.py | Notes |
| --- | --- | --- |
| Color scheme: object; `foreground`, `background` colors; optional `cursor`; `ansi` array of exactly 16 colors | `check_color_scheme` | Same; a color without the leading `#` is only a warning (the app strips an optional one) |
| Key layout: `{"rows": [...]}` or an array of rows; rows are arrays; at most 14 keys per row; keys are strings, trimmed non-blank, at most 64 UTF-16 units, no control characters; empty rows are dropped; at most 5 non-empty rows; at least one | `check_extra_keys` | Same |
| Panel schema: `kind` is `form` or `list`; a form has at least one field; field `key` matches `[A-Za-z0-9_-]{1,64}` and does not start with `__`; `label` text; `type` is `text`, `toggle` or `choice`; choice `options` entries have a non-blank `value` and a `label` text | `check_panel_schema` | Same; a malformed `submit`/`confirm` text, non-array `fields` on a list panel or `options`, and duplicate field keys are only warnings |
| Files are only content-checked when a contribution names them; script-sourced color schemes and key layouts are skipped | `check_data_files` | Same. The extra rule that every other `.json` file must parse is an intake requirement |

### Page files (`PluginPages`)

| App rule | check.py | Notes |
| --- | --- | --- |
| Top-level object with only `components`, a non-empty array | `check_page_schema` | Same |
| Component: object with string `type` from the 13 known types, only that type's keys, `id` matching `[A-Za-z0-9_-]{1,64}`, unique per page | `check_page_schema`, `PAGE_COMPONENT_KEYS` | Same |
| Per type: required and optional texts, numbers (finite), booleans, strings, string lists; `text` cannot be both `password` and `multiline`; `slider` needs `min` and `max` with `max` greater than `min` and `step` positive; `buttons` is non-empty with `label`, `icon`, `action` only; `radio`/`multiselect` options have only `value` (non-blank) and `label` | `check_page_component`, `check_page_options` | Same |
| Actions: `submit`, `back` (no other keys), `page` (target is a declared page or panel), `confirm` (`text` and a required inner `action`); required where the component needs one, optional on `list` | `check_page_action` | Same |
| Icons are app icon names | `read_icon_name` | Same |

### Package (`PluginPackages.inspectEntries`)

| App rule | check.py | Notes |
| --- | --- | --- |
| Entry names: no empty, `.` or `..` segments, no backslash, not absolute | `check_package_rules` | Same |
| No symbolic links | `check_package_rules` | Same |
| At most 2000 entries; 20 MiB per file; 50 MiB unpacked | `check_package_rules` | Same. The app counts directory entries too; `pack.py` writes none |
| `plugin.json` present at the package root | `check_plugin_dir` | Same |
| Plugin icon: 24x24 path-only SVG (`PathIcon`). The app logs a bad or missing icon and falls back to an initial | `check_icon` | Same; a missing or invalid icon file is only a warning |

## Intake requirements (repository rules, not app checks)

Listed in the output as `intake requirement:`. They are not compared with the app.

- The directory name equals the manifest `id`.
- `README.md` and `LICENSE` exist and are not empty (AGENTS.md, CONTRIBUTING.md).
- Scripts: LF endings, valid UTF-8, `sh -n`, and a grep for common bash-only constructs.
- Every `.json` file in the package that no manifest field names must still parse.

### Schema 3 (`PluginManifestParserV3`)

A manifest with `schema: 3` (or `3.0`) goes to `check_manifest_v3`. The app reads any number whose integer part is 3 (`3.5` too) as schema 3; check.py accepts only 3 and 3.0, so a `3.5` package is refused by check.py and read by the app. This is a known gap. As in the app, the schema 2
rules are not repeated: `_Schema3.build_view` makes the view the schema 2 parser reads (schema 2,
schema 3 capabilities replaced by `network`, `intercepts`, `hooks` and the new contributes keys
removed, every `program: true` handler replaced by `program/placeholder.sh`), and `check_manifest`
runs on it. The placeholder is dropped from the file checks. Schema 2 manifests are unchanged.

| App rule | check.py | Notes |
| --- | --- | --- |
| `minAppVersion` at least 6 (`SCHEMA3_MIN_APP_VERSION`) | `_Schema3.read` | Same |
| Top-level keys limited to the schema 3 set | `_Schema3.check_known_keys` | Same; `dependencies`, `exports` and `requires` items are checked for unknown keys too |
| `contributes.hooks` is refused | `_Schema3.check_known_keys` | Same; replaced by `intercepts` |
| Contributes keys: schema 2 keys plus `program`, `settingsEntries`, `terminalLayouts`, `terminalGestures`, `terminalKeyboard`, `terminalToolbar`, `terminalDecorations`; other keys refused | `_Schema3.check_known_keys` | Same; unknown keys are errors here, warnings in schema 2 |
| Item keys of each list, `extraKeyAdditions` keys by type, `terminalStatus` keys | `_Schema3.check_known_keys` | Same |
| Schema 3 capabilities `read-environments`, `read-sessions`, `storage`, `secrets`, `plugin-calls` | `_Schema3.build_view`, `SCHEMA3_CAPABILITIES` | Same; other capability words are checked by `read_capabilities` on the view |
| `contributes.secrets` needs the `secrets` capability | `_Schema3.check_secrets_capability` | Same |
| `program: true` items: at most one of `script`, `panel`; `run: session` refused; the list's `script` mandatory when not `program` | `_Schema3.resolve_handler` | Same |
| `contributes.program`: object, `script` path, `activation` at most 16 unique words, each `environment.started` or `region:<id>` of an intercept with no script | `_Schema3.read_program`, `activation_usable` | Same |
| `intercepts`: array of objects; keys `region`, `may`, `order`, `experimental`, `script`, `phases` | `_Schema3.read_intercepts` | Same |
| Region `name@major` (2 or 3 segments, lower camel, major 1 to 9999) | `parse_region_id`, `REGION_NAME_RE` | Same |
| Declaration checks: unknown region, unsupported major, empty `may`, behavior not offered, experimental not accepted, duplicate | `region_problem`, `read_intercepts` | Same. The contract table is copied from `doc/schema/regions/`; keep it in step |
| `may` words from the five behaviors, no repeats | `_Schema3.read_may` | Same |
| `phases`: needed with a script, not for streaming or surface regions; `before` for modify-args, cancel, replace; `after` for modify-result; notification regions use `after` only | `_Schema3.read_phases` | Same |
| An intercept with no script needs the program, or static data for a surface region | `_Schema3.check_program_handled` | Same |
| `engine`: only `js`, a string; needs the `script` it runs; only on regions of the streaming category (`session.input@1`, `session.output@1`) and only with `modify-args` or `cancel`; takes no `phases`; the script is checked for existence but not shell-linted | `_Schema3.read_engine`, `_Schema3.check_engine_entry`, `_Schema3.read_intercepts` | Same |
| An intercept with an engine needs a GPL-3.0 compatible `license`: one listed SPDX identifier, `A OR B` when either is listed, `A AND B` when both are; parentheses and `WITH` are refused | `_Schema3.check_engine_license`, `gpl_compatible_license`, `GPL_COMPATIBLE_LICENSES` | Same. The list is copied by hand from `GPL_COMPATIBLE_LICENSES` in `PluginManifestParserV3.kt` |
| `order`: early, normal or late | `_Schema3.read_intercepts` | Same |
| `exports`: `description` text, `inputSchema` and `outputSchema` objects | `_Schema3.read_exports_extras` | Same |
| `settingsEntries` (at most 16): `kind` page, toggle or action; page names a panel or page; exactly one handler for toggle and action | `_Schema3.read_settings_entries` | Same |
| `terminalLayouts`: `id`, `name` text, `file` path (referenced, must exist) | `_Schema3.read_layouts` | Same. The layout document itself is not checked here |
| `terminalGestures`: gestures from the eight names, no repeats; `selection.wordCharacters` at most 32 UTF-16 units, no control characters | `_Schema3.read_gestures` | Same |
| `terminalKeyboard`: key names matching the key syntax, no repeats; `showOnOpen` and `suggestions` booleans | `_Schema3.read_keyboard`, `TERMINAL_KEY_RE` | Same |
| `terminalToolbar`: `remove` and `move` ids and `after` ids match the id format; `add` at most 8, each with `label`, `action`, optional app icon | `_Schema3.read_toolbar` | Same |
| `terminalDecorations` (at most 32): `match` and `style` from their sets; `pattern` required for `pattern` and refused otherwise; pattern at most 256 UTF-16 units and a valid regex | `_Schema3.read_decorations`, `valid_decoration_pattern` | Pattern validity uses Python `re`, which is not Java regex; a pattern valid in one and not the other is a known gap |
| Terminal actions: `send-text` (1 to 1024 units), `run-action` (terminal action target), `open-page` (panel or page target), `host-command` (six names); other kinds refused | `_Schema3.action_at` | Same |
| Each new static key needs its region declared with `modify-result` (`RegionNotDeclared`) | `_Schema3.require_declared` | Same |
| A `program: true` item without a program in the manifest | `_Schema3.read` | Same |

## Host simulator

`tools/hostsim.py` does not run intercepts declared with `"engine": "js"`: the app's JavaScript
engine is not simulated, so it refuses such a plugin. Only check.py covers them.

## Rules only in the app (no package content to check)

- The version gate: `schema` above 3 or `minAppVersion` above the running app returns `NewerAppRequired` before strict validation.
- Dependency resolution against installed plugins and the download list.
- Signature and integrity checks (`PluginIntegrity`).
- org.json leniency (comments, unquoted keys, single quotes) that Python's `json` module rejects. check.py rejecting such a file is the safe direction.

## Keeping this in sync

When the app's parser changes, update `tools/check.py`, add or change a case in
`tools/tests/cases/`, and update the row above in the same change. The sets that are copied
by hand are `ICON_NAMES`, `HOOK_EVENTS`, `SPECIAL_CAPABILITIES`, `PACKAGE_MANAGERS`,
`CONTRIBUTE_KEYS`, and for schema 3 `REGION_CONTRACTS`, `SCHEMA3_CAPABILITIES`,
`TERMINAL_GESTURES`, `TERMINAL_HOST_COMMANDS`, `SCHEMA3_STATIC_KEYS` and `GPL_COMPATIBLE_LICENSES`.
