# dev.zerotermux.locale shared helpers. Entry scripts source zt.sh first:
#   . "$ZT_PLUGIN_LIB"
#   . "$ZT_PLUGIN_DIR/scripts/lib.sh"
# POSIX sh only; every string shown to the user goes through zt_pick.

LOCALES_FILE="$ZT_PLUGIN_DIR/data/locales.txt"
PROFILE_SNIPPET=/etc/profile.d/zerotermux-locale.sh

# Prints the package manager family for this environment: apt, dnf, pacman,
# zypper, xbps or apk. The manifest's environments list already limits the
# plugin to rootfs distributions; anything unexpected fails honestly.
locale_pm() {
    case " $ZT_OS_ID_LIKE $ZT_OS_ID " in
        *" debian "*|*" ubuntu "*) printf 'apt' ;;
        *" alpine "*) printf 'apk' ;;
        *" arch "*) printf 'pacman' ;;
        *" fedora "*|*" rocky "*|*" openeuler "*) printf 'dnf' ;;
        *" opensuse "*|*" suse "*) printf 'zypper' ;;
        *" void "*) printf 'xbps' ;;
        *) return 1 ;;
    esac
}

# Prints "label|dnf-suffix" for a locale value, or nothing when unknown.
locale_entry() {
    while IFS='|' read -r value label dnf; do
        case $value in ''|\#*) continue ;; esac
        [ "$value" = "$1" ] && { printf '%s|%s' "$label" "$dnf"; return 0; }
    done < "$LOCALES_FILE"
    return 1
}

# Prints the native name for a locale value.
locale_label() {
    locale_entry "$1" | cut -d'|' -f1
}

# Prints the glibc-langpack suffix for a locale value.
locale_dnf() {
    locale_entry "$1" | cut -d'|' -f2
}

# Prints the current LANG as the plugin's locale value when it names a locale
# the plugin knows; prints nothing otherwise (unset, C or POSIX).
current_locale() {
    _cl_file=
    for _cl_f in /etc/default/locale /etc/locale.conf /etc/sysconfig/language; do
        [ -f "$_cl_f" ] || continue
        _cl_v=$(sed -n 's/^LANG=//p' "$_cl_f" 2>/dev/null | head -n 1 | tr -d "\"'")
        case $_cl_v in ''|C|C.UTF-8|POSIX|c|posix) ;; *) _cl_file=$_cl_v; break ;; esac
    done
    [ -n "$_cl_file" ] || _cl_file=$(locale 2>/dev/null | sed -n 's/^LANG=//p' | head -n 1)
    _cl_file=$(printf '%s' "$_cl_file" | tr -d "\"'" | sed 's/@.*//')
    [ -n "$_cl_file" ] || return 0
    _cl_norm=$(printf '%s' "$_cl_file" | tr 'A-Z' 'a-z' | sed 's/\.utf-8$//')
    while IFS='|' read -r _cl_value _cl_label _cl_dnf; do
        case $_cl_value in ''|\#*) continue ;; esac
        _cl_vnorm=$(printf '%s' "$_cl_value" | tr 'A-Z' 'a-z' | sed 's/\.utf-8$//')
        [ "$_cl_norm" = "$_cl_vnorm" ] && { printf '%s' "$_cl_value"; return 0; }
    done < "$LOCALES_FILE"
    return 0
}

# Prints every locale value, one per line, in picker order.
locale_values() {
    while IFS='|' read -r value _label _dnf; do
        case $value in ''|\#*) continue ;; esac
        printf '%s\n' "$value"
    done < "$LOCALES_FILE"
}

# Escapes dots for use inside a sed basic regex.
sed_escape() {
    printf '%s' "$1" | sed 's/\./\\./g'
}

# Uncomment or append "$1 UTF-8" in a locale.gen-style file ($2).
locale_gen_enable() {
    _lg_file=$2
    _lg_loc=$1
    _lg_esc=$(sed_escape "$_lg_loc")
    if grep -qE "^[[:space:]]*#?[[:space:]]*${_lg_esc}[[:space:]]+UTF-8[[:space:]]*$" "$_lg_file" 2>/dev/null; then
        sed -i -E "s|^[[:space:]]*#[[:space:]]*(${_lg_esc}[[:space:]]+UTF-8)[[:space:]]*$|\1|" "$_lg_file"
    else
        printf '%s UTF-8\n' "$_lg_loc" >> "$_lg_file"
    fi
}

# Writes "LANG=<value>" into $1, replacing an existing LANG line.
write_lang_file() {
    _wl_file=$1
    _wl_value=$2
    if [ -f "$_wl_file" ]; then
        if grep -q '^LANG=' "$_wl_file"; then
            sed -i "s|^LANG=.*|LANG=${_wl_value}|" "$_wl_file"
        else
            printf 'LANG=%s\n' "$_wl_value" >> "$_wl_file"
        fi
    else
        printf 'LANG=%s\n' "$_wl_value" > "$_wl_file"
    fi
}

# Writes the login-shell snippet every new terminal session sources.
write_profile_snippet() {
    printf '# Set by the dev.zerotermux.locale plugin; edit with that plugin.\nexport LANG=%s\n' "$1" > "$PROFILE_SNIPPET"
    chmod 644 "$PROFILE_SNIPPET" 2>/dev/null || true
}

# Runs a package-manager command with its chatter on standard error, so the
# protocol's standard output carries only JSON lines and events.
pm() { "$@" 1>&2; }

