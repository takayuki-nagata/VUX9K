---
paths:
  - "scripts/make_dist.py"
  - "scripts/check_dist.py"
  - "scripts/release_check.py"
  - "scripts/check_pins.py"
  - "scripts/requirements-ci.*"
  - ".github/**"
  - "docs/*.md"
---

# Distribution and releases

Read before changing `make dist`, the release scripts or workflows, or the application docs. Index and the rules that apply everywhere: [`AGENTS.md`](../../AGENTS.md).

## Distribution and releases: `make dist`, tags vouch for a board test

`make dist` (`scripts/make_dist.py`) assembles `build/dist/`, what an application
developer gets (docs/APP_DEVELOPMENT.md is its guide); `make check-dist` copies it away
from the repo and runs the demos with the shipped emulator and Python module, then
`release_check.py selftest`. CI runs both after `make sta` and, on pushes, uploads the tree
as `vux9k-dist-<sha>`. The Linux kernel is not in it: CI's job `linux` uploads `make
linux-dist`'s tree as `vux9k-linux-<sha>` (linux.md, "What exists, and where it runs"). `release.yml` publishes the dist's artifact for an annotated `v*` tag only
if the tag message's `pack.fs sha256` matches it and its `linux image sha256` the kernel's
`vux9k-linux-<sha>`, which it attaches as `vux9k-<tag>-kernel.tar.gz` (docs/RELEASING.md): tag
the commit whose CI artifacts were tested on the board, never a local build. The upgrade from the previous
release (`PREV_RELEASE`, v0.4.0: its cards, applications and bitstream keep working) and from
v0.3.x (`V03_RELEASE`, v0.3.0, the breaking upgrade) is tested on the board (`test-hw-upgrade`,
the bitstreams) and on the emulator (`sim/emu/test_upgrade.py`: v0.3.x's card through docs/APP_DEVELOPMENT.md's "Upgrading from
v0.3.x" steps, command by command, so change the two together; the previous release's card
against section 6's promise, its applications running as they are under both second stages,
then the same steps from `install-stage2` on). After a
release, `PREV_RELEASE`/`PREV_SHA256` follow it; a release that breaks cards gets its own
variable like `V03_RELEASE` while its upgrade steps are documented. The tag message's
fields (`release_check.py`'s `FIELDS`, all required) and the release notes built from it
(`release_check.py notes`) live in that script, not in the workflow. Keep in sync:
- The dist's contents live in `make_dist.py`'s `FILES` (plus what it writes itself: the
  Zephyr BSP, `BSP_ARCHIVE`, and `THIRD_PARTY_LICENSES.txt` from `LINKED_CRATES`, so a new
  binary that links registry crates gets an entry there, and MicroPython's and bc_clone_py's
  `LICENSE` from the trees `--micropython-dir` and `--bc-clone-py-dir` name, the ones `MPY.BIN` was
  built from), `check_dist.py`'s `REQUIRED` (and
  `CARD_FILES`, the v4 files' mode and load address) and docs/APP_DEVELOPMENT.md; the docs'
  Python examples are `check_dist.PY_EXAMPLE` and `PY_CARD_EXAMPLE`, verbatim.
- MANIFEST's tool pins are parsed from `ci.yml` and the Makefile (the Hack toolchain's
  URLs); `make_dist.py` fails if a pattern stops matching, so update `PINS` when either
  changes shape.
- The distribution is for applications: the card's files as they go on it (`sd/VUX9K/`:
  `STAGE2.BIN`, the demos' v4 files in `APPS/`; the first stage is in the bitstream), the
  demos' raw images for the emulator (`demos/`: applications start there with
  `--no-firmware --load IMAGE --mode riscv|hack`), and the first stage's ROM image (the
  `firmware.hex` the bitstream bakes in, under the dist's `emu` directory) only so that the
  emulator boots a card image as the board does (`--firmware emu/firmware --sd`); besides
  them the bitstream (`bitstream/pack.fs`), `tools/`, the Hack demo's C sources (`hack/`) and
  the Zephyr BSP; no SD images (`vux_tool.py mkfat` makes them, as `check_dist`'s card run does).
- What applications may rely on is docs/APP_DEVELOPMENT.md, "Hardware revisions and
  compatibility": a patch release keeps applications and SD cards working; a release that
  breaks them raises minor/major and says so in its tag message's required
  `compatibility` field.

## Pinning external inputs

Everything the build fetches is pinned by its content, so a re-pushed tag, a replaced release
asset or a new PyPI upload can't change what CI runs. `scripts/check_pins.py` (in `make
check`, tested by `sim/emu/test_check_pins.py`) refuses the forms that aren't, in the
workflows, the Makefile and `scripts/**/*.sh`:
- **Actions** by full commit SHA with the version as a comment, `uses: owner/repo@<40 hex> #
  vX.Y.Z` (a branch, `dtolnay/rust-toolchain`, gets `# master <date>`). The SHA is the tag's
  commit: `gh api repos/<o>/<r>/git/ref/tags/<tag>`, and for an annotated tag (`object.type`
  `tag`) `gh api repos/<o>/<r>/git/tags/<sha> --jq .object.sha`. Read the release notes of
  every major you cross for the inputs we use. They are updated by hand, before a release.
- **Downloads** go to a file, are checked with `sha256sum -c`, then unpacked: the Makefile's
  `fetch_archive` (sources into `vendor/`) and `fetch_checked` (`install-has`,
  `install-msp430-gcc`), ci.yml's Zephyr SDK and its riscv toolchain (unpacked by CI, since
  the SDK's `setup.sh` fetches it unchecked). A new sha256 comes from a fresh download,
  compared with the upstream's published one where there is one (sdk-ng's `sha256.sum`,
  GitHub's asset digests: `gh release view <tag> -R <o>/<r> --json assets`).
- **Python packages** only from the hash lock `scripts/requirements-ci.txt` (`make
  python-deps`, also `make setup`; CI's jobs and `install-hack-tools` use it), compiled from
  `scripts/requirements-ci.in` with the command in its header. m2h (hack_tools' release
  wheel: an sdist would fetch its build backend outside the lock) and Zephyr's own `requirements-base.txt` (at the pinned zephyr) are in it, so
  `pip install <URL>` and `-r` of a fetched file are gone, and so is `uv tool run` (an
  unlocked tool: CI runs the lock's `west`).
- **Container images** by digest (`IMAGE=…:4.1.0@sha256:…` in `scripts/act4/generate.sh`);
  the ACT4 ELFs' key hashes generate.sh, so a new digest regenerates them.
- **Git**: submodules and riscv-tests are commits already. Zephyr is initialized from its tag
  and CI fails unless the tag still names the commit it pinned (`rev-parse HEAD`); its
  modules are commits in its `west.yml`.
- **Cargo**: `cargo install` with `--version` and `--locked`; every crate's `Cargo.lock` is
  committed. apt packages come unpinned from Ubuntu's signed archive.

ci.yml runs with `permissions: contents: read` and checks out with `persist-credentials:
false`; release.yml asks for `contents: write` and `actions: read` only.
