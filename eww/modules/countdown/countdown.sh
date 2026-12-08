#!/usr/bin/env bash

set -euo pipefail

target_date=${1:-}

if [[ -z "$target_date" ]]; then
    year=$(date +%Y)
    target_date="${year}-09-14"

    if [[ $(date +%F) > "$target_date" ]]; then
        target_date="$((year + 1))-09-14"
    fi
fi

now_epoch=$(date +%s)
target_epoch=$(date --date "$target_date 00:00:00" +%s)
seconds_remaining=$((target_epoch - now_epoch))

if ((seconds_remaining <= 0)); then
    printf '00:00:00\n'
    exit 0
fi

minutes_remaining=$(((seconds_remaining + 59) / 60))
days_remaining=$((minutes_remaining / 1440))
hours_remaining=$(((minutes_remaining % 1440) / 60))
minutes_remaining=$((minutes_remaining % 60))

printf '%02d:%02d:%02d\n' \
    "$days_remaining" \
    "$hours_remaining" \
    "$minutes_remaining"
