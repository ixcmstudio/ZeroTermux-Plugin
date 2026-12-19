#!/bin/sh
# io.github.askaeth.su-passthrough — answers ui.load and ui.event for pages/su.json.
#
# The app always hands the built-in Android su paths to the kernel
# (runtime/data/SuPassthrough.kt). This page reports whether su works and which
# root manager answers, and keeps the extra paths this environment passes
# through in ~/.termux/su-passthrough, the file the app reads for every Termux
# session launch.
. "$ZT_PLUGIN_LIB"

TERMUX_HOME_DIR=/data/data/com.termux/files/home
CONFIG_DIR="$TERMUX_HOME_DIR/.termux"
PATHS_FILE="$CONFIG_DIR/su-passthrough"
BACKUP_FILE="$ZT_PLUGIN_DATA/su-passthrough.bak"
MANAGERS_FILE="$ZT_PLUGIN_DIR/data/managers.tsv"
# ui.load has a 30 s limit in the app; keeping the probe under it lets an
# unanswered manager dialog read as "not authorized" instead of a timeout.
SU_TIMEOUT=20

# ---------- localized messages ----------

_pick_not_termux() {
    zt_pick \
        en='This plugin works only in Termux environments.' \
        zh='此插件仅在 Termux 环境中使用。' \
        fr='Ce plugin fonctionne uniquement dans les environnements Termux.' \
        id='Plugin ini hanya berfungsi di lingkungan Termux.' \
        ja='このプラグインは Termux 環境でのみ動作します。' \
        ko='이 플러그인은 Termux 환경에서만 작동합니다.'
}

_pick_authorized() {
    zt_pick \
        en='Authorized' \
        zh='已授权' \
        fr='Autorisé' \
        id='Diizinkan' \
        ja='許可済み' \
        ko='허용됨'
}

_pick_denied() {
    zt_pick \
        en='Not authorized' \
        zh='未取得超级用户权限' \
        fr='Non autorisé' \
        id='Tidak diizinkan' \
        ja='許可されていません' \
        ko='허용되지 않음'
}

_pick_no_su() {
    zt_pick \
        en='su command not found' \
        zh='未找到 su 命令' \
        fr='Commande su introuvable' \
        id='Perintah su tidak ditemukan' \
        ja='su コマンドが見つかりません' \
        ko='su 명령을 찾을 수 없음'
}

_pick_unknown() {
    zt_pick \
        en='Not detected' \
        zh='未检测到' \
        fr='Non détecté' \
        id='Tidak terdeteksi' \
        ja='検出されませんでした' \
        ko='감지되지 않음'
}

_pick_added() {
    _pa=$1
    zt_pick \
        en="Added $_pa. It applies to sessions opened afterwards." \
        zh="已添加 $_pa，对新开的会话生效。" \
        fr="$_pa ajouté. Il s'applique aux sessions ouvertes ensuite." \
        id="$_pa ditambahkan. Berlaku untuk sesi yang dibuka setelahnya." \
        ja="$_pa を追加しました。その後に開くセッションから適用されます。" \
        ko="$_pa을(를) 추가했습니다. 이후에 여는 세션부터 적용됩니다."
}

_pick_removed() {
    zt_pick \
        en='Removed. Sessions opened afterwards no longer use it.' \
        zh='已移除，之后新开的会话不再使用它。' \
        fr='Supprimé. Les sessions ouvertes ensuite ne l’utilisent plus.' \
        id='Dihapus. Sesi yang dibuka setelahnya tidak lagi memakainya.' \
        ja='削除しました。その後に開くセッションでは使われません。' \
        ko='삭제했습니다. 이후에 여는 세션에서는 더 이상 사용하지 않습니다.'
}

_pick_checked() {
    zt_pick \
        en='Checked' \
        zh='已重新检测' \
        fr='Vérifié' \
        id='Diperiksa' \
        ja='確認しました' \
        ko='확인함'
}

_pick_enter_path() {
    zt_pick \
        en='Enter the su path on the device.' \
        zh='请填写设备上的 su 路径。' \
        fr='Saisissez le chemin su sur l’appareil.' \
        id='Masukkan jalur su di perangkat.' \
        ja='デバイス上の su パスを入力してください。' \
        ko='기기의 su 경로를 입력하세요.'
}

_pick_invalid_path() {
    zt_pick \
        en='Enter an absolute path without spaces or colons, such as /system/bin/su.' \
        zh='请填写不含空格和冒号的绝对路径，例如 /system/bin/su。' \
        fr='Saisissez un chemin absolu sans espaces ni deux-points, par exemple /system/bin/su.' \
        id='Masukkan jalur absolut tanpa spasi atau titik dua, misalnya /system/bin/su.' \
        ja='空白やコロンを含まない絶対パスを入力してください。例: /system/bin/su' \
        ko='공백이나 콜론이 없는 절대 경로를 입력하세요. 예: /system/bin/su'
}

