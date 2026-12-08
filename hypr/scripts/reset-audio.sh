#!/usr/bin/env bash

set -euo pipefail

headphones="alsa_output.usb-SteelSeries_Arctis_7X_-00.analog-stereo"

sink_exists() {
    pactl list short sinks | awk '{print $2}' | grep -Fxq "$headphones"
}

systemctl --user restart pipewire-media-session.service

for _ in {1..20}; do
    sink_exists && break
    sleep 0.25
done

if ! sink_exists; then
    notify-send "Audio reset failed" "Headphones did not reappear"
    exit 1
fi

pactl set-default-sink "$headphones"
while read -r input _; do
    pactl move-sink-input "$input" "$headphones" || true
done < <(pactl list short sink-inputs)

notify-send "Audio reset" "Headphones restored"
