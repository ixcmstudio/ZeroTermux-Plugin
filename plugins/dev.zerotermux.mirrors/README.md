# Package mirrors (dev.zerotermux.mirrors)

Chooses the package mirror for a Linux environment: lists the mirrors
the plugin knows, measures their response time and switches the
environment's package configuration to the mirror you pick.

## What it does

- Environment details → Plugins → **Package mirrors** opens a list of
  mirrors sorted by measured response time. The mirror the environment
  currently uses is preselected.
- After you confirm, the plugin rewrites the distribution's package
  configuration, then refreshes the package index in the background and
  reports progress. The new mirror takes effect immediately for package
  operations.
- The environment details page shows the current mirror in an info row.
- The measurement sends one HTTP request per mirror (8 seconds timeout,
  at most a dozen in parallel); unreachable mirrors are listed last and
  still selectable.

## Mirror list

The lists live in `data/mirrors/<os>.txt`, one mirror per line:

```
<id>|<region>|<label>|<key>=<value> ...
```

`<os>` is the os-release `ID`; environments whose `ID` has no file fall
back to each word of `ID_LIKE` (for example `archarm` uses `arch.txt`,
`opensuse-*` uses `opensuse.txt`). The script resolves the file at run
time from `ZT_OS_ID`/`ZT_OS_ID_LIKE`.

Keys depend on the package family:

| Family | Distributions | Key | Meaning |
| --- | --- | --- | --- |
| apt | Debian, Ubuntu, Kali | `repo=` | mirror base URL; the authority replaces the one in every deb URI, the path is kept |
| pacman | Arch Linux ARM | `server=` | `Server =` template for `/etc/pacman.d/mirrorlist` (`$repo`/`$arch` kept literal) |
| apk | Alpine | `main=`/`community=` | repository URLs; `@V@` becomes the release directory (`v3.25`) |
| dnf | Fedora, Rocky, openEuler | `root=` | URL prefix swapped into `baseurl=`/`gpgkey=`; Fedora also has a `metalink` entry that restores the stock metalink configuration |
| zypper | openSUSE | `root=` | same prefix swap in zypper `.repo` files |
| xbps | Void | `root=` | URL prefix swapped into `repository=` lines |
| termux | Termux | `main=` | the deb line written to `sources.list`; mirrors come from `$PREFIX/etc/termux/mirrors/` at run time, not from a data file |

The mirror sets follow the [LinuxMirrors](https://github.com/SuperManito/LinuxMirrors)
project's data (MIT license); `repo=`/`root=` values point at each
mirror's distribution root. To add a mirror, append a line to the
matching file — the script only needs the keys its family uses.

## Files changed

- Debian/Ubuntu/Kali: `/etc/apt/sources.list` and
  `/etc/apt/sources.list.d/*` — the mirror authority in every deb URI
- Arch: `/etc/pacman.d/mirrorlist` — rewritten with the chosen server
- Alpine: `/etc/apk/repositories` — rewritten with the mirror's
  `main`/`community` URLs
- Fedora/Rocky/openEuler: `.repo` files under `/etc/yum.repos.d`,
  `/etc/dnf/repos.d`, `/usr/share/dnf*/repos.d`, `/usr/lib*/dnf*/repos.d`
- openSUSE: `.repo` files under `/etc/zypp/repos.d`
- Void: `/etc/xbps.d/*-repository-*.conf` (copied from
  `/usr/share/xbps.d/` when absent)
- Termux: `$PREFIX/etc/termux/chosen_mirrors` symlink and the deb URIs in
  `$PREFIX/etc/apt/sources.list` rewritten to the mirror's `MAIN`
- package index — refreshed by the distribution's package manager

Before the first change the plugin copies the original files into
`$ZT_PLUGIN_DATA/backup/`; a failed switch restores them automatically.

## Reverting

Pick another mirror (the stock/official entry is always in the list), or
restore by hand from `$ZT_PLUGIN_DATA/backup/` — it holds a one-time
pristine copy of every file the plugin touches. For Termux, deleting
`$PREFIX/etc/termux/chosen_mirrors` restores the default mirror.

## Manual testing

```sh
export ZT_PROTOCOL=2 ZT_KIND=panel.load ZT_LOCALE=en \
  ZT_OS_ID=debian ZT_OS_ID_LIKE=debian ZT_OS_VERSION_ID=13 \
  ZT_RUNTIME=proot ZT_ROOT=1 \
  ZT_PLUGIN_DIR=/opt/zerotermux/plugins/dev.zerotermux.mirrors \
  ZT_PLUGIN_DATA=/var/lib/zerotermux/plugins/dev.zerotermux.mirrors \
  ZT_PLUGIN_LIB=/opt/zerotermux/lib/zt.sh
sh "$ZT_PLUGIN_DIR/scripts/mirrors.sh" < /dev/null
```

`panel.submit` additionally needs `ZT_VALUE_item=<mirror id>` (the `id`
field of an item returned by `panel.load`); `info` uses
`scripts/mirrors-info.sh`.