_pick_duplicate() {
    zt_pick \
        en='This path is already in the list.' \
        zh='此路径已在列表中。' \
        fr='Ce chemin figure déjà dans la liste.' \
        id='Jalur ini sudah ada dalam daftar.' \
        ja='このパスはすでに一覧にあります。' \
        ko='이 경로는 이미 목록에 있습니다.'
}

_pick_write_failed() {
    zt_pick \
        en='Could not write ~/.termux/su-passthrough.' \
        zh='无法写入 ~/.termux/su-passthrough。' \
        fr='Impossible d’écrire ~/.termux/su-passthrough.' \
        id='Tidak dapat menulis ~/.termux/su-passthrough.' \
        ja='~/.termux/su-passthrough に書き込めませんでした。' \
        ko='~/.termux/su-passthrough에 쓸 수 없습니다.'
}

_pick_unsupported() {
    zt_pick \
        en='Unsupported call.' \
        zh='不支持的调用。' \
        fr='Appel non pris en charge.' \
        id='Panggilan tidak didukung.' \
        ja='サポートされていない呼び出しです。' \
        ko='지원되지 않는 호출입니다.'
}

# ---------- the su paths file ----------

trim() {
    _tr=$1
    while :; do
        case $_tr in
            ' '*) _tr=${_tr#?} ;;
            *' ') _tr=${_tr%?} ;;
            *) break ;;
        esac
    done
    printf '%s' "$_tr"
}

