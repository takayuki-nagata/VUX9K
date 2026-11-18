#!/bin/sh
# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

# buildroot's post-build script, $1 the target directory. The initramfs' /init is this tree's
# (package vux9k-init: /dev, /proc, the SD card on /mnt/sd, the login shell on the console), so
# no inittab: busybox init doesn't run. Its earlier files go, and memprobe's copy in the
# initramfs from before it went to the card only, as buildroot keeps a target directory between
# builds, as does /etc/motd, whose lines the profile now holds itself.
set -eu
rm -f "$1/etc/inittab" "$1/etc/init.d/sdcard" "$1/usr/bin/memprobe" "$1/etc/motd"
mkdir -p "$1/mnt/sd" "$1/run" "$1/root"
# /run for every user, as /tmp is (the sticky bit: a user's files are its own to remove): the
# login user's shell writes the card's pylib's /run/pylib.ver there
chmod 1777 "$1/run"

# The system's name and version (VUX9K_VERSION: the Makefile's linux-rootfs exports `git
# describe`, as make linux-dist's MANIFEST.json has it in git_describe): /etc/os-release in
# place of buildroot's (its usr/lib/os-release, with the link in /etc to it, kept so), and the
# motd, which the profile shows
VERSION=${VUX9K_VERSION:-unknown}
mkdir -p "$1/usr/lib"
cat > "$1/usr/lib/os-release" <<OS
NAME="VUX9K Linux"
ID=vux9k
VERSION="$VERSION"
VERSION_ID=$VERSION
PRETTY_NAME="VUX9K Linux $VERSION"
OS
ln -sf ../usr/lib/os-release "$1/etc/os-release"
MOTD="VUX9K Linux $VERSION (noMMU RV32IMA, 8 MB)
The card is /mnt/sd, its programs in /mnt/sd/VUX9K/LINUX/BIN (vi, grep, awk, tar, ...)
Try: python, ledctl, meminfo, root, reboot"

# The login shell's (-/bin/sh) profile: the card's programs (make linux-dist's VUX9K/LINUX/BIN/)
# after the initramfs' own; HOME is init's (the login user's home on the card, where its shell
# starts) or vuxctl root's (/root); vi as the editor; TERM what busybox's vi and less send (VT100's
# escape sequences, no terminfo here); MPY's modules where the card's pylib extracts them (MPY's
# own default too, for a program not started from this shell: the variant's
# MICROPY_PY_SYS_PATH_DEFAULT). The prompt user@host:dir (busybox's FEATURE_EDITING_FANCY_PROMPT:
# \w shows HOME as ~, \$ is # for root; in double quotes, each backslash doubled), which the
# tests wait for (linux_checks.PROMPT); the user is $USER as the profile runs (init's and
# vuxctl root's environment), not \u, whose getpwuid opens and reads /etc/passwd through stdio
# at every prompt. Then the motd, one echo of its lines (written into the profile here: no
# file read), and a line from /proc/meminfo's first two lines, with the shell's builtins only:
# an exec of busybox (cat) at every start of the shell would need a second copy of it in RAM.
# hush's read takes a byte a system call, with a ppoll and two sigprocmasks around each: the
# motd read from /etc/motd so was ~700 system calls at every start of the shell, so the reads
# are /proc/meminfo's two lines only. This hush drops a loop's redirection after its first pass, so each read
# takes the file's descriptor (docs/agents/linux.md, "Memory budget"). Then pylib from the
# card, sourced (no exec of busybox for it): VUX9K/LINUX/PYLIB.TAR extracted when it changed
# (docs/agents/linux.md, "MicroPython"); once a boot, by pylib's /run/pylib.ver in the
# initramfs, as init starts the shell again whenever it exits. Last the user's own
# $HOME/.profile, when there is one (/etc/skel's, which init copies into a new home)
cat > "$1/etc/profile" <<'SH'
export PATH=/sbin:/usr/sbin:/bin:/usr/bin:/mnt/sd/VUX9K/LINUX/BIN
export EDITOR=vi TERM=vt100
export MICROPYPATH=/mnt/sd/VUX9K/LINUX/PYLIB
PS1="$USER@\\h:\\w\\$ "
SH
printf 'echo "%s"\n' "$MOTD" >> "$1/etc/profile"
cat >> "$1/etc/profile" <<'SH'
# /proc/meminfo's first two lines, MemTotal and MemFree: "Name: N kB"
exec 3</proc/meminfo
read -r motd_line motd_total motd_line <&3
read -r motd_line motd_free motd_line <&3
exec 3<&-
echo "Memory: $motd_free kB free of $motd_total kB"
unset motd_line motd_total motd_free
if [ ! -e /run/pylib.ver ] && [ -f /mnt/sd/VUX9K/LINUX/BIN/pylib ]; then
	. /mnt/sd/VUX9K/LINUX/BIN/pylib
fi
if [ -r "$HOME/.profile" ]; then
	. "$HOME/.profile"
fi
SH

# What init copies into the login user's new home on the card (linux_workspace/userland/init/:
# the regular files directly in /etc/skel): a .profile to start from and a sample script. Each
# file here is a page of RAM for good (ramfs), so they stay few and small
mkdir -p "$1/etc/skel"
cat > "$1/etc/skel/.profile" <<'SH'
# ~/.profile: the login shell reads it after /etc/profile, at each of its starts (init starts
# the shell again when it exits: `exit` reads it again, as does a reboot). It is on the card,
# as is all of your home: edit it with vi. This busybox shell (hush) has no functions, no $( )
# and no arithmetic. For example:
#   export PATH="$PATH:$HOME/bin"
#   echo "Welcome back, $USER"
#   ledctl load
SH
cat > "$1/etc/skel/hello.sh" <<'SH'
#!/bin/sh
# A sample script in your home on the card: ./hello.sh runs it (every file on the card is
# executable). Edit it with vi.
echo "Hello, $USER! Your home is $HOME, on the card."
SH
