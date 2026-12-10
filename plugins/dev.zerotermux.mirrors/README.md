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
`opensuse-*` uses `opensuse.txt`, `rocky` uses `rocky.txt`). The script
resolves the file at run time from `ZT_OS_ID`/`ZT_OS_ID_LIKE`.

`<region>` uses a fixed vocabulary so the panel can group entries:
`global`, `asia`, `europe`, `north-america`, `south-america`, `africa`,
`oceania`. Transcontinental countries are assigned to their primary
continent (Russia and Turkey to `asia`). Entries are sorted by measured
latency, so no single region fills the first screen; mirrors located in
China are tagged `asia` like every other Asian mirror and never exceed
the average count of the other regions in the same file.

Keys depend on the package family:

| Family | Distributions | Key | Meaning |
| --- | --- | --- | --- |
| apt | Debian, Ubuntu, Kali | `repo=` | mirror base URL (`scheme://authority[/path]`); it replaces the one in every deb URI, the path is kept |
| pacman | Arch Linux ARM | `server=` | `Server =` template for `/etc/pacman.d/mirrorlist` (`$repo`/`$arch` kept literal) |
| apk | Alpine | `main=`/`community=` | repository URLs; `@V@` becomes the release directory (`v3.25`) |
| dnf | Fedora, Rocky, openEuler | `root=` | URL prefix swapped into `baseurl=`/`gpgkey=`; Fedora has a `metalink` entry and Rocky a `mirrorlist` entry that restore the stock configuration |
| zypper | openSUSE | `root=` | same prefix swap in zypper `.repo` files |
| xbps | Void | `root=` | URL prefix swapped into `repository=` lines |
| termux | Termux | `main=` | the deb line written to `sources.list`; mirrors come from `$PREFIX/etc/termux/mirrors/` at run time, not from a data file |

To add a mirror, append a line to the matching file — the script only
needs the keys its family uses.

## Mirror data provenance

Every data file is curated by hand from the distribution's official
mirror list; the plugin never fetches mirror data at run time. Each
file header records its source and fetch date (all lists fetched
2026-12-10):

| File | Official list |
| --- | --- |
| `debian.txt` | https://www.debian.org/mirror/list |
| `ubuntu.txt` | Ubuntu ports mirror list (Launchpad `ubuntu-ports/+archivemirrors`); only mirrors verified to serve `/ubuntu-ports` |
| `kali.txt` | https://www.kali.org/docs/community/kali-linux-mirrors/ |
| `alpine.txt` | https://dl-cdn.alpinelinux.org/alpine/MIRRORS.txt |
| `arch.txt` | https://archlinuxarm.org/mirrors/ plus verified `/archlinuxarm` carriers |
| `fedora.txt` | https://mirrors.fedoraproject.org metalink (`repo=fedora-45`, `arch=aarch64`, per-country queries) |
| `rocky.txt` | https://mirrors.rockylinux.org/mirrorlist (`arch=aarch64`, `repo=BaseOS-10.3`, per-country queries) |
| `opensuse.txt` | https://download.opensuse.org mirror list |
| `openeuler.txt` | https://openeuler.org/api/mirrors/?mirrorstats=true (enabled https mirrors only) |
| `void.txt` | https://xmirror.voidlinux.org |

Notes on specific lists:

- `ubuntu.txt`: the official Ubuntu ports list is heavily China-based
  and the Launchpad mirror API was unreachable at fetch time, so the
  file keeps only mirrors verified to serve `/ubuntu-ports` over https.
- `openeuler.txt`: the official list is also China-heavy; China entries
  are capped so they do not exceed the average of the other regions.
- `arch.txt`: the official Arch Linux ARM list contains only geo
  subdomains of `mirror.archlinuxarm.org`, which serve http only (the
  https certificate does not match the name); the remaining entries are
  third-party carriers verified to serve `/archlinuxarm/aarch64`.
- `debian.txt`: the official `ftp.*.debian.org` country aliases serve
  http only and are kept as `http` entries; every other entry is https.

## Updating the mirror data

1. Run `python3 tools/update-mirrors.py [out-dir]` to download fresh
   copies of every official list (Debian, Ubuntu ports, Kali, Alpine,
   Arch Linux ARM, Fedora metalink per country, Rocky mirrorlist per
   country, openSUSE, openEuler, Void) into `mirrors-upstream/`.
2. For each distribution, pick mirrors that are usable (https preferred;
   the exceptions documented above), cover every region the official
   list has, and keep China-located entries at or below the average
   count of the other regions.
3. Verify each candidate serves its repository path (for example
   `https://<mirror>/debian/dists/<suite>/InRelease`,
   `.../ports/aarch64/tumbleweed/repo/oss/repodata/repomd.xml`) before
   adding it; drop mirrors that fail.
4. Update the fetch date in each file's header comment and in the
   provenance table above.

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