# Same rule as the app's isValidSuPassthroughPath: an absolute path without a
# colon, whitespace or control characters. A quote or backslash is refused too
# because the page request carries the input as JSON.
valid_path() {
    case $1 in
        /*) ;;
        *) return 1 ;;
    esac
    [ ${#1} -gt 1 ] || return 1
    case $1 in
        *:*|*'#'*|*'"'*|*\\*) return 1 ;;
        *[![:print:]]*|*' '*) return 1 ;;
    esac
    return 0
}

# Prints the valid paths in the file, one per line, duplicates dropped.
read_custom_paths() {
    [ -f "$PATHS_FILE" ] || return 0
    _rcp_seen=' '
    while IFS= read -r _rcp_line || [ -n "$_rcp_line" ]; do
        _rcp_path=$(trim "${_rcp_line%%#*}")
        valid_path "$_rcp_path" || continue
        case $_rcp_seen in
            *" $_rcp_path "*) continue ;;
        esac
        _rcp_seen="$_rcp_seen$_rcp_path "
        printf '%s\n' "$_rcp_path"
    done < "$PATHS_FILE"
}

# Replaces the file with the paths read from standard input; an empty list
# removes it. The first change keeps the original in $ZT_PLUGIN_DATA so the
# user can restore it by hand.
write_paths() {
    _wp_list=$(cat)
    mkdir -p "$CONFIG_DIR" || return 1
    if [ ! -f "$BACKUP_FILE" ] && [ -f "$PATHS_FILE" ]; then
        mkdir -p "$ZT_PLUGIN_DATA" 2>/dev/null
        cp "$PATHS_FILE" "$BACKUP_FILE" 2>/dev/null
    fi
    if [ -z "$_wp_list" ]; then
        rm -f "$PATHS_FILE"
        return $?
    fi
    _wp_tmp="$CONFIG_DIR/.su-passthrough.ztmp.$$"
    printf '%s\n' "$_wp_list" > "$_wp_tmp" || { rm -f "$_wp_tmp"; return 1; }
    mv "$_wp_tmp" "$PATHS_FILE" || { rm -f "$_wp_tmp"; return 1; }
    return 0
}

# Returns 2 when the path is already listed; 1 when writing failed.
add_path() {
    _ap_new=$1
    for _ap_old in $(read_custom_paths); do
        [ "$_ap_old" = "$_ap_new" ] && return 2
    done
    {
        read_custom_paths
        printf '%s\n' "$_ap_new"
    } | write_paths
}

remove_path() {
    _rp_target=$1
    for _rp_old in $(read_custom_paths); do
        [ "$_rp_old" = "$_rp_target" ] || printf '%s\n' "$_rp_old"
    done | write_paths
}

build_items() {
    _bi='['
    _bi_sep=
    for _bi_path in $(read_custom_paths); do
        _bi="$_bi$_bi_sep{\"id\":$(zt_json_string "$_bi_path"),\"title\":$(zt_json_string "$_bi_path")}"
        _bi_sep=,
    done
    printf '%s]' "$_bi"
}

# ---------- root probe ----------

# The libsu probe: id plus the manager markers, run in one root shell. Only the
# built-in /system and /data paths appear here because su runs outside PRoot.
probe_root() {
    _pr_cmd=$(cat <<'PROBE'
id
for d in /data/data/*kernelsu* /data/data/*ksu* /data/data/*sukisu* /data/data/*apatch* /data/data/*magisk* /data/data/*fina*; do [ -d "$d" ] && echo "$d"; done
for d in /data/adb/ksu /data/adb/magisk /data/adb/ap; do [ -d "$d" ] && echo "$d"; done
[ -x /data/adb/ksu/bin/ksud ] && /data/adb/ksu/bin/ksud --version 2>/dev/null
[ -x /data/adb/magisk/magisk ] && /data/adb/magisk/magisk -v 2>/dev/null
[ -x /data/adb/ap/bin/apd ] && /data/adb/ap/bin/apd --version 2>/dev/null
PROBE
)
    timeout "$SU_TIMEOUT" su -c "$_pr_cmd" 2>/dev/null
}

rooted() {
    printf '%s\n' "$1" | grep -q '^uid=0'
}

# Prints the manager name matching the earliest entry of data/managers.tsv whose
# pattern appears in the probe output, or nothing when none matches.
detect_manager() {
    printf '%s\n' "$1" | awk -v table="$MANAGERS_FILE" '
        BEGIN {
            r = getline line < table
            while (r > 0) {
                if (line != "" && line !~ /^#/) {
                    n++
                    split(line, f, "\t")
                    name[n] = f[1]
                    pat[n] = tolower(f[2])
                }
                r = getline line < table
            }
        }
        { lines[NR] = tolower($0) }
        END {
            for (i = 1; i <= n; i++) {
                for (j = 1; j <= NR; j++) {
                    if (lines[j] ~ pat[i]) { print name[i]; exit }
                }
            }
        }'
}

# ---------- calls ----------

# Sets _state to the "values"/"items" members of the page answer: the probe
# result for the two info rows and the current custom paths.
collect_state() {
    _auth=$(_pick_denied)
    _mgr=$(_pick_unknown)
    if ! command -v su >/dev/null 2>&1; then
        _auth=$(_pick_no_su)
    else
        _probe=$(probe_root)
        if rooted "$_probe"; then
            _auth=$(_pick_authorized)
            _mgr=$(detect_manager "$_probe")
            [ -n "$_mgr" ] || _mgr=$(_pick_unknown)
        fi
    fi
    _state="\"values\":{\"manager\":$(zt_json_string "$_mgr"),\"authorization\":$(zt_json_string "$_auth")},\"items\":$(build_items)"
}

ui_load() {
    collect_state
    printf '{"ok":true,%s}\n' "$_state"
}

ui_event() {
    _req=$1
    case ${ZT_VALUE_component:-} in
        refresh)
            collect_state
            printf '{"ok":true,%s,"message":%s}\n' "$_state" "$(zt_json_string "$(_pick_checked)")"
            ;;
        add)
            _new=$(printf '%s' "$_req" | sed -n 's/.*"path"[[:space:]]*:[[:space:]]*"\([^"\\]*\)".*/\1/p')
            if [ -z "$_new" ]; then
                case $_req in
                    *'"path":""'*) zt_fail "$(_pick_enter_path)" ;;
                    *) zt_fail "$(_pick_invalid_path)" ;;
                esac
                return 0
            fi
            if ! valid_path "$_new"; then
                zt_fail "$(_pick_invalid_path)"
                return 0
            fi
            add_path "$_new"
            _add_rc=$?
            if [ "$_add_rc" -eq 2 ]; then
                zt_fail "$(_pick_duplicate)"
                return 0
            fi
            if [ "$_add_rc" -ne 0 ]; then
                zt_fail "$(_pick_write_failed)"
                return 0
            fi
            printf '{"ok":true,"values":{"path":""},"items":%s,"message":%s}\n' \
                "$(build_items)" "$(zt_json_string "$(_pick_added "$_new")")"
            ;;
        customPaths)
            remove_path "${ZT_VALUE_item:-}" || { zt_fail "$(_pick_write_failed)"; return 0; }
            printf '{"ok":true,"items":%s,"message":%s}\n' \
                "$(build_items)" "$(zt_json_string "$(_pick_removed)")"
            ;;
        *)
            zt_fail "$(_pick_unsupported)"
            ;;
    esac
}

case $ZT_KIND in
    ui.load)
        cat >/dev/null
        [ "$ZT_OS_ID" = termux ] || { zt_fail "$(_pick_not_termux)"; exit 0; }
        ui_load
        ;;
    ui.event)
        _request=$(cat)
        [ "$ZT_OS_ID" = termux ] || { zt_fail "$(_pick_not_termux)"; exit 0; }
        ui_event "$_request"
        ;;
    *)
        cat >/dev/null
        zt_fail "$(_pick_unsupported)"
        ;;
esac
exit 0
