#!/bin/sh
# dev.zerotermux.locale — answers kind=info with the current system language.
. "$ZT_PLUGIN_LIB"
. "$ZT_PLUGIN_DIR/scripts/lib.sh"

case $ZT_KIND in
    info)
        _cur=$(current_locale)
        if [ -n "$_cur" ]; then
            _label=$(locale_label "$_cur")
            zt_text "$(zt_pick \
                en="Language: $_label ($_cur)" \
                zh="语言：$_label（$_cur）" \
                fr="Langue : $_label ($_cur)" \
                id="Bahasa: $_label ($_cur)" \
                ja="言語: $_label ($_cur)" \
                ko="언어: $_label ($_cur)")"
        else
            zt_text "$(zt_pick \
                en='Language: not set' \
                zh='语言：未设置' \
                fr='Langue : non définie' \
                id='Bahasa: belum diatur' \
                ja='言語: 未設定' \
                ko='언어: 설정되지 않음')"
        fi
        ;;
    *)
        zt_fail "$(zt_pick en='Unsupported call.' zh='不支持的调用。' fr='Appel non pris en charge.' id='Panggilan tidak didukung.' ja='サポートされていない呼び出しです。' ko='지원되지 않는 호출입니다.')"
        ;;
esac
exit 0
