#!/bin/sh
# dev.zerotermux.mirrors — answers panel.load and panel.submit for the
# mirror picker panel. Request JSON arrives on stdin; protocol v2 section 3
# environment variables carry the rest.
. "$ZT_PLUGIN_LIB"
. "$ZT_PLUGIN_DIR/scripts/lib.sh"

MIR_FAMILY=

# Maps this environment to a mirror family: apt, pacman, apk, fedora,
# rocky, opensuse, openeuler, void or termux.
detect_family() {
    case " $ZT_OS_ID_LIKE $ZT_OS_ID " in
        *" termux "*) MIR_FAMILY=termux ;;
        *" debian "*|*" ubuntu "*) MIR_FAMILY=apt ;;
        *" alpine "*) MIR_FAMILY=apk ;;
        *" arch "*) MIR_FAMILY=pacman ;;
        # rocky before fedora: Rocky's ID_LIKE contains "fedora".
        *" rocky "*) MIR_FAMILY=rocky ;;
        *" fedora "*) MIR_FAMILY=fedora ;;
        *" openeuler "*) MIR_FAMILY=openeuler ;;
        *" opensuse "*) MIR_FAMILY=opensuse ;;
        *" void "*) MIR_FAMILY=void ;;
        *) return 1 ;;
    esac
    return 0
}

# apt_prefixes: every debian/ubuntu/kali word in ID_LIKE + ID.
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

# entry_line <id>: the all_entries line whose id field equals $1.
entry_line() {
    all_entries | while IFS= read -r _el_line; do
        case $_el_line in ''|\#*) continue ;; esac
        [ "$(printf '%s' "$_el_line" | cut -d'|' -f1)" = "$1" ] && { printf '%s' "$_el_line"; break; }
    done
}

# current_entry: prints the id of the currently configured mirror.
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
        rocky)
            _ce_b=$(current_baseurl $(repo_files_yum)) || {
                rocky_has_mirrorlist && printf 'official'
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

# verify_current <id> <entry line>: true when config matches the choice.
verify_current() {
    _vc_id=$1 _vc_line=$2 _vc_root=$(mirror_field "$2" root)
    case $MIR_FAMILY in
        fedora|rocky)
            case $_vc_line in
                *metalink*|*mirrorlist*)
                    case $MIR_FAMILY in
                        fedora) fedora_has_metalink ;;
                        *) rocky_has_mirrorlist ;;
                    esac ;;
                *) _vc_b=$(current_baseurl $(repo_files_yum))
                   case $_vc_b in "$_vc_root"/*|"$_vc_root") return 0 ;; *) return 1 ;; esac ;;
            esac ;;
        *) [ "$(current_entry)" = "$_vc_id" ] ;;
    esac
}

# apply_entry <id> <entry line>: switch the environment to this mirror.
apply_entry() {
    _ae_id=$1 _ae_line=$2
    case $MIR_FAMILY in
        apt)
            apt_apply_authority "$(mirror_field "$_ae_line" repo)" "$(apt_prefixes)" ;;
        pacman)
            pacman_write_mirrorlist "$_ae_id" ;;
        apk)
            apk_write_repositories "$_ae_id" ;;
        fedora)
            case $_ae_line in
                *metalink*) plugin_restore ;;
                *) fedora_apply_root "$(mirror_field "$_ae_line" root)" ;;
            esac ;;
        rocky)
            case $_ae_line in
                *mirrorlist*) plugin_restore ;;
                *) fedora_apply_root "$(mirror_field "$_ae_line" root)" '$contentdir' ;;
            esac ;;
        opensuse)
            repo_swap_apply \
                'http://download.opensuse.org|https://download.opensuse.org|http://cdn.opensuse.org|https://cdn.opensuse.org' \
                "$(known_roots 'http://download.opensuse.org|https://download.opensuse.org|http://cdn.opensuse.org|https://cdn.opensuse.org')" \
                "$(mirror_field "$_ae_line" root)" \
                'baseurl|gpgkey' $(repo_files_zypp) ;;
        openeuler)
            repo_swap_apply \
                'https://repo.openeuler.org' \
                "$(known_roots 'https://repo.openeuler.org')" \
                "$(mirror_field "$_ae_line" root)" \
                'baseurl|gpgkey' $(repo_files_yum) ;;
        void)
            _ae_off='https://repo-default.voidlinux.org|http://repo-default.voidlinux.org'
            xbps_apply_root "$_ae_off" "$(known_roots "$_ae_off")" \
                "$(mirror_field "$_ae_line" root)" 'repository' ;;
        termux)
            termux_apply "$_ae_id" ;;
        *) return 1 ;;
    esac
}

# backup_paths / restore_state: protect config before switching, undo after
# a failed apply (including files the apply itself created).
backup_paths() {
    case $MIR_FAMILY in
        apt) plugin_backup /etc/apt/sources.list /etc/apt/sources.list.d ;;
        pacman) plugin_backup /etc/pacman.d/mirrorlist ;;
        apk) plugin_backup /etc/apk/repositories ;;
        fedora|rocky|openeuler) plugin_backup /etc/yum.repos.d /etc/dnf/repos.d \
            /usr/share/dnf5/repos.d /usr/share/dnf/repos.d \
            /usr/lib/dnf*/repos.d /usr/lib64/dnf*/repos.d ;;
        opensuse) plugin_backup /etc/zypp/repos.d ;;
        void) plugin_backup /etc/xbps.d /usr/share/xbps.d ;;
        termux) plugin_backup "$TERMUX_PREFIX/etc/apt/sources.list" \
            "$TERMUX_ETC/chosen_mirrors" ;;
    esac
}

