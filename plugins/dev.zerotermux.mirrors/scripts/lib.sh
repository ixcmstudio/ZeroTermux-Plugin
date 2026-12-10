# dev.zerotermux.mirrors shared helpers. Entry scripts source zt.sh first:
#   . "$ZT_PLUGIN_LIB"
#   . "$ZT_PLUGIN_DIR/scripts/lib.sh"
# POSIX sh only; user-visible strings go through zt_pick (ZT_LOCALE).
#
# Data files live in $ZT_PLUGIN_DIR/data/mirrors/<os>.txt, resolved by
# $ZT_OS_ID then each word of $ZT_OS_ID_LIKE (archarm -> arch, opensuse-* ->
# opensuse). Every line is: id|region|label|key=value ...
#   repo=    apt: scheme://authority swapped into deb URIs keeping their path
#   server=  pacman mirrorlist Server template ($repo/$arch stay literal)
#   main= community=  apk repository URLs, @V@ = release dir (v3.25)
#   root=    URL prefix swapped for repo=/repository= config values
#   metalink fedora pseudo-entry: restore the stock metalink configuration

MIRRORS_DIR="$ZT_PLUGIN_DIR/data/mirrors"
TERMUX_PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
TERMUX_ETC="$TERMUX_PREFIX/etc/termux"
CURL_TIMEOUT=8
BACKUP_DIR="$ZT_PLUGIN_DATA/backup"

# Runs a command with its chatter on standard error so protocol stdout
# carries only JSON lines and events.
pm() { "$@" 1>&2; }

# ---------- data files ----------

# Prints the data file for this environment, or nothing.
mirror_data_file() {
    case $ZT_OS_ID in termux) return 1 ;; esac
    _mdf="$MIRRORS_DIR/$ZT_OS_ID.txt"
    [ -f "$_mdf" ] && { printf '%s' "$_mdf"; return 0; }
    for _mdw in $ZT_OS_ID_LIKE; do
        _mdf="$MIRRORS_DIR/$_mdw.txt"
        [ -f "$_mdf" ] && { printf '%s' "$_mdf"; return 0; }
    done
    return 1
}

# Prints every data line for this environment (comments and blanks included).
mirror_entries() {
    _me_file=$(mirror_data_file) || return 1
    cat "$_me_file"
}

# Prints field $2 of data line $1: 1=id 2=region 3=label, or the k=v value.
mirror_field() {
    case $2 in
        id) printf '%s' "$1" | cut -d'|' -f1 ;;
        region) printf '%s' "$1" | cut -d'|' -f2 ;;
        label) printf '%s' "$1" | cut -d'|' -f3 ;;
        *)
            _mf_rest=$(printf '%s' "$1" | cut -d'|' -f4-)
            for _mf_pair in $_mf_rest; do
                case $_mf_pair in
                    "$2"=*) printf '%s' "${_mf_pair#*=}"; return 0 ;;
                esac
            done
            return 1 ;;
    esac
}

# Prints the id of the data entry whose $2 key matches $1 per url_matches_root.
entry_for_root() {
    _efr_url=$1 _efr_key=$2
    mirror_entries | while IFS= read -r _efr_line; do
        case $_efr_line in ''|\#*) continue ;; esac
        _efr_root=$(mirror_field "$_efr_line" "$_efr_key") || continue
        url_matches_root "$_efr_url" "$_efr_root" && {
            mirror_field "$_efr_line" id
            break
        }
    done
}

# ---------- backup / restore ----------

# Copies each path (file, symlink or directory tree) into $BACKUP_DIR under
# its absolute path, once per plugin data dir. Later calls are no-ops so the
# pristine state survives repeated switches.
plugin_backup() {
    [ -f "$BACKUP_DIR/.done" ] && return 0
    mkdir -p "$BACKUP_DIR" || return 1
    for _pb_p in "$@"; do
        _pb_dst="$BACKUP_DIR$_pb_p"
        if [ -d "$_pb_p" ]; then
            mkdir -p "$_pb_dst"
            (cd "$_pb_p" && find . \( -type f -o -type l \) | while IFS= read -r _pb_f; do
                mkdir -p "$_pb_dst/$(dirname "$_pb_f")"
                cp -a "$_pb_f" "$_pb_dst/$_pb_f" 2>/dev/null || true
            done)
        elif [ -f "$_pb_p" ] || [ -L "$_pb_p" ]; then
            mkdir -p "$(dirname "$_pb_dst")"
            cp -a "$_pb_p" "$_pb_dst" 2>/dev/null || true
        fi
    done
    : > "$BACKUP_DIR/.done"
    return 0
}

