. "$ZT_PLUGIN_LIB"
zt3_begin || exit 1
name=$(zt3_param name)
zt3_status working
if [ "$name" = fail ]; then
    zt3_fail "no way"
    exit 0
fi
zt3_result "{\"message\":$(zt_json_string "hi $name")}"
