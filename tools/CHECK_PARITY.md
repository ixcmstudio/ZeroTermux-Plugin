# check.py and the app: rule correspondence

`tools/check.py` must reach the same verdict as the app's installer on every package.
This file lists each app rule next to the check.py function that implements it, so a
comparison test can be built from it, and records where check.py only warns or reports repository intake requirements.

App sources (ZeroTermux-Next, `app/src/main/java/dev/zerotermux/`):

- `plugins/data/PluginManifestParser.kt` (manifest)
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
| `schema` present, integer, equals 2 | `read_schema` | Same. A float such as 2.0 is rejected by both |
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

## Rules only in the app (no package content to check)

- The version gate: `schema` above 2 or `minAppVersion` above the running app returns `NewerAppRequired` before strict validation.
- Dependency resolution against installed plugins and the download list.
- Signature and integrity checks (`PluginIntegrity`).
- org.json leniency (comments, unquoted keys, single quotes) that Python's `json` module rejects. check.py rejecting such a file is the safe direction.

## Keeping this in sync

When the app's parser changes, update `tools/check.py`, add or change a case in
`tools/tests/cases/`, and update the row above in the same change. The sets that are copied
by hand are `ICON_NAMES`, `HOOK_EVENTS`, `SPECIAL_CAPABILITIES`, `PACKAGE_MANAGERS` and
`CONTRIBUTE_KEYS`.
