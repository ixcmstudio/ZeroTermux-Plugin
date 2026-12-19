# SU passthrough (io.github.askaeth.su-passthrough)

Shows how root answers in the Termux environment and adds su paths the app
should pass through to the kernel.

## What it does

Termux environments already pass the built-in Android su locations through
PRoot to the kernel, so `su` works without any setup. This plugin covers what
that fixed list cannot know:

- **Plugin details → Settings** or **Terminal → More → SU passthrough** opens
  the page. It runs `su` in the environment and shows whether it is
  authorized and which root manager answered (Magisk, Magisk Alpha,
  Kitsune Mask, KernelSU, KernelSU Next, SukiSU, BakaSU, KOWSU, MKSU, RKSU,
  KazeSU, FinaSU, YukiSU, SakiSU, APatch, Aster, FolkPatch).
- The manager is named from the `id` output, the root shell's manager
  package directories under `/data/data`, the `/data/adb` markers and the
  `ksud`, `magisk` and `apd` version lines, so a manager whose package is
  hidden from the app is still recognized.
- **Custom su paths** adds entries the app should also pass through, for a
  manager whose su lives somewhere else. The path is the one on the device
  (`/system/bin/su` style), not the path inside the Termux environment.
- Each entry in the list is removed by tapping it and confirming.
- **Check again** runs the probe a second time, for example after granting
  root in the manager's dialog.

The app reads the custom paths when it starts a Termux session, so a change
applies to sessions opened afterwards; sessions already running keep their
environment.

## Files changed

- `/data/data/com.termux/files/home/.termux/su-passthrough` (the environment's
  own home, bound there by the app): one absolute path per line. The app
  appends every valid line to its built-in list for that environment. A line
  that is not absolute or contains whitespace, a colon or a control character
  is ignored by the app.

Before the first change the plugin copies the original file to
`$ZT_PLUGIN_DATA/su-passthrough.bak`. Writes go to a temporary file in the
same directory renamed over the target, and deleting the last entry removes
the file.

## Reverting

Remove every custom path in the page, or delete
`~/.termux/su-passthrough` by hand inside the Termux environment. The
built-in paths are part of the app and stay enabled. The backup in
`$ZT_PLUGIN_DATA/su-passthrough.bak` holds the file as it was before the
plugin first changed it.

## Limitations

- The plugin works only in Termux environments; it appears there and fails
  in other environments.
- Root access is checked by running `su`, so the root manager's authorization
  dialog appears on the first check if the environment is not granted yet.
  Without a grant the page shows "Not authorized".
- The probe runs inside the root shell of the device, outside PRoot, so it
  lists the device's `/data/data` and `/data/adb` locations. A manager that
  leaves none of these markers and no version line is shown as "Not
  detected" while `su` still works; its su paths can be added by hand.

## Manual testing

```sh
export ZT_PROTOCOL=2 ZT_KIND=ui.load ZT_LOCALE=en \
  ZT_OS_ID=termux ZT_OS_ID_LIKE= ZT_OS_VERSION_ID= \
  ZT_RUNTIME=termux ZT_ROOT=0 \
  ZT_PLUGIN_DIR=$PREFIX/opt/zerotermux/plugins/io.github.askaeth.su-passthrough \
  ZT_PLUGIN_DATA=$PREFIX/var/lib/zerotermux/plugins/io.github.askaeth.su-passthrough \
  ZT_PLUGIN_LIB=$PREFIX/opt/zerotermux/lib/zt.sh
printf '{"protocol":2,"kind":"ui.load","values":{}}' | sh "$ZT_PLUGIN_DIR/scripts/su.sh"
```

`ui.event` additionally needs `ZT_VALUE_component`: `refresh` checks again,
`add` reads the path from the request JSON, and `customPaths` reads the tapped
row from `ZT_VALUE_item`:

```sh
printf '{"protocol":2,"kind":"ui.event","values":{"component":"add","event":"submit","values":{"path":"/system/bin/su"}}}' \
  | ZT_KIND=ui.event ZT_VALUE_component=add sh "$ZT_PLUGIN_DIR/scripts/su.sh"
```

The script writes into `/data/data/com.termux/files/home/.termux`, so run it
in a Termux environment or use a copy with that path changed.
