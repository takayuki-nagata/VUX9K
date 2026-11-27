# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""scripts/check_pins.py: what it lets through and what it refuses, and the tree as it is."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import check_pins  # noqa: E402

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def findings(text, workflow=False):
    return check_pins.check_text("f", text, workflow)


@pytest.mark.parametrize(
    "line",
    [
        f"      - uses: actions/checkout@{SHA} # v7.0.1",
        f"        uses: YosysHQ/setup-oss-cad-suite@{SHA} # v4.1.0",
        "        uses: ./.github/actions/local",
    ],
)
def test_pinned_actions_pass(line):
    assert findings(line, workflow=True) == []


@pytest.mark.parametrize(
    "line, what",
    [
        ("        uses: actions/checkout@v4", "full commit SHA"),
        ("        uses: dtolnay/rust-toolchain@master", "full commit SHA"),
        (f"        uses: actions/checkout@{SHA[:12]} # v7", "full commit SHA"),
        (f"        uses: actions/checkout@{SHA}", "version as a comment"),
        (f"        uses: actions/checkout@{SHA} # pinned", "version as a comment"),
        ("    container: ubuntu:22.04", "digest"),
        ("      image: ghcr.io/o/i:1", "digest"),
    ],
)
def test_unpinned_actions_fail(line, what):
    (f,) = findings(line, workflow=True)
    assert what in f


def test_checked_downloads_pass():
    makefile = (
        '\tcurl -fsSL -o $(F).part $(URL) && \\\n\t\techo "$(SHA)  $(F).part" | sha256sum -c - && mv $(F).part $(F)\n'
    )
    workflow = 'wget -q "$R/$A" "$R/$B"\necho "x  $A" | sha256sum -c -\necho "y  $B" | sha256sum -c -\n'
    assert findings(makefile) == []
    assert findings(workflow) == []


@pytest.mark.parametrize(
    "text, what",
    [
        ("curl -sL https://x/has.tar.gz | tar -xz -C d\n", "piped"),
        ("curl -fsSL $(U) | \\\n\ttar -xjf - -C d\n", "piped"),
        ("curl -fsSL https://x | sh -s -- -y\n", "piped"),
        ("wget -q https://x/sdk.tar.xz\ntar -xf sdk.tar.xz\n", "sha256sum -c"),
        ("IMAGE=ghcr.io/riscv/act4:4.1.0\n", "digest"),
        ("uv pip install --python p https://x/m2h-0.2.0.tar.gz\n", "hash lock"),
        ("uv pip install foo\n", "hash lock"),
        ("pip install -r $HOME/zephyrproject/zephyr/scripts/requirements-base.txt\n", "hash lock"),
        ("pip install git+ssh://git@x/y.git\n", "hash lock"),
        ("uv pip install --require-hashes -r other.txt\n", "hash lock"),
        # one check, of the other file
        ('wget -q "$R/$A" "$R/$B"\necho "x  $A" | sha256sum -c -\n', "$B"),
        ("curl -fsSL -o f.part $(URL)\necho 'x  g.part' | sha256sum -c -\n", "f.part"),
        ("uv tool run west init\n", "unlocked"),
        ("cargo install veryl --version 0.21.0\n", "--locked"),
        ("cargo install veryl --locked\n", "--locked"),
    ],
)
def test_unpinned_inputs_fail(text, what):
    (f,) = findings(text)
    assert what in f


def test_pinned_image_and_installs_pass():
    assert findings(f"IMAGE=ghcr.io/riscv/act4:4.1.0@sha256:{'0' * 64}\n") == []
    assert findings(f"    container: ghcr.io/o/i@sha256:{'0' * 64}", workflow=True) == []
    assert findings(f"      - uses: dtolnay/rust-toolchain@{SHA} # master 2026-11-15", workflow=True) == []
    assert findings("uv pip install --require-hashes -r scripts/requirements-ci.txt\n") == []
    assert findings("cargo install veryl --version 0.21.0 --locked\n") == []


def test_comment_lines_are_not_commands():
    assert findings("# curl -sL https://x | tar -x  (the old way)\n") == []


def test_the_tree_is_pinned():
    for path, workflow in check_pins.scanned_files():
        assert check_pins.check_text(path, (check_pins.REPO_ROOT / path).read_text(), workflow) == []
