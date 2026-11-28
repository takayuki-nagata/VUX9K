# Releasing

A release is the `make dist` tree that CI built for a commit on `main`, with the noMMU
Linux kernel CI built for it (`make linux-dist`), published only after that very tree and
kernel were tested on the board. A passing STA doesn't prove a bitstream
works (README, "Clock"), so the board test is the gate, and the annotated tag carries
its evidence: `release.yml` publishes only if the tag's `pack.fs sha256` and `linux image
sha256` match the CI artifacts of the tagged commit. Nothing is rebuilt for the release, so it doesn't matter
whether a rebuild would reproduce the same bits.

Versions are tags `vMAJOR.MINOR.PATCH`. They are independent of the stages' own versions,
`STAGE1_VERSION` and `STAGE2_VERSION` (bump each when its stage changes; the second stage gets
the first's in a2, `STAGE2.BIN`'s header carries the second's, and `MANIFEST.json` records
both), and of the VUX9 header version (the file format).
A patch release keeps applications and SD cards working; a release that breaks them,
including one for a later hardware revision, raises the minor or major version and says
so in its tag message (docs/APP_DEVELOPMENT.md, "Hardware revisions and compatibility").

## 1. Get the release candidate

Every push to `main` uploads `vux9k-dist-<sha>` and, from the job `linux`, `vux9k-linux-<sha>`
(kept 90 days) from the CI run:

```sh
SHA=$(git rev-parse origin/main)
RUN=$(gh run list --workflow ci.yml --commit $SHA --event push --status success --json databaseId --jq '.[0].databaseId')
gh run download $RUN --name vux9k-dist-$SHA --dir build/candidate
tar -xzf build/candidate/vux9k-dist.tar.gz -C build/candidate    # -> build/candidate/dist
gh run download $RUN --name vux9k-linux-$SHA --dir build/candidate/linux
```

## 2. Test it on the board

```sh
make test-hw-dist DIST=build/candidate/dist
make test-hw-irq-echo-dist DIST=build/candidate/dist
make test-hw-upgrade DIST=build/candidate/dist
make test-hw-linux-dist DIST=build/candidate/dist LINUX=build/candidate/linux
git switch --detach $SHA && make timing hw-smoke
```

`test-hw-dist` loads the candidate's `pack.fs` and runs the hardware suite with its
second stage and demos (16 tests; it loads `pack.fs` again after each demo that never returns); nothing
is rebuilt (the card stays in the board and must be FAT32). `make test-hw-irq-echo-dist
DIST=build/candidate/dist` runs the interrupt-driven UART echo through the second stage with
the candidate's `IRQECHO.BIN`, then loads its `pack.fs` again. `hw-smoke` runs `hw_test` on every seed of a
local place and route of the same commit, which covers the CPU more thoroughly than the
suite. The candidate's seed is one of them (`MANIFEST.json`); if the local `pack.fs` has
the same SHA-256 as the candidate's, hw-smoke tested exactly its placement (note it in
the tag).

`test-hw-upgrade` is the upgrade from the previous releases (the Makefile's `PREV_RELEASE`
and `V03_RELEASE`, which `make prev-release` fetches from GitHub and checks), its bitstream half,
with the candidate's second stage on the card: v0.3.x's `pack.fs` into SRAM, whose first stage
boots that second stage, which stops at its RV32M check (the card written before the flash);
then the previous release's, whose first stage boots it to its prompt; then the candidate's,
whose first stage boots it too. It doesn't write the card, which must hold the candidate's
second stage (run `test-hw-dist` first). The card half is the emulator's
`sim/emu/test_upgrade.py`, which CI runs: a card as v0.3.x left it through docs/APP_DEVELOPMENT.md's
"Upgrading from v0.3.x" steps, and a card as the previous release left it, which boots and runs
its applications as they are before taking the candidate's second stage and applications.
After the release, `PREV_RELEASE` and `PREV_SHA256` follow it.

`test-hw-linux-dist` puts the candidate's kernel tree on the card (`\VUX9K\LINUX\`: the Image,
the device tree, `BIN\` and `PYLIB.*`, ~9 min the first time (the Image ~6.5 min); `HW_LINUX_FLAGS=--keep-card` when the card
already holds this very tree), loads the candidate's `pack.fs` and boots the kernel through both
stages to the shell's prompt (29.4 s from the load; the console must show the tree's own
`Linux version` line). There it records the memory table (`[MEM]`), runs the boot's commands
of `sim/integration/linux_checks.py` (the system, the user and its home, the card's programs
and text tools, MicroPython with its self-test and REPL, the LEDs and sysmon, pipes, the sample
scripts: 88 commands, each with a `[TIME]` line), sets the clock with `linux-time`,
drives vi, moves files with `linux-put`, `linux-get` and `linux-put-tree`, unmounts the card,
pastes back to back and paced (`[PASTE]`; the paced paste must come through whole), `reboot`s
through the stages to a second boot (the clock carried over), then loads `pack.fs` while Linux
has the card mounted and boots again, where init must check the card (clean or repaired) before
it mounts it, and last loads `pack.fs` again: ~17 min (~9 of them the put) in all.

## 3. Tag

```sh
python3 scripts/release_check.py template build/candidate/dist --linux build/candidate/linux --version vX.Y.Z > build/tag-message.txt
$EDITOR build/tag-message.txt      # fill in the results, compatibility and the release notes
python3 scripts/release_check.py verify build/candidate/dist build/tag-message.txt --linux build/candidate/linux --commit $SHA
git tag -a vX.Y.Z $SHA -F build/tag-message.txt --cleanup=verbatim
git push origin vX.Y.Z
```

The message is three parts separated by blank lines: the version, the fields (one
`key: value` per line), and the release notes in Markdown (`--cleanup=verbatim` keeps
their `#` headings, which git would otherwise strip as comments). The template takes the
commit, the `pack.fs` hash, the seed and both stages' versions from the dist and the Image's
hash from the kernel, and `verify` checks the hashes and the versions against them again.
Fill in every `<fill in>`:
- `test-hw`, `hw-smoke`, `test-hw-upgrade` and `test-hw-linux`: the board results of step 2.
- `compatibility`: whether the previous release's applications and SD cards keep working;
  if they don't, why the minor or major version went up.
