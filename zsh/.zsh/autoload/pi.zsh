# Pi CLIs are exposed individually in ~/.local/bin and use the system Node.
# Remove inherited bundle paths too, so re-sourcing fixes an existing shell.
_pi_clean_path=()
for _pi_path in "$path[@]"; do
    if [[ $_pi_path != "$HOME/.local/share/pi-node/"node-*/bin &&
          $_pi_path != "$HOME/.local/share/pi-node/current/bin" ]]; then
        _pi_clean_path+=("$_pi_path")
    fi
done
path=("$_pi_clean_path[@]")
unset _pi_clean_path _pi_path
