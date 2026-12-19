. "$ZT_PLUGIN_LIB"
zt3_begin || exit 1
case $(zt3_method) in
    intercept/before) zt3_proceed '{"environment":{"id":1},"variables":{"SH":"1"}}' ;;
    intercept/after) zt3_return '{"a":{"SH":"1"},"tagged":true}' ;;
esac
