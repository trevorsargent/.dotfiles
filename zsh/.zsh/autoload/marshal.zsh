# Default daemon address for marshal-shim. The MCP definition
# (claude/.claude/mcp/marshal.json) resolves ${MARSHAL_DAEMON_ADDRESS:-...}
# with this same fallback, but anything running outside that context — the
# statusline, direct marshal-shim invocations — needs it from the environment.
# :- keeps it a default: a value already set (systemd user env, *.local.zsh
# sourced earlier, an ad-hoc override) wins.
export MARSHAL_DAEMON_ADDRESS="${MARSHAL_DAEMON_ADDRESS:-ws://marshal-01.lucid.host:6155}"

# Interactive Codex needs the Marshal bridge to wake on incoming messages.
codex() {
    local arg
    for arg in "$@"; do
        case "$arg" in
            exec|e|review|login|logout|mcp|plugin|mcp-server|app-server|remote-control|completion|update|doctor|sandbox|debug|apply|a|archive|delete|unarchive|cloud|exec-server|features|help|-h|--help|-V|--version|--remote|--remote=*|--no-daemon)
                command codex "$@"
                return $?
                ;;
        esac
    done

    local bin="$(whence -p codex)"
    # The 0.177.4 shared daemon stalls on turn two. Keep Marshal on a
    # private server until the standalone installation changes version.
    if [[ ${bin:A} == */releases/0.177.4-x86_64-unknown-linux-musl/bin/codex ]]; then
        local previous="${bin:A:h:h:h}/0.177.3-x86_64-unknown-linux-musl/bin/codex"
        if [[ -x $previous ]]; then
            MARSHAL_CODEX_BIN="$previous" command marshal-shim codex-run -c check_for_update_on_startup=false "$@"
            return $?
        fi
    fi
    MARSHAL_CODEX_BIN="$bin" command marshal-shim codex-run "$@"
}
