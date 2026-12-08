#!/bin/bash
# Stream latency forever. fping exits when DNS or the network is unavailable at
# startup, so retry it instead of leaving Eww's deflisten stuck at its initial
# value until the entire dock is restarted.
set -u

host=${1:?"usage: ${0##*/} HOST"}
export LC_ALL=C

while true; do
    fping -l "$host" 2>&1 | awk '
        /timed out|unreachable|not found|Name or service not known/ {
            print "---"
            fflush()
            next
        }
        match($0, /[0-9.]+ ms/) {
            value = substr($0, RSTART, RLENGTH)
            sub(/ ms$/, "", value)
            print value
            fflush()
        }
    '

    # Publish the disconnected state immediately, then keep trying until the
    # host and route return. Eww terminates this loop when the listener closes.
    echo "---"
    sleep 2
done
