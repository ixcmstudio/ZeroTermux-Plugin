. "$ZT_PLUGIN_LIB"
zt3_begin || exit 1
case $(zt3_method) in
    intercept/before) zt3_proceed '{"environment":{"id":1},"variables":{"SH":"1"}}' ;;
esac
