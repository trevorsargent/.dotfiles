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
            exec|e|review|login|logout|mcp|plugin|mcp-server|app-server|remote-control|completion|update|doctor|sandbox|debug|apply|a|archive|delete|unarchive|cloud|exec-server|features|help|-h|--help|-V|--version|--remote|--remote=*)
                command codex "$@"
                return $?
                ;;
        esac
    done

    MARSHAL_CODEX_BIN="$(whence -p codex)" command marshal-shim codex-run "$@"
}
