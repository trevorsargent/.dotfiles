#!/usr/bin/env bash
# Print "composite° / controller" temps (°C) of the NVMe drive backing a mountpoint, or "--".
src=$(findmnt -no SOURCE --target "${1:-/}")
disk=$(lsblk -no PKNAME "$src" 2>/dev/null | head -1)
ctrl=$(basename "$(readlink -f "/sys/block/$disk/device")")
for h in /sys/class/nvme/"$ctrl"/hwmon* /sys/class/nvme/"$ctrl"/device/hwmon/hwmon*; do
  [ -r "$h/temp1_input" ] || continue
  t=$(( $(cat "$h/temp1_input") / 1000 ))
  [ -r "$h/temp2_input" ] && t="$t° / $(( $(cat "$h/temp2_input") / 1000 ))"
  echo "$t"; exit
done
echo "--"
