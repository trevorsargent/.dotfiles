#!/bin/sh
# Install ci-watch for this user and start its timer. Run again after changing
# the script or the units; an existing settings file is kept.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
config=${XDG_CONFIG_HOME:-$HOME/.config}

install -D -m 0755 "$here/ci_watch.py" "$HOME/.local/bin/ci-watch"
install -D -m 0644 "$here/ci-watch.service" "$config/systemd/user/ci-watch.service"
install -D -m 0644 "$here/ci-watch.timer" "$config/systemd/user/ci-watch.timer"
[ -e "$config/ci-watch/ci-watch.conf" ] ||
  install -D -m 0644 "$here/ci-watch.conf" "$config/ci-watch/ci-watch.conf"

systemctl --user daemon-reload
systemctl --user enable --now ci-watch.timer
systemctl --user list-timers ci-watch.timer --no-pager
