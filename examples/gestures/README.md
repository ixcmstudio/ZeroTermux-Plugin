# Gestures and toolbar (example)

A schema 3 example that is not published to the plugin market. It uses two experimental terminal regions with static data and no program.

| Key | Region | What it does |
| --- | --- | --- |
| `terminalGestures` | `terminal.gesture@1` | `swipe-down` sends `clear` and Enter (`send-text`, `"clear\r"`) |
| `terminalToolbar` | `terminal.toolbar@1` | Adds a "Paste" item at the front of the toolbar (`host-command` `paste`) |

Only fixed host actions are used (6.5). The text sent by `send-text` is written as the user's own input and goes through `session.input@1` like typing.

The gesture set (`tap`, `double-tap`, `long-press`, `swipe-left`, `swipe-right`, `swipe-up`, `swipe-down`, `pinch`) has no finger count, so a three-finger swipe cannot be declared. The example binds the plain `swipe-down`, which replaces its default action while the plugin is applied. The app already has its own paste item; the added one only shows `add`.

## Check

```sh
python3 tools/check.py examples/gestures
python3 tools/hostsim.py examples/gestures --steps examples/gestures/steps.json --command sh
```

`check.py` reports no format errors (only the publishing intake items). The simulator does not start a program for this plugin and does not apply gestures or toolbar changes, so it only loads the manifest and replays one sleep step. The behavior needs the development build of the app.
