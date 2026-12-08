#!/usr/bin/env bash

set -euo pipefail

config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
runtime_dir="${XDG_RUNTIME_DIR:-/tmp}"
runtime_config="$runtime_dir/hyprlock-${UID}.conf"
temp_config="$(mktemp "${runtime_config}.XXXXXX")"
trap 'rm -f "$temp_config"' EXIT

lock_output=$(lua - "$config_home/hypr/conf/outputs.lua" <<'LUA'
local outputs = assert(loadfile(arg[1]))()
assert(type(outputs.lock) == "string" and outputs.lock:match("^[%w_.:-]+$"), "invalid lock output")
io.write(outputs.lock)
LUA
)

sed "s|@LOCK_OUTPUT@|$lock_output|g" \
    "$config_home/hypr/hyprlock.conf" > "$temp_config"
mv "$temp_config" "$runtime_config"
trap - EXIT

exec hyprlock --config "$runtime_config" "$@"
