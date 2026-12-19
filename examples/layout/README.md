# Keys on top layout (example)

A schema 3 example that is not published to the plugin market. It provides one terminal layout (`terminal.layout@1`, experimental) that moves the extra keys row to the top and leaves out the session tab strip.

| File | What it shows |
| --- | --- |
| `plugin.json` | `intercepts` with `terminal.layout@1`, `may: ["modify-result"]`, `experimental: true`; `contributes.terminalLayouts` |
| `layouts/keys-top.json` | A `terminal-layout@1` document: a `column` with `keys`, `toolbar`, `statusLines` and a `terminal` that takes the rest (`weight: 1`) |

The layout uses nodes from section 6.1 of the protocol only. It has exactly one `terminal` leaf outside `tabs`, no `sessionTabs`, and no `followKeyboard` (the keys row is not the last child). There is no `landscape`, so portrait is used in both orientations. The app does not check that a back, session or menu item exists (6.2); this layout keeps the toolbar, which carries them.

Installing the plugin does not change the terminal. The user selects "Keys on top" in the terminal layout options.

## Check

```sh
python3 tools/check.py examples/layout
python3 tools/hostsim.py examples/layout --steps examples/layout/steps.json --command sh
```

`check.py` reports no format errors (only the intake items that apply to publishing: directory name and LICENSE). The layout is static data and the plugin has no program, so the simulator only loads the manifest and replays one sleep step; it does not draw layouts. Drawing and the selection option need the development build of the app.
