#!/bin/sh
# dev.zerotermux.locale — answers panel.load and panel.submit for the
# language picker panel. Request JSON arrives on stdin; the environment
# variables of protocol v2 section 3 carry everything else.
. "$ZT_PLUGIN_LIB"
. "$ZT_PLUGIN_DIR/scripts/lib.sh"

case $ZT_KIND in
    panel.load)
        _cur=$(current_locale)
        _opts=''
        while IFS='|' read -r _value _label _dnf; do
            case $_value in ''|\#*) continue ;; esac
            _opts="$_opts{\"value\":$(zt_json_string "$_value"),\"label\":$(zt_json_string "$_label")},"
        done < "$LOCALES_FILE"
        _opts=${_opts%,}
        _values='{}'
        [ -n "$_cur" ] && _values="{\"language\":$(zt_json_string "$_cur")}"
        printf '{"ok":true,"values":%s,"options":{"language":[%s]}}\n' "$_values" "$_opts"
        ;;
    panel.submit)
        _loc=$ZT_VALUE_language
        if ! locale_entry "$_loc" >/dev/null; then
            zt_fail "$(zt_pick \
                en='Unknown language.' \
                zh='未知的语言。' \
                fr='Langue inconnue.' \
                id='Bahasa tidak dikenal.' \
                ja='不明な言語です。' \
                ko='알 수 없는 언어입니다.')"
            exit 0
        fi
        _label=$(locale_label "$_loc")
        zt_status "$(zt_pick \
            en="Setting the system language to $_label…" \
            zh="正在把系统语言设为 $_label……" \
            fr="Définition de la langue du système sur $_label…" \
            id="Mengatur bahasa sistem ke $_label…" \
            ja="システム言語を $_label に設定中…" \
            ko="시스템 언어를 $_label(으)로 설정하는 중…")"
        if ! apply_locale "$_loc"; then
            zt_fail "$(zt_pick \
                en="Could not set the system language to $_label. The package manager output is in the log." \
                zh="无法把系统语言设为 $_label，详情见日志。" \
                fr="Impossible de définir la langue du système sur $_label. Le journal contient le détail." \
                id="Tidak dapat mengatur bahasa sistem ke $_label. Rincian ada di log." \
                ja="システム言語を $_label に設定できませんでした。詳細はログを参照してください。" \
                ko="시스템 언어를 $_label(으)로 설정할 수 없습니다. 자세한 내용은 로그를 참조하세요.")"
            exit 0
        fi
        zt_ok "$(zt_pick \
            en="Language set to $_label. It takes effect in newly opened terminals." \
            zh="系统语言已设为 $_label，新打开的终端中生效。" \
            fr="Langue définie sur $_label. Elle prend effet dans les nouveaux terminaux." \
            id="Bahasa diatur ke $_label. Berlaku di terminal yang baru dibuka." \
            ja="言語を $_label に設定しました。新しく開いたターミナルから有効です。" \
            ko="언어가 $_label(으)로 설정되었습니다. 새로 여는 터미널부터 적용됩니다.")"
        ;;
    *)
        zt_fail "$(zt_pick en='Unsupported call.' zh='不支持的调用。' fr='Appel non pris en charge.' id='Panggilan tidak didukung.' ja='サポートされていない呼び出しです。' ko='지원되지 않는 호출입니다.')"
        ;;
esac
exit 0