# Copies every backed-up file back to its absolute path.
plugin_restore() {
    [ -d "$BACKUP_DIR" ] || return 0
    (cd "$BACKUP_DIR" && find . \( -type f -o -type l \) ! -name .done | while IFS= read -r _pr_f; do
        _pr_t=${_pr_f#./}
        mkdir -p "$(dirname "/$_pr_t")" 2>/dev/null
        cp -a "$_pr_f" "/$_pr_t" 2>/dev/null || true
    done)
    return 0
}

# ---------- URI helpers ----------

# Prints scheme://authority of a URI.
uri_authority() {
    printf '%s' "$1" | sed -E 's|^([a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+).*|\1|'
}

# Prints authority without the scheme (host[:port]).
uri_host() {
    printf '%s' "$1" | sed -E 's|^[a-zA-Z][a-zA-Z0-9+.-]*://||; s|[/?#].*$||'
}

# Prints the first repository URI in apt sources files: deb/deb-src lines
# and deb822 URIs: lines, in file order.
apt_first_uri() {
    for _afu_f in "$@"; do
        [ -f "$_afu_f" ] || continue
        _afu_uri=$(awk '
            /^[[:space:]]*deb(-src)?[[:space:]]/ {
                for (i = 2; i <= NF; i++)
                    if ($i ~ /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//) { print $i; exit }
            }
            /^[[:space:]]*URIs:[[:space:]]*/ {
                line = $0; sub(/^[^:]*:[[:space:]]*/, "", line);
                gsub(/[[:space:]]+/, " ", line);
                n = split(line, parts, ",");
                for (i = 1; i <= n; i++) {
                    gsub(/^[[:space:]]+|[[:space:]]+$/, "", parts[i]);
                    if (parts[i] ~ /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//) { print parts[i]; exit }
                }
            }
        ' "$_afu_f" | head -n 1)
        [ -n "$_afu_uri" ] && { printf '%s' "$_afu_uri"; return 0; }
    done
    return 1
}

# All apt source files, one per line.
apt_source_files() {
    for _asf_f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list \
        /etc/apt/sources.list.d/*.sources; do
        [ -f "$_asf_f" ] && printf '%s\n' "$_asf_f"
    done
}

# ---------- latency measurement ----------

# probe_one <entry line>: prints the URL to measure for latency.
probe_one() {
    _po_rest=$(printf '%s' "$1" | cut -d'|' -f4-)
    _po_kv=
    for _po_pair in $_po_rest; do
        case $_po_pair in
            repo=*|server=*|main=*|community=*|root=*) _po_kv=$_po_pair; break ;;
            http://*|https://*) [ -z "$_po_kv" ] && _po_kv=url:$_po_pair ;;
        esac
    done
    case $_po_kv in
        repo=http*) printf '%s' "${_po_kv#repo=}" ;;
        server=*)
            _po_t=${_po_kv#server=}
            printf '%s' "$(printf '%s' "$_po_t" | sed -e 's/\$repo/core/g' -e 's/\$arch/aarch64/g')" ;;
        main=*|community=*)
            _po_t=${_po_kv#*=}
            case $_po_t in
                *@V@*) printf '%s' "$(printf '%s' "$_po_t" | sed "s/@V@/$(apk_version_dir)/g")" ;;
                *) printf '%s' "$_po_t" ;;
            esac ;;
        root=http*) printf '%s' "${_po_kv#root=}" ;;
        url:*) printf '%s' "${_po_kv#url:}" ;;
        *) return 1 ;;
    esac
}

# measure_url <url>: prints "<seconds> <http_code>" or fails.
# MM_TIMEOUT (default CURL_TIMEOUT) bounds each probe.
measure_url() {
    _mu_out=$(curl -sS -o /dev/null -m "${MM_TIMEOUT:-$CURL_TIMEOUT}" \
        -w '%{time_total} %{http_code}' "$1" 2>/dev/null) || return 1
    case $_mu_out in
        *" 000"|"") return 1 ;;
    esac
    printf '%s' "$_mu_out"
}

# measure_mirrors: emits "<latency>\t<entry line>" sorted fastest first.
# Entries without a probe URL (fedora's metalink pseudo-entry) sort first;
# unreachable mirrors get 999 and sort last but remain selectable.
measure_mirrors() {
    _mm_tmp=$(mktemp -d "${TMPDIR:-/tmp}/ztmir.XXXXXX") || return 1
    _mm_list="$_mm_tmp/list"
    : > "$_mm_list"
    all_entries | while IFS= read -r _mm_line; do
        case $_mm_line in ''|\#*) continue ;; esac
        printf '%s\n' "$_mm_line" >> "$_mm_list"
    done
    _mm_n=0
    while IFS= read -r _mm_line; do
        _mm_probe=$(probe_one "$_mm_line") || {
            printf '0.000 000\t%s\n' "$_mm_line"
            continue
        }
        _mm_out=$(mktemp "$_mm_tmp/r.XXXXXX")
        (
            _mm_res=$(measure_url "$_mm_probe")
            if [ -n "$_mm_res" ]; then
                printf '%s\t%s\n' "$_mm_res" "$_mm_line"
            else
                printf '999.000 000\t%s\n' "$_mm_line"
            fi
        ) > "$_mm_out" &
        # Batch throttle: wait for a full wave of MM_PARALLEL probes.
        _mm_n=`expr "$_mm_n" + 1`
        if [ "$_mm_n" -ge "${MM_PARALLEL:-12}" ]; then
            wait 2>/dev/null
            _mm_n=0
        fi
    done < "$_mm_list"
    wait 2>/dev/null
    cat "$_mm_tmp"/r.* 2>/dev/null | sort -t'	' -k1,1n
    rm -rf "$_mm_tmp"
}

# ---------- current mirror ----------

# url_matches_root <url> <root>: true when url sits under root. A root with
# no path matches on host[:port] ignoring scheme; a root with a path must be
# a literal prefix of the url.
url_matches_root() {
    _umr_url=$1 _umr_root=$2
    _umr_rpath=$(printf '%s' "$_umr_root" | sed -E 's|^[a-zA-Z][a-zA-Z0-9+.-]*://[^/?#]+||')
    if [ -z "$_umr_rpath" ]; then
        [ "$(uri_host "$_umr_url")" = "$(uri_host "$_umr_root")" ]
    else
        case $_umr_url in
            "$_umr_root"|"$_umr_root"/*) return 0 ;;
        esac
        return 1
    fi
}

# current_apt_authority: host[:port] of the first apt repo URI.
current_apt_authority() {
    _caa_uri=$(apt_first_uri $(apt_source_files)) || return 1
    uri_host "$_caa_uri"
}

# current_pacman_server: first uncommented Server = in mirrorlist.
current_pacman_server() {
    sed -n 's/^[[:space:]]*Server[[:space:]]*=[[:space:]]*//p' /etc/pacman.d/mirrorlist 2>/dev/null | head -n 1
}

# current_alpine_authority: host[:port] of the first repositories line.
current_alpine_authority() {
    _car_uri=$(grep -m1 '://' /etc/apk/repositories 2>/dev/null) || return 1
    uri_host "$_car_uri"
}

# current_xbps_url: first repository= URL, /etc/xbps.d before /usr/share.
current_xbps_url() {
    for _cxu_f in /etc/xbps.d/*.conf /usr/share/xbps.d/*-repository-*.conf; do
        [ -f "$_cxu_f" ] || continue
        _cxu_url=$(sed -n 's/^[[:space:]]*repository[[:space:]]*=[[:space:]]*//p' "$_cxu_f" | head -n 1)
        [ -n "$_cxu_url" ] && { printf '%s' "$_cxu_url"; return 0; }
    done
    return 1
}

# repo_files_yum / repo_files_zypp: .repo definition files, one per line.
repo_files_yum() {
    for _rfy_f in /etc/yum.repos.d/*.repo /etc/dnf/repos.d/*.repo \
        /usr/share/dnf5/repos.d/*.repo /usr/share/dnf/repos.d/*.repo \
        /usr/lib/dnf*/repos.d/*.repo /usr/lib64/dnf*/repos.d/*.repo; do
        [ -f "$_rfy_f" ] && printf '%s\n' "$_rfy_f"
    done
}

repo_files_zypp() {
    for _rfz_f in /etc/zypp/repos.d/*.repo; do
        [ -f "$_rfz_f" ] && printf '%s\n' "$_rfz_f"
    done
}

# current_baseurl <files...>: first uncommented baseurl= value.
current_baseurl() {
    for _cb_f in "$@"; do
        [ -f "$_cb_f" ] || continue
        _cb_url=$(sed -n 's/^[[:space:]]*baseurl[[:space:]]*=[[:space:]]*//p' "$_cb_f" | head -n 1)
        [ -n "$_cb_url" ] && { printf '%s' "$_cb_url"; return 0; }
    done
    return 1
}

# fedora_has_metalink: true while any fedora .repo file uses uncommented
# metalink= (the stock official configuration).
fedora_has_metalink() {
    yum_official_directive metalink
}

# rocky_has_mirrorlist: true while any rocky .repo file uses uncommented
# mirrorlist= (the stock official configuration).
rocky_has_mirrorlist() {
    yum_official_directive mirrorlist
}

# yum_official_directive <key>: true while any yum .repo file uses an
# uncommented <key>= line.
yum_official_directive() {
    for _yod_f in $(repo_files_yum); do
        [ -f "$_yod_f" ] || continue
        if sed -n "s/^[[:space:]]*${1}[[:space:]]*=[[:space:]]*//p" "$_yod_f" | grep -q .; then
            return 0
        fi
    done
    return 1
}

# termux_current_main: first deb URI of the termux apt sources
# ($PREFIX/etc/apt, not /etc/apt — the termux prefix is not the rootfs root).
termux_current_main() {
    apt_first_uri "$TERMUX_PREFIX/etc/apt/sources.list" \
        "$TERMUX_PREFIX/etc/apt/sources.list.d/"*.list 2>/dev/null
}

# ---------- apply: apt (authority swap) ----------

# Rewrites the authority of every apt repo URI whose path starts with one of
# the prefixes in $2 (space-separated path fragments like "debian ubuntu").
# $1 = scheme://authority. Other URIs (PPAs, third-party repos) stay as-is.
apt_apply_authority() {
    _aaa_new=$1
    _aaa_prefixes=$2
    _aaa_list=$(mktemp "${TMPDIR:-/tmp}/ztapt.XXXXXX") || return 1
    apt_source_files > "$_aaa_list"
    while IFS= read -r _aaa_f; do
        [ -f "$_aaa_f" ] || continue
        case $_aaa_f in
            *.sources) awk -v new="$_aaa_new" -v prefixes="$_aaa_prefixes" '
                BEGIN { n = split(prefixes, p, " ") }
                /^[[:space:]]*URIs:[[:space:]]*/ {
                    line = $0
                    indent = line; sub(/[^ \t].*$/, "", indent)
                    rest = line; sub(/^[^:]*:[[:space:]]*/, "", rest)
                    out = ""
                    m = split(rest, parts, ",")
                    for (i = 1; i <= m; i++) {
                        gsub(/^[[:space:]]+|[[:space:]]+$/, "", parts[i])
                        if (parts[i] ~ /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//) {
                            uri = parts[i]
                            path = uri; sub(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/?#]+/, "", path)
                            mp = 0; pp = path; sub(/^\//, "", pp)
                            for (j = 1; j <= n; j++) {
                                pj = p[j]; sub(/^\//, "", pj)
                                if (index(pp, pj) == 1) { mp = 1; break }
                            }
                            if (mp) {
                                split(new, na, "://")
                                parts[i] = na[1] "://" na[2] path
                            }
                        }
                        out = out (i > 1 ? ", " : "") parts[i]
                    }
                    print indent "URIs: " out
                    next
                }
                { print }
            ' "$_aaa_f" > "$_aaa_f.new" && mv "$_aaa_f.new" "$_aaa_f" ;;
            *) awk -v new="$_aaa_new" -v prefixes="$_aaa_prefixes" '
                BEGIN { n = split(prefixes, p, " ") }
                /^[[:space:]]*deb(-src)?[[:space:]]/ {
                    uri = ""; uidx = 0
                    for (i = 2; i <= NF; i++)
                        if ($i ~ /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//) { uri = $i; uidx = i; break }
                    if (uidx) {
                        path = uri; sub(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/?#]+/, "", path)
                        mp = 0; pp = path; sub(/^\//, "", pp)
                        for (j = 1; j <= n; j++) {
                            pj = p[j]; sub(/^\//, "", pj)
                            if (index(pp, pj) == 1) { mp = 1; break }
                        }
                        if (mp) {
                            split(new, na, "://")
                            $uidx = na[1] "://" na[2] path
                            out = $1
                            for (j = 2; j <= NF; j++) out = out " " $j
                            print out
                            next
                        }
                    }
                }
                { print }
            ' "$_aaa_f" > "$_aaa_f.new" && mv "$_aaa_f.new" "$_aaa_f" ;;
        esac
    done < "$_aaa_list"
    rm -f "$_aaa_list"
    return 0
}

# ---------- apply: pacman ----------

# Writes a fresh mirrorlist: header, the chosen server uncommented, every
# other known server commented so the user can switch by hand.
pacman_write_mirrorlist() {
    _pwm_chosen=$1
    _pwm_out=/etc/pacman.d/mirrorlist
    {
        printf '# Managed by the dev.zerotermux.mirrors plugin.\n'
        printf '# https://archlinux.org/mirrors/\n\n'
        mirror_entries | while IFS= read -r _pwm_line; do
            case $_pwm_line in ''|\#*) continue ;; esac
            _pwm_id=$(printf '%s' "$_pwm_line" | cut -d'|' -f1)
            _pwm_srv=$(mirror_field "$_pwm_line" server) || continue
            if [ "$_pwm_id" = "$_pwm_chosen" ]; then
                printf 'Server = %s\n' "$_pwm_srv"
            else
                printf '#Server = %s\n' "$_pwm_srv"
            fi
        done
    } > "$_pwm_out.new" && mv "$_pwm_out.new" "$_pwm_out"
}

# ---------- apply: apk ----------

# apk_version_dir: "v3.25" style directory for this Alpine release.
apk_version_dir() {
    _avd=$(printf '%s' "$ZT_OS_VERSION_ID" | sed 's/\.[0-9]*$//')
    printf 'v%s' "$_avd"
}

# Writes /etc/apk/repositories from the chosen mirror's main=/community=
# URLs, substituting @V@ with the release directory.
apk_write_repositories() {
    _awr_id=$1
    _awr_ver=$(apk_version_dir)
    _awr_out=/etc/apk/repositories
    : > "$_awr_out.new"
    mirror_entries | while IFS= read -r _awr_line; do
        case $_awr_line in ''|\#*) continue ;; esac
        [ "$(printf '%s' "$_awr_line" | cut -d'|' -f1)" = "$_awr_id" ] || continue
        for _awr_key in main community; do
            _awr_url=$(mirror_field "$_awr_line" "$_awr_key") || continue
            _awr_url=$(printf '%s' "$_awr_url" | sed "s/@V@/$_awr_ver/g")
            printf '%s\n' "$_awr_url" >> "$_awr_out.new"
        done
    done
    [ -s "$_awr_out.new" ] || { rm -f "$_awr_out.new"; return 1; }
    mv "$_awr_out.new" "$_awr_out"
}

# ---------- apply: xbps (void) ----------

# Ensures /etc/xbps.d holds the repository confs (copied from /usr/share when
# absent), then swaps every known URL prefix for the chosen root on
# repository= lines. Args like repo_swap_apply.
xbps_apply_root() {
    mkdir -p /etc/xbps.d 2>/dev/null || true
    for _xar_f in /usr/share/xbps.d/*-repository-*.conf; do
        [ -f "$_xar_f" ] || continue
        _xar_dst="/etc/xbps.d/$(basename "$_xar_f")"
        [ -f "$_xar_dst" ] || cp -p "$_xar_f" "$_xar_dst" 2>/dev/null || true
    done
    repo_swap_apply "$@" /etc/xbps.d/*.conf
}

# ---------- apply: prefix swap (.repo files and xbps confs) ----------

# Replaces any known URL prefix with the new root on uncommented key= lines.
# $1 = |-separated official prefixes, $2 = |-separated every known prefix
# (officials plus all data-file roots), $3 = new root, $4 = key regex
# (e.g. "baseurl|gpgkey" or "repository"), remaining args = files.
repo_swap_apply() {
    _rsa_officials=$1 _rsa_known=$2 _rsa_new=$3 _rsa_keys=$4
    shift 4
    _rsa_alt=
    _rsa_oldIFS=$IFS; IFS='|'
    for _rsa_p in $_rsa_known; do
        _rsa_esc=$(printf '%s' "$_rsa_p" | sed 's/\./\\./g')
        _rsa_alt="${_rsa_alt:+$_rsa_alt|}$_rsa_esc"
    done
    IFS=$_rsa_oldIFS
    _rsa_new_esc=$(printf '%s' "$_rsa_new" | sed 's/[&|\\]/\\&/g')
    for _rsa_f in "$@"; do
        [ -f "$_rsa_f" ] || continue
        # '#' is the delimiter: the alternation itself uses '|'.
        sed -E "s#^([[:space:]]*(${_rsa_keys})[[:space:]]*=[[:space:]]*)(${_rsa_alt})(/.*)?\$#\1${_rsa_new_esc}\4#" \
            "$_rsa_f" > "$_rsa_f.new" && mv "$_rsa_f.new" "$_rsa_f"
    done
    return 0
}

# All entries for this environment: live termux mirrors or the data file.
all_entries() {
    if [ "$ZT_OS_ID" = termux ]; then termux_entries; else mirror_entries; fi
}

# All root= values of this environment's data file plus $1 (official
# prefixes, |-separated), deduplicated, as a |-separated list.
known_roots() {
    {
        printf '%s\n' "$1" | tr '|' '\n'
        mirror_entries | while IFS= read -r _kr_line; do
            case $_kr_line in ''|\#*) continue ;; esac
            mirror_field "$_kr_line" root
        done
    } | awk 'NF && !seen[$0]++' | paste -sd'|' -
}

# ---------- apply: fedora (metalink -> mirror baseurl) ----------

# fedora marker inside the commented #baseurl= templates; the mirror root
# replaces "download.example/pub/fedora/linux" and the path after it is kept.
FEDORA_TEMPLATE_MARK='pub/fedora/linux'

# fedora_apply_root <mirror root> [template mark]: for every .repo file,
# sections with a #baseurl= template get an uncommented baseurl=<root><suffix>;
# uncommented metalink=/mirrorlist= lines are commented out. Sections without
# a template keep their stock directive. The mark defaults to the Fedora
# template; Rocky passes '$contentdir'.
fedora_apply_root() {
    _far_root=$1
    _far_mark=${2:-$FEDORA_TEMPLATE_MARK}
    repo_files_yum | while IFS= read -r _far_f; do
        [ -f "$_far_f" ] || continue
        _far_map=$(mktemp "${TMPDIR:-/tmp}/ztfed.XXXXXX") || continue
        awk -v mark="$_far_mark" '
            /^\[/ {
                sec = $0; sub(/^\[|\].*$/, "", sec); gsub(/[ \t]/, "", sec)
            }
            /^[ \t]*#[ \t]*baseurl[ \t]*=/ {
                line = $0; sub(/^[^=]*=[ \t]*/, "", line); sub(/[ \t]+$/, "", line)
                p = index(line, mark)
                if (sec != "" && p > 0) print sec "\t" substr(line, p + length(mark))
            }
        ' "$_far_f" > "$_far_map"
        [ -s "$_far_map" ] || { rm -f "$_far_map"; continue; }
        awk -v root="$_far_root" '
            NR==FNR { split($0, a, "\t"); sfx[a[1]] = a[2]; next }
            /^\[/ {
                sec = $0; sub(/^\[|\].*$/, "", sec); gsub(/[ \t]/, "", sec)
                done = 0
                print
                next
            }
            /^[ \t]*#/ { print; next }
            /^[ \t]*(baseurl|metalink|mirrorlist)[ \t]*=/ {
                if (sec in sfx) {
                    key = $0; sub(/[ \t]*=.*/, "", key); gsub(/[ \t]/, "", key)
                    if (key == "baseurl") {
                        if (!done) { print "baseurl=" root sfx[sec]; done = 1 }
                        next
                    }
                    # metalink or mirrorlist: keep it commented, emit baseurl once
                    print "#" $0
                    if (!done) { print "baseurl=" root sfx[sec]; done = 1 }
                    next
                }
                print
                next
            }
            { print }
        ' "$_far_map" "$_far_f" > "$_far_f.new" && mv "$_far_f.new" "$_far_f"
        rm -f "$_far_map"
    done
    return 0
}

# ---------- apply: termux ----------

# termux_current_target: what chosen_mirrors points at, relative to mirrors/.
termux_current_target() {
    _tct="$TERMUX_ETC/chosen_mirrors"
    [ -L "$_tct" ] || [ -f "$_tct" ] || return 1
    _tct_t=$(readlink "$_tct" 2>/dev/null) || _tct_t=$(cat "$_tct" 2>/dev/null) || return 1
    case $_tct_t in
        */mirrors/*) printf '%s' "${_tct_t##*/mirrors/}" ;;
        mirrors/*) printf '%s' "${_tct_t#mirrors/}" ;;
        *) printf '%s' "$_tct_t" ;;
    esac
}

# termux_apply <target>: point chosen_mirrors at mirrors/<target> (a group
# directory or a single host file, both accepted by pkg) and rewrite the
# deb URIs in $PREFIX/etc/apt/sources.list to the mirror's MAIN — plain
# apt-get reads sources.list, it does not consult chosen_mirrors.
termux_apply() {
    _ta_target="$TERMUX_ETC/mirrors/$1"
    [ -e "$_ta_target" ] || return 1
    ln -sfn "$_ta_target" "$TERMUX_ETC/chosen_mirrors" || return 1
    _ta_main=$(sed -n 's/^MAIN=//p' "$_ta_target" | head -n 1 | tr -d '"')
    [ -n "$_ta_main" ] || return 1
    _ta_main_esc=$(printf '%s' "$_ta_main" | sed 's/[&|\\]/\\&/g')
    for _ta_f in "$TERMUX_PREFIX/etc/apt/sources.list" \
        "$TERMUX_PREFIX/etc/apt/sources.list.d/"*.list; do
        [ -f "$_ta_f" ] || continue
        sed -E "s#^([[:space:]]*deb(-src)?[[:space:]]+)[a-zA-Z][a-zA-Z0-9+.-]*://[^[:space:]]+#\1${_ta_main_esc}/#" \
            "$_ta_f" > "$_ta_f.new" && mv "$_ta_f.new" "$_ta_f"
    done
    return 0
}

# termux_entries: "id|region|label|main=<url>" per mirror host file, plus the
# built-in default entry first.
termux_entries() {
    _te_root="$TERMUX_ETC/mirrors"
    [ -d "$_te_root" ] || return 1
    if [ -f "$_te_root/default" ]; then
        _te_main=$(sed -n 's/^MAIN=//p' "$_te_root/default" | head -n 1 | tr -d '"')
        printf 'default|global|Termux default|main=%s\n' "$_te_main"
    fi
    for _te_g in "$_te_root"/*; do
        [ -d "$_te_g" ] || continue
        _te_gname=$(basename "$_te_g")
        for _te_h in "$_te_g"/*; do
            [ -f "$_te_h" ] || continue
            _te_hname=$(basename "$_te_h")
            _te_main=$(sed -n 's/^MAIN=//p' "$_te_h" | head -n 1 | tr -d '"')
            printf '%s|%s|%s|main=%s\n' "$_te_gname/$_te_hname" "$_te_gname" "$_te_hname" "$_te_main"
        done
    done
}

# ---------- refresh ----------

# refresh_index: the distribution's index refresh; emits progress events.
refresh_index() {
    case " $ZT_OS_ID_LIKE $ZT_OS_ID " in
        *" termux "*) pm apt-get update ;;
        *" debian "*|*" ubuntu "*) pm apt-get update ;;
        *" alpine "*) pm apk update ;;
        *" arch "*) pm pacman -Syy ;;
        *" fedora "*|*" rocky "*|*" openeuler "*) pm dnf makecache ;;
        *" opensuse "*|*" suse "*) pm zypper refresh ;;
        *" void "*) pm xbps-install -S ;;
        *) return 1 ;;
    esac
}
