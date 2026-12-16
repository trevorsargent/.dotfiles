#/bin/sh

# this script assumes: 
# 1. archlinux
# 2. you have sudo rights


# this script will:
# 1. update the system
# 2. install git and base-devel
# 3. install hyprland

# 4. clone the dotfiles repository
# 5. run the install script in the dotfiles repository

# The clone URL is the first argument rather than written here, because
# committed files name no repositories. Checked before the system update so a
# missing URL stops the script before it changes anything.
repo="${1:?usage: bootstrap.sh <clone URL of the dotfiles repository>}"

sudo pacman -Syu --noconfirm git

git clone "$repo" .dotfiles

cd .dotfiles

./install.sh