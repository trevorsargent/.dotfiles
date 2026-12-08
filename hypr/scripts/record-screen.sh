#!/usr/bin/env bash
set -u

mode="${1:-region}"
output_dir="$HOME/Videos/Screen Recordings"
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
pid_file="$runtime_dir/hypr-wf-recorder.pid"
output_file_file="$runtime_dir/hypr-wf-recorder.output"

# Any recording shortcut stops the recording started by this script.
if [[ -s "$pid_file" ]]; then
    pid="$(cat "$pid_file")"
    if kill -0 "$pid" 2>/dev/null; then
        kill -INT "$pid"
        exit 0
    fi
    rm -f "$pid_file" "$output_file_file"
fi

if ! command -v wf-recorder >/dev/null 2>&1; then
    notify-send -u critical "Screen recording unavailable" "Install the native package: sudo pacman -S wf-recorder"
    exit 1
fi

case "$mode" in
    region)
        geometry="$(slurp -d)" || exit 0
        ;;
    window)
        monitors="$(hyprctl -j monitors)"
        workspace_ids="$(jq -r 'map(.activeWorkspace.id) | join(",")' <<<"$monitors")"
        boxes="$(hyprctl -j clients | jq -r --arg ids "$workspace_ids" '
            ($ids | split(",") | map(tonumber)) as $visible
            | .[]
            | select(.workspace.id as $id | $visible | index($id))
            | "\(.at[0]),\(.at[1]) \(.size[0])x\(.size[1])"
        ')"
        [[ -n "$boxes" ]] || exit 0
        geometry="$(slurp -r <<<"$boxes")" || exit 0
        ;;
    monitor|output)
        geometry="$(slurp -or)" || exit 0
        ;;
    *)
        notify-send -u critical "Screen recording" "Unknown capture mode: $mode"
        exit 2
        ;;
esac

mkdir -p "$output_dir"
output="$output_dir/$(date '+%Y-%m-%d %H-%M-%S').mov"
printf '%s
' "$output" > "$output_file_file"

wf-recorder -g "$geometry" -f "$output" &
pid=$!
printf '%s
' "$pid" > "$pid_file"
notify-send "Recording started" "$mode → $output"

wait "$pid"
status=$?

# Do not remove state belonging to a newer recording.
if [[ -f "$pid_file" ]] && [[ "$(cat "$pid_file")" == "$pid" ]]; then
    rm -f "$pid_file" "$output_file_file"
fi

if [[ -s "$output" ]]; then
    notify-send "Recording saved" "$output"
    # Copy the recording to clipboard
    wl-copy < "$output"
    notify-send "Recording copied to clipboard" "$output"
else
    rm -f "$output"
    notify-send -u critical "Recording failed" "wf-recorder exited with status $status"
fi