# Sets the locale on this environment. $1 is the locale value; the caller has
# already validated it against the table. Emits progress/status events.
apply_locale() {
    _al_loc=$1
    _al_label=$(locale_label "$_al_loc")
    _al_dnf=$(locale_dnf "$_al_loc")
    _al_pm=$(locale_pm) || {
        zt_fail "$(zt_pick \
            en='This distribution is not supported.' \
            zh='不支持此发行版。' \
            fr='Cette distribution n’est pas prise en charge.' \
            id='Distribusi ini tidak didukung.' \
            ja='このディストリビューションには対応していません。' \
            ko='이 배포판은 지원되지 않습니다.')"
        return 1
    }
    zt_progress 0.1
    case $_al_pm in
        apt)
            if [ ! -f /etc/locale.gen ]; then
                zt_status "$(zt_pick \
                    en='Installing the locales package…' \
                    zh='正在安装 locales 软件包……' \
                    fr='Installation du paquet locales…' \
                    id='Memasang paket locales…' \
                    ja='locales パッケージをインストール中…' \
                    ko='locales 패키지를 설치하는 중…')"
                pm apt-get update -qq || return 1
                DEBIAN_FRONTEND=noninteractive pm apt-get install -y locales || return 1
            fi
            locale_gen_enable "$_al_loc" /etc/locale.gen || return 1
            zt_progress 0.5
            zt_status "$(zt_pick \
                en='Generating the locale…' \
                zh='正在生成语言环境……' \
                fr='Génération de la locale…' \
                id='Membuat lokal…' \
                ja='ロケールを生成中…' \
                ko='로케일을 생성하는 중…')"
            locale-gen 1>&2 || return 1
            ;;
        pacman)
            if [ ! -f /etc/locale.gen ]; then
                zt_fail "$(zt_pick \
                    en='This system has no /etc/locale.gen; install the glibc package first.' \
                    zh='此系统没有 /etc/locale.gen，请先安装 glibc 软件包。' \
                    fr='Ce système n’a pas de /etc/locale.gen ; installez d’abord le paquet glibc.' \
                    id='Sistem ini tidak memiliki /etc/locale.gen; pasang paket glibc dulu.' \
                    ja='/etc/locale.gen がありません。先に glibc パッケージをインストールしてください。' \
                    ko='/etc/locale.gen이 없습니다. 먼저 glibc 패키지를 설치하세요.')"
                return 1
            fi
            locale_gen_enable "$_al_loc" /etc/locale.gen || return 1
            zt_progress 0.5
            locale-gen 1>&2 || return 1
            ;;
        dnf)
            zt_status "$(zt_pick \
                en="Installing language pack glibc-langpack-${_al_dnf}…" \
                zh="正在安装语言包 glibc-langpack-${_al_dnf}……" \
                fr="Installation du paquet de langue glibc-langpack-${_al_dnf}…" \
                id="Memasang paket bahasa glibc-langpack-${_al_dnf}…" \
                ja="言語パック glibc-langpack-${_al_dnf} をインストール中…" \
                ko="언어 팩 glibc-langpack-${_al_dnf}을(를) 설치하는 중…")"
            pm dnf install -y "glibc-langpack-${_al_dnf}" || return 1
            ;;
        zypper)
            zt_status "$(zt_pick \
                en='Installing the glibc-locale package…' \
                zh='正在安装 glibc-locale 软件包……' \
                fr='Installation du paquet glibc-locale…' \
                id='Memasang paket glibc-locale…' \
                ja='glibc-locale パッケージをインストール中…' \
                ko='glibc-locale 패키지를 설치하는 중…')"
            pm zypper --non-interactive --gpg-auto-import-keys install glibc-locale || return 1
            ;;
        xbps)
            zt_status "$(zt_pick \
                en='Installing the glibc-locales package…' \
                zh='正在安装 glibc-locales 软件包……' \
                fr='Installation du paquet glibc-locales…' \
                id='Memasang paket glibc-locales…' \
                ja='glibc-locales パッケージをインストール中…' \
                ko='glibc-locales 패키지를 설치하는 중…')"
            pm xbps-install -Sy glibc-locales || return 1
            ;;
        apk)
            zt_status "$(zt_pick \
                en='Installing the musl-locales package…' \
                zh='正在安装 musl-locales 软件包……' \
                fr='Installation du paquet musl-locales…' \
                id='Memasang paket musl-locales…' \
                ja='musl-locales パッケージをインストール中…' \
                ko='musl-locales 패키지를 설치하는 중…')"
            pm apk add musl-locales || return 1
            ;;
    esac
    zt_progress 0.8
    case $_al_pm in
        apt|pacman|dnf|apk|xbps)
            write_lang_file /etc/locale.conf "$_al_loc" || return 1
            # Debian-family systems keep the same setting in /etc/default/locale;
            # on current releases it is a symlink to /etc/locale.conf, on older
            # ones a real file — write both so either reader sees it.
            [ "$_al_pm" = apt ] && write_lang_file /etc/default/locale "$_al_loc"
            ;;
        zypper)
            write_lang_file /etc/sysconfig/language "$_al_loc" || return 1
            write_lang_file /etc/locale.conf "$_al_loc" || return 1
            ;;
    esac
    write_profile_snippet "$_al_loc" || return 1
    zt_progress 1
    return 0
}