- The release notes: what changed since the previous release, how to upgrade, and any
  host setup a user must redo.

`release.yml` then checks that the tag is annotated and on `main`, downloads the CI
artifacts of the tagged commit, runs `release_check.py verify` (SHA256SUMS, clean builds
of that commit, `pack.fs` and the Image equal to the tested ones, results filled in) and
publishes: the archive `vux9k-<tag>-linux-x86_64.tar.gz` (`linux-x86_64` is the host the
emulator and tools run on), the bitstream and the Zephyr BSP on their own, the kernel as
`vux9k-<tag>-kernel.tar.gz` (its `VUX9K/LINUX/` goes on the card), and `SHA256SUMS`, with release notes from `release_check.py notes`: the fields in a
code block, then the tag's release notes.

## Trying the workflow without publishing

Tag with a name that doesn't start with `v` (pushing it doesn't start `release.yml`) and
start a dry run, which does everything but publish and keeps the assets as a workflow
artifact:

```sh
git tag -a dryrun-1 $SHA -F build/tag-message.txt --cleanup=verbatim && git push origin dryrun-1
gh workflow run release.yml -f tag=dryrun-1 -f dry_run=true
```

Delete the tag afterwards (`git push origin :dryrun-1 && git tag -d dryrun-1`).

## When it fails

- **No artifact** (`vux9k-dist-<sha>` or `vux9k-linux-<sha>`: the CI run is older than 90
  days, or it failed): re-run CI for the commit, then test the new artifacts (step 2) and tag
  again. A rebuild may or may not produce the same `pack.fs`; the Image is the same only from the
  same cached `build/buildroot` (the banner names the toolchain's commit: docs/agents/linux.md,
  "Reproducible builds"); only tested ones are published.
- **`pack.fs` mismatch:** the tag names a bitstream other than CI's for that commit, e.g.
  the board test used a local build. Test the CI artifact itself.
- **Image mismatch:** the tag names a kernel other than CI's for that commit, e.g. the board
  test used a local `make linux-dist` (another toolchain build, another banner). `test-hw-linux-dist` checks that the console prints the
  tree's own `Linux version` line, so a run with `--keep-card` fails on another build left on
  the card.
- To retry a tag, delete it (`git push origin :vX.Y.Z`, `git tag -d vX.Y.Z`) and push it
  again, or run `release.yml` by hand with `dry_run` off.
