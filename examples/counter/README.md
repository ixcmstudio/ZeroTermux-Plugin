# Session counter (example)

A small schema 3 example that is not published to the plugin market. It shows
one resident program using the main parts of protocol 3:

| Part | Where | What it shows |
| --- | --- | --- |
| Program | `contributes.program`, `bin/main.sh`, `main.py` | A resident Python process, started on `environment.started` |
| Storage | `storage/get`, `storage/set` | The count survives restarts and updates (`storage` capability) |
| Event subscription | `on_event("session.list")`, `event/subscribe` | Counts `opened` changes (`read-sessions` capability) |
| Observation | `intercepts`: `session.open@1` with `observe` | Calls `hook/next` unchanged and writes a log line |
| Surface update | `surface/update` on `terminal.status@1` | Shows the count in the status line |
| Page update | `ui/load`, `ui/update`, `ui/event` on `pages/counter.json` | The page shows the count; Reset sets it to 0 |
| Settings row | `settingsEntries` with `kind: page`, `settings` | Opens the page from the settings list and from the plugin's detail page |

## Files

- `plugin.json`: the schema 3 manifest. It lists every interception and both capabilities the program uses.
- `bin/main.sh`: the launcher. The host starts programs with `/bin/sh`, so this hands over to `python3`. It sets `PYTHONDONTWRITEBYTECODE`, because the package directory is read-only and a `__pycache__` written there would make the app disable the plugin on restart.
- `main.py`: the program. It imports the Python SDK from `lib/`.
- `lib/zerotermux.py`: a copy of the Python SDK, `sdk/python/zerotermux.py` in the
  ZeroTermux-Next repository. The package carries it, so the plugin runs on a device
  without the repository. Keep the copy identical to the SDK when the SDK changes.
- `pages/counter.json`: the page components.
- `steps.json`: the steps for the host simulator.

## Install on a device

Build the package from the repository root, then copy it to the device:

```sh
python3 tools/pack.py examples/counter
```

This writes `build/dev.zerotermux.example.counter-1.0.1.ztplugin`. In the
development build of the app, open the plugin page, choose "Add plugin" in the
top bar, then "Install from file" and pick that file. The install confirmation
lists the capabilities (storage, read sessions) and the interceptions. Open the
plugin's detail page to reach the counter page. The program needs `python3`,
which is declared under `requires`.

## Run it with the host simulator

From the repository root:

```sh
python3 tools/hostsim.py examples/counter --steps examples/counter/steps.json
```

The simulator starts the program with `/bin/sh` by default. On Windows, where
`/bin/sh` does not exist, add `--command sh` to use the shell from Git for Windows.

The steps are: open the page, send two `session.list` opened events around one
title change and one `session.open@1` interception, press Reset, then send one
more opened event. The simulator prints each step's result and the simulated
host state (storage, surfaces, logs, calls).

The simulator starts the program on the first step, so `environment.started`
activation is not exercised here. Events are delivered asynchronously, so
`steps.json` waits 0.3 seconds after each step.

## Verification

Run on the protocol 3 branch with the command above. Expected and observed:

1. `ui/load` opens the page with `count: "0"`.
2. The first `opened` event sets the count to 1. Status line: "Sessions opened: 1". The page receives `ui/update` with `count: "1"`.
3. The `session.open@1` interception is observed: `hook/next` runs, and the log holds `session opened` with `origin: person`.
4. A `title` change is ignored. No host call is made.
5. The second `opened` event sets the count to 2.
6. Reset (`ui/event` with component `reset`) sets the count to 0 and pushes the value to the page and the status line.
7. A third `opened` event sets the count to 1.

Final storage: `plugin.opened = 1`. The handshake took about 1.7 seconds on the
Windows machine used for this run, including the first Python start.

The same run was repeated and gave the same storage result. Before a lock was
added around the count, the Reset request and a session event could interleave
their read and write, and the final count was wrong (2 instead of 1). The
program now updates the count under one lock.

Other checks on the same branch: `tools/test_hostsim.py` (35 tests, 3 skipped)
and the Python SDK tests (9 tests) pass. `tools/check.py` reports no format
errors for this manifest. It reports two intake items that apply to publishing
only: the directory name does not match the plugin id, and there is no LICENSE file.

Not exercised here: the `ui/closed` notification, `environment.started`
activation, and the `terminal.status@1` line shape. That shape comes from the
app's region contract, which is not in this repository.

## Limits

- The example is for reading, for the simulator, and for trying the protocol 3
  features on a device. It is not published to the plugin market.
- Texts are in English and Chinese only. The other interface languages are not provided.
