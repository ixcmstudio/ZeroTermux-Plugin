#!/usr/bin/env python3
"""Fetch the official mirror lists behind plugins/dev.zerotermux.mirrors.

The plugin ships no runtime network access: data/mirrors/*.txt is curated
by hand from the lists below. Run this script to refresh the upstream
snapshots, then re-pick entries per plugins/dev.zerotermux.mirrors/README.md
("Updating the mirror data").

Usage: python3 tools/update-mirrors.py [output-dir]

Writes one file per source into <output-dir> (default: mirrors-upstream/):

  debian.txt       https://www.debian.org/mirror/list  (country -> URL)
  ubuntu-ports.txt Ubuntu ports mirror list (launchpad API)
  kali.txt         https://www.kali.org/docs/community/kali-linux-mirrors/
  alpine.txt       https://dl-cdn.alpinelinux.org/alpine/MIRRORS.txt
  archlinuxarm.json https://archlinuxarm.org/data/mirrors/list (POST)
  fedora/          mirrors.fedoraproject.org metalink per country
  rocky.txt        mirrors.rockylinux.org mirrorlist per country
  opensuse.txt     download.opensuse.org mirror list page
  openeuler.json   https://openeuler.org/api/mirrors/?mirrorstats=true
  void.txt         https://xmirror.voidlinux.org/
"""

import json
import os
import sys
import urllib.request

FEDORA_COUNTRIES = (
    "US CA MX BR AR CL CO PE UY DE FR GB NL SE NO FI DK PL ES IT CH AT BE "
    "CZ GR PT RO HU IE IS UA JP KR CN TW HK SG IN ID MY TH VN PH IR SA AE "
    "IL TR KZ UZ AZ GE AM AU NZ ZA KE MA EG NG"
).split()
ROCKY_COUNTRIES = FEDORA_COUNTRIES

SOURCES = {
    "debian.txt": "https://www.debian.org/mirror/list",
    "kali-mirrorlist.html": "https://www.kali.org/docs/community/kali-linux-mirrors/",
    "alpine.txt": "https://dl-cdn.alpinelinux.org/alpine/MIRRORS.txt",
    "openeuler.json": "https://openeuler.org/api/mirrors/?mirrorstats=true",
    "void.html": "https://xmirror.voidlinux.org/",
    "opensuse.html": "https://download.opensuse.org/app/search",
}


def fetch(url, data=None, timeout=30):
    req = urllib.request.Request(url, data=data)
    req.add_header("User-Agent", "zerotermux-plugin-mirrors/1.0")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "mirrors-upstream"
    os.makedirs(out, exist_ok=True)

    fedora_dir = os.path.join(out, "fedora")
    rocky_path = os.path.join(out, "rocky-mirrorlist.txt")
    os.makedirs(fedora_dir, exist_ok=True)

    for name, url in SOURCES.items():
        try:
            body = fetch(url)
        except Exception as e:  # keep going; report at the end
            print(f"FAIL {name}: {e}", file=sys.stderr)
            continue
        with open(os.path.join(out, name), "wb") as f:
            f.write(body)
        print(f"OK   {name} ({len(body)} bytes)")

    try:
        body = fetch("https://archlinuxarm.org/data/mirrors/list", data=b"{}")
        with open(os.path.join(out, "archlinuxarm.json"), "wb") as f:
            f.write(body)
        print(f"OK   archlinuxarm.json ({len(body)} bytes)")
    except Exception as e:
        print(f"FAIL archlinuxarm.json: {e}", file=sys.stderr)

    with open(rocky_path, "wb") as rocky:
        for cc in ROCKY_COUNTRIES:
            url = (
                "https://mirrors.rockylinux.org/mirrorlist?"
                f"arch=aarch64&repo=BaseOS-10.3&country={cc}"
            )
            try:
                body = fetch(url).decode("utf-8", "replace")
            except Exception as e:
                print(f"FAIL rocky {cc}: {e}", file=sys.stderr)
                continue
            for line in body.splitlines():
                if line.startswith("http"):
                    rocky.write(f"{cc} {line}\n".encode())
        print(f"OK   rocky-mirrorlist.txt")

    for cc in FEDORA_COUNTRIES:
        url = (
            "https://mirrors.fedoraproject.org/metalink?"
            f"repo=fedora-45&arch=aarch64&country={cc}"
        )
        try:
            body = fetch(url)
        except Exception as e:
            print(f"FAIL fedora {cc}: {e}", file=sys.stderr)
            continue
        with open(os.path.join(fedora_dir, f"{cc}.xml"), "wb") as f:
            f.write(body)
    print(f"OK   fedora/ ({len(FEDORA_COUNTRIES)} files)")

    print(
        "\nNext: re-pick entries per plugins/dev.zerotermux.mirrors/README.md "
        "(\"Updating the mirror data\"), verify each candidate serves its "
        "repo path over https, then bump the fetch date in the data files."
    )


if __name__ == "__main__":
    main()
