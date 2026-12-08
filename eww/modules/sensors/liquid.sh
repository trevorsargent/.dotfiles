#!/bin/bash
set -o pipefail

timeout 3s liquidctl --match 'NZXT Kraken 2024 Plus' status --json 2>/dev/null |
  jq -er '[.[].status[] | select(.key == "Liquid temperature") | .value | numbers][0] // empty' ||
  printf '%s\n' '--'
