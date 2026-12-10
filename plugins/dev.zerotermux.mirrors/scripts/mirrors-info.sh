#!/bin/sh
# dev.zerotermux.mirrors — answers kind=info with the current mirror.
. "$ZT_PLUGIN_LIB"
. "$ZT_PLUGIN_DIR/scripts/lib.sh"

# detect_family / current_entry mirror mirrors.sh; keep them in sync.
MIR_FAMILY=
detect_family() {
    case " $ZT_OS_ID_LIKE $ZT_OS_ID " in
        *" termux "*) MIR_FAMILY=termux ;;
        *" debian "*|*" ubuntu "*) MIR_FAMILY=apt ;;
        *" alpine "*) MIR_FAMILY=apk ;;
        *" arch "*) MIR_FAMILY=pacman ;;
        *" fedora "*) MIR_FAMILY=fedora ;;
        *" openeuler "*) MIR_FAMILY=openeuler ;;
        *" opensuse "*) MIR_FAMILY=opensuse ;;
        *" void "*) MIR_FAMILY=void ;;
        *) return 1 ;;
    esac
    return 0
}

apt_prefixes() {
    _ap_out=
    for _ap_w in $ZT_OS_ID_LIKE $ZT_OS_ID; do
        case $_ap_w in
            debian|ubuntu|kali)
                case " $_ap_out " in *" $_ap_w "*) ;; *) _ap_out="$_ap_out $_ap_w" ;; esac ;;
        esac
    done
    printf '%s' "${_ap_out# }"
}

entry_line() {
    all_entries | while IFS= read -r _el_line; do
        case $_el_line in ''|\#*) continue ;; esac
        [ "$(printf '%s' "$_el_line" | cut -d'|' -f1)" = "$1" ] && { printf '%s' "$_el_line"; break; }
    done
}

current_entry() {
    case $MIR_FAMILY in
        apt)
            _ce_h=$(current_apt_authority) || return 0
            all_entries | while IFS= read -r _ce_line; do
                case $_ce_line in ''|\#*) continue ;; esac
                _ce_r=$(mirror_field "$_ce_line" repo) || continue
                [ "$(uri_host "$_ce_r")" = "$_ce_h" ] && { printf '%s' "$(printf '%s' "$_ce_line" | cut -d'|' -f1)"; break; }
            done ;;
        pacman)
            _ce_s=$(current_pacman_server) || return 0
            all_entries | while IFS= read -r _ce_line; do
                case $_ce_line in ''|\#*) continue ;; esac
                [ "$(mirror_field "$_ce_line" server)" = "$_ce_s" ] && { printf '%s' "$(printf '%s' "$_ce_line" | cut -d'|' -f1)"; break; }
            done ;;
        apk)
            _ce_h=$(current_alpine_authority) || return 0
            _ce_v=$(apk_version_dir)
            all_entries | while IFS= read -r _ce_line; do
                case $_ce_line in ''|\#*) continue ;; esac
                _ce_m=$(mirror_field "$_ce_line" main) || continue
                _ce_m=$(printf '%s' "$_ce_m" | sed "s/@V@/$_ce_v/g")
                [ "$(uri_host "$_ce_m")" = "$_ce_h" ] && { printf '%s' "$(printf '%s' "$_ce_line" | cut -d'|' -f1)"; break; }
            done ;;
        fedora)
            _ce_b=$(current_baseurl $(repo_files_yum)) || {
                fedora_has_metalink && printf 'official'
                return 0
            }
            entry_for_root "$_ce_b" root ;;
        opensuse)
            _ce_b=$(current_baseurl $(repo_files_zypp)) || return 0
            entry_for_root "$_ce_b" root ;;
        openeuler)
            _ce_b=$(current_baseurl $(repo_files_yum)) || return 0
            entry_for_root "$_ce_b" root ;;
        void)
            _ce_u=$(current_xbps_url) || return 0
            entry_for_root "$_ce_u" root ;;
        termux)
            _ce_m=$(termux_current_main) || return 0
            all_entries | while IFS= read -r _ce_line; do
                case $_ce_line in ''|\#*) continue ;; esac
                _ce_e=$(mirror_field "$_ce_line" main) || continue
                # sources.list keeps a trailing slash the mirror file lacks.
                [ "${_ce_e%/}" = "${_ce_m%/}" ] && { printf '%s' "$(printf '%s' "$_ce_line" | cut -d'|' -f1)"; break; }
            done ;;
    esac
}

case $ZT_KIND in
    info)
        detect_family || {
            zt_text "$(zt_pick \
                en='Mirror: not supported' \
                zh='镜像：不支持' \
                fr='Miroir : non pris en charge' \
                id='Cermin: tidak didukung' \
                ja='ミラー: 非対応' \
                ko='미러: 지원되지 않음')"
            exit 0
        }
        _cur=$(current_entry)
        if [ -n "$_cur" ]; then
            _line=$(entry_line "$_cur")
            _label=$(mirror_field "$_line" label)
            zt_text "$(zt_pick \
                en="Mirror: $_label" \
                zh="镜像：$_label" \
                fr="Miroir : $_label" \
                id="Cermin: $_label" \
                ja="ミラー: $_label" \
                ko="미러: $_label")"
        else
            zt_text "$(zt_pick \
                en='Mirror: custom or unset' \
                zh='镜像：自定义或未设置' \
                fr='Miroir : personnalisé ou non défini' \
                id='Cermin: khusus atau belum diatur' \
                ja='ミラー: カスタムまたは未設定' \
                ko='미러: 사용자 지정 또는 설정되지 않음')"
        fi
        ;;
    *)
        zt_fail "$(zt_pick \
            en='Unsupported call.' \
            zh='不支持的调用。' \
            fr='Appel non pris en charge.' \
            id='Panggilan tidak didukung.' \
            ja='サポートされていない呼び出しです。' \
            ko='지원되지 않는 호출입니다.')"
        ;;
esac
exit 0