restore_state() {
    case $MIR_FAMILY in
        void) rm -f /etc/xbps.d/*-repository-*.conf 2>/dev/null ;;
        termux) rm -f "$TERMUX_ETC/chosen_mirrors" 2>/dev/null ;;
    esac
    plugin_restore
}

# item_json <id> <entry line> [selected]: one panel item object.
item_json() {
    _ij_sel=''
    [ "$3" = selected ] && _ij_sel=',"selected":true'
    printf '{"id":%s,"title":%s,"subtitle":%s%s}' \
        "$(zt_json_string "$1")" \
        "$(zt_json_string "$(mirror_field "$2" label)")" \
        "$(zt_json_string "$(mirror_field "$2" region)")" \
        "$_ij_sel"
}

_pick_unsupported() {
    zt_pick \
        en='This distribution is not supported.' \
        zh='不支持此发行版。' \
        fr='Cette distribution n’est pas prise en charge.' \
        id='Distribusi ini tidak didukung.' \
        ja='このディストリビューションには対応していません。' \
        ko='이 배포판은 지원되지 않습니다.'
}

case $ZT_KIND in
    panel.load)
        detect_family || { zt_fail "$(_pick_unsupported)"; exit 0; }
        [ "$MIR_FAMILY" = termux ] && { MM_PARALLEL=20; MM_TIMEOUT=6; }
        zt_status "$(zt_pick \
            en='Measuring mirrors…' \
            zh='正在测量镜像速度……' \
            fr='Mesure des miroirs…' \
            id='Mengukur cermin…' \
            ja='ミラーを測定中…' \
            ko='미러를 측정하는 중…')"
        _cur=$(current_entry)
        _items_file=$(mktemp "${TMPDIR:-/tmp}/ztitems.XXXXXX") || exit 1
        measure_mirrors | while IFS='	' read -r _lat _line; do
            _id=$(printf '%s' "$_line" | cut -d'|' -f1)
            _sel=
            [ "$_id" = "$_cur" ] && _sel=selected
            printf '%s\n' "$(item_json "$_id" "$_line" "$_sel")" >> "$_items_file"
        done
        _items=$(paste -sd, "$_items_file")
        rm -f "$_items_file"
        [ -n "$_items" ] || { zt_fail "$(_pick_unsupported)"; exit 0; }
        printf '{"ok":true,"items":[%s]}\n' "$_items"
        ;;

    panel.submit)
        detect_family || { zt_fail "$(_pick_unsupported)"; exit 0; }
        _item=$ZT_VALUE_item
        _line=$(entry_line "$_item")
        [ -n "$_line" ] || {
            zt_fail "$(zt_pick \
                en='Unknown mirror.' \
                zh='未知的镜像。' \
                fr='Miroir inconnu.' \
                id='Cermin tidak dikenal.' \
                ja='不明なミラーです。' \
                ko='알 수 없는 미러입니다.')"
            exit 0
        }
        _label=$(mirror_field "$_line" label)
        zt_status "$(zt_pick \
            en="Switching to $_label…" \
            zh="正在切换到 $_label……" \
            fr="Bascule vers $_label…" \
            id="Beralih ke $_label…" \
            ja="$_label に切り替え中…" \
            ko="$_label(으)로 전환하는 중…")"
        zt_progress 0.2
        backup_paths || {
            zt_fail "$(zt_pick \
                en='Could not prepare the change.' \
                zh='无法准备更改。' \
                fr='Impossible de préparer la modification.' \
                id='Tidak dapat menyiapkan perubahan.' \
                ja='変更の準備ができませんでした。' \
                ko='변경을 준비할 수 없습니다.')"
            exit 0
        }
        if ! apply_entry "$_item" "$_line"; then
            restore_state
            zt_fail "$(zt_pick \
                en="Could not switch to $_label. The previous configuration was restored." \
                zh="无法切换到 $_label，已恢复原配置。" \
                fr="Impossible de basculer vers $_label. La configuration précédente a été restaurée." \
                id="Tidak dapat beralih ke $_label. Konfigurasi sebelumnya dipulihkan." \
                ja="$_label に切り替えられませんでした。以前の設定に戻しました。" \
                ko="$_label(으)로 전환할 수 없습니다. 이전 설정을 복원했습니다.")"
            exit 0
        fi
        zt_progress 0.6
        if ! verify_current "$_item" "$_line"; then
            restore_state
            zt_fail "$(zt_pick \
                en="Could not switch to $_label. The previous configuration was restored." \
                zh="无法切换到 $_label，已恢复原配置。" \
                fr="Impossible de basculer vers $_label. La configuration précédente a été restaurée." \
                id="Tidak dapat beralih ke $_label. Konfigurasi sebelumnya dipulihkan." \
                ja="$_label に切り替えられませんでした。以前の設定に戻しました。" \
                ko="$_label(으)로 전환할 수 없습니다. 이전 설정을 복원했습니다.")"
            exit 0
        fi
        zt_progress 0.75
        zt_status "$(zt_pick \
            en='Refreshing the package index…' \
            zh='正在刷新软件包索引……' \
            fr='Actualisation de l’index des paquets…' \
            id='Memperbarui indeks paket…' \
            ja='パッケージインデックスを更新中…' \
            ko='패키지 인덱스를 새로 고치는 중…')"
        if ! refresh_index; then
            zt_ok "$(zt_pick \
                en="Mirror set to $_label, but refreshing the package index failed. Check the network and run the update again." \
                zh="镜像已设为 $_label，但刷新软件包索引失败。请检查网络后重试。" \
                fr="Miroir défini sur $_label, mais l’actualisation de l’index a échoué. Vérifiez le réseau et réessayez." \
                id="Cermin diatur ke $_label, tetapi pembaruan indeks paket gagal. Periksa jaringan lalu coba lagi." \
                ja="ミラーを $_label に設定しましたが、パッケージインデックスの更新に失敗しました。ネットワークを確認して再試行してください。" \
                ko="미러가 $_label(으)로 설정되었지만 패키지 인덱스 새로 고침에 실패했습니다. 네트워크를 확인하고 다시 시도하세요.")"
            exit 0
        fi
        zt_progress 1
        zt_ok "$(zt_pick \
            en="Mirror set to $_label." \
            zh="镜像已设为 $_label。" \
            fr="Miroir défini sur $_label." \
            id="Cermin diatur ke $_label." \
            ja="ミラーを $_label に設定しました。" \
            ko="미러가 $_label(으)로 설정되었습니다.")"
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
