# .dotfiles

Cross-platform dotfiles: full Hyprland desktop on Arch Linux, shell + git config on macOS.

# one step install for arch

Pipe `bootstrap.sh` from the `main` branch into `sh`, passing this repository's clone URL, which it clones into `./.dotfiles`:

`curl -fsSL <raw URL of bootstrap.sh> | sh -s -- <clone URL>`

# manual install (arch or macos)

1. Clone this repository
2. `cd` into `.dotfiles`
3. Run `./install.sh` — on Arch this installs the full desktop; on macOS it stows just the `zsh`, `git`, `osx`, and `claude` packages (Homebrew required)
4. Open up new window to initiate `zsh` shell

Re-running `./install.sh` is safe. Day to day you shouldn't need to: every interactive shell checks whether the repo has moved and re-syncs in the background when it has, so a `git pull` on one machine lands everywhere you open a terminal. Force it with `dotsync`, and see what happened in `$TMPDIR/dotfiles-sync.log`.

If a machine already had config where a symlink belongs, sync moves it to `~/.dotfiles-backup/<timestamp>/` rather than clobbering it — worth a look after the first run on a new box.

`dotsync` also installs what's missing: `stow` via the system package manager, and `marshal-shim` (statusline + MCP server) via `cargo`. The automatic background sync deliberately doesn't — it only notes them in the log — since installing means sudo prompts and long compiles that have no business running behind a shell start. Neither is auto-upgraded; `cargo install marshal-shim` when you want a newer one.

## Colors

if youd like to override the colors, check out the colors.base.zsh. Make a copy of it into colors.local.zsh and change anything you'd like

## Claude Code

The `claude` package syncs Claude Code's config — `CLAUDE.md`, `settings.json`, `agents/`, and hand-written `skills/` — into `~/.claude`. It deliberately leaves out everything else that lives there (session transcripts, credentials, plugin caches), which is the bulk of the directory.

MCP servers can't be symlinked into place, because Claude Code only reads them from `~/.claude.json`, which isn't synced. Each one gets a definition file in `claude/.claude/mcp/` instead, and `./install.sh` registers them — so adding a server is a matter of dropping a `<name>.json` in that directory and re-running the installer.

Machine-specific settings go in `~/.claude/settings.local.json`; it stays untracked, same idea as `colors.local.zsh`.

Plugin marketplaces aren't synced, because each one's source names a repository. `settings.json` enables the plugins by id; on a new machine, add each marketplace once with `claude plugin marketplace add --scope local <source>`, then `claude plugin install <plugin>@<marketplace>`. Without `--scope local`, the command also writes the source into `settings.json`, which is this repository.

## ci-watch

`ci-watch/` holds a user-level systemd timer that posts failed GitHub Actions runs to the Infinitary Inbox every 30 seconds. It is not a stow package and `dotsync` leaves it alone: it belongs only on the Linux computer that runs Infinitary, where `ci-watch/install.sh` installs and starts it. See `ci-watch/README.md`.

# GTK Theme

Fluent GTK theme (`Fluent-gtk-theme`)

# Requirements

hyprland (arch)
stow
zoxide, fzf

### Hyprland Plugins

hyprsplit is a Lua library, not a hyprpm plugin: clone it into `~/.config/hypr/hyprsplit` before the first Hyprland start (see `hypr/LUA-MIGRATION.md`).
