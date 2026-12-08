source $HOME/.zsh/init.zsh

# pctl tab completion (added by the pctl installer)
if ! typeset -f compdef > /dev/null; then autoload -Uz compinit; compinit -u; fi
source <(COMPLETE=zsh pctl)

# marshal: subscribe to channel notifications
alias claude='claude --dangerously-load-development-channels server:marshal'
