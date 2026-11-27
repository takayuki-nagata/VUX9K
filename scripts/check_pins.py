#!/usr/bin/env python3
# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""Every external input of the build is pinned by its content, not by a name that can move.

docs/agents/dist-release.md, "Pinning external inputs". Scanned: the workflows, the Makefile and
the shell scripts under scripts/. A finding is printed as FILE:LINE: message; any fails the run.
- a workflow's `uses:` names a full commit SHA and the version it is, as `@<40 hex> # vX.Y.Z`
- a download (curl, wget) is checked with a `sha256sum -c` that names the file, within the next
  few commands, never piped straight into tar or a shell
- a container image is named by digest (`@sha256:`): a registry's image, or a workflow's
  `image:`/`container:`
- pip installs only `--require-hashes -r scripts/requirements-ci.txt`, the hash lock, and no
  tool is fetched by `uv tool run`/`uvx` (unlocked)
- `cargo install` has `--version` and `--locked`
"""

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# A download's check may come this many logical lines (continuations joined) after it
CHECK_WINDOW = 4

USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)(.*)$")
PINNED_USES = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
# `# v7.0.1`, `# 4.1.0`, or a branch's commit as `# master 2026-11-15`
VERSION_COMMENT = re.compile(r"^\s+#\s*(v?\d[\w.-]*|\S+ \d{4}-\d{2}-\d{2})(\s|$)")
DOWNLOAD = re.compile(r"(?<![\w-])(curl|wget)\s")
PIPED = re.compile(r"(?<![\w-])(curl|wget)\s[^|;&]*\|\s*(tar|sh|bash|python3?)\b")
SHA_CHECK = re.compile(r"sha256sum\s+(-c|--check)\b")
IMAGE = re.compile(r"\b(?:ghcr\.io|docker\.io|quay\.io|registry\.[a-z.]+)/[^\s\"']+")
PIP_INSTALL = re.compile(r"\bpip3? install\b(.*)$")
LOCKED_PIP = re.compile(
    r"--require-hashes\b.*\s-r\s+\S*requirements-ci\.txt\b|\s-r\s+\S*requirements-ci\.txt\b.*--require-hashes\b"
)
WORKFLOW_IMAGE = re.compile(r"^\s*-?\s*(image|container):\s*([^\s#{][^\s#]*)")
UV_TOOL = re.compile(r"\buv tool run\b|(?<![\w-])uvx\s")
CARGO_INSTALL = re.compile(r"\bcargo install\b(.*)$")


def logical_lines(text):
    """(first line number, text) per command: backslash continuations joined, comment lines dropped."""
    out: list[tuple[int, str]] = []
    buf, start = "", 0
    for n, raw in enumerate(text.splitlines(), 1):
        line = "" if raw.lstrip().startswith("#") else raw
        if not buf:
            start = n
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        buf += line
        if buf.strip():
            out.append((start, buf))
        buf = ""
    if buf.strip():
        out.append((start, buf))
    return out


def downloaded_files(line):
    """What a curl/wget command writes: its -o/-O file, else the last path part of each URL."""
    words = [w.strip("\"'") for w in line.split()]
    for flag in ("-o", "-O", "--output"):
        if flag in words[:-1]:
            return [words[words.index(flag) + 1]]
    return [w.rsplit("/", 1)[-1] for w in words if "://" in w or w.startswith("$")]


def check_text(name, text, workflow):
    findings = []
    if workflow:
        for n, raw in enumerate(text.splitlines(), 1):
            m = USES.match(raw)
            if not m or m.group(1).startswith("./"):
                continue
            ref, rest = m.group(1).strip("\"'"), m.group(2)
            if not PINNED_USES.match(ref):
                findings.append(f"{name}:{n}: action not pinned by a full commit SHA: {ref}")
            elif not VERSION_COMMENT.match(rest):
                findings.append(f"{name}:{n}: pinned action without its version as a comment: {ref}")
        for n, raw in enumerate(text.splitlines(), 1):
            m = WORKFLOW_IMAGE.match(raw)
            # a registry's image is the check below, on every line
            if m and "@sha256:" not in m.group(2) and not IMAGE.search(m.group(2)):
                findings.append(f"{name}:{n}: container image not pinned by digest: {m.group(2)}")
    lines = logical_lines(text)
    for i, (n, line) in enumerate(lines):
        if PIPED.search(line):
            findings.append(f"{name}:{n}: download piped into an unpacker or shell, unchecked")
        elif dl := DOWNLOAD.search(line):
            # every file it writes needs a check that names it (a check of another file is none)
            checks = [text for _, text in lines[i : i + 1 + CHECK_WINDOW] if SHA_CHECK.search(text)]
            for f in downloaded_files(line[dl.start() :]):
                if not any(f in c for c in checks):
                    findings.append(f"{name}:{n}: download of {f} without a sha256sum -c of it after it")
        for m in IMAGE.finditer(line):
            if "@sha256:" not in m.group(0):
                findings.append(f"{name}:{n}: container image not pinned by digest: {m.group(0)}")
        m = PIP_INSTALL.search(line)
        if m and not LOCKED_PIP.search(m.group(1)):
            findings.append(f"{name}:{n}: pip install not from the hash lock (--require-hashes -r requirements-ci.txt)")
        if UV_TOOL.search(line):
            findings.append(f"{name}:{n}: uv tool run/uvx fetches an unlocked tool")
        m = CARGO_INSTALL.search(line)
        if m and not ("--locked" in m.group(1) and "--version" in m.group(1)):
            findings.append(f"{name}:{n}: cargo install without --version and --locked")
    return findings


def scanned_files():
    res = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    for path in res.stdout.splitlines():
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            yield path, True
        elif path == "Makefile" or (path.startswith("scripts/") and path.endswith(".sh")):
            yield path, False


def main():
    findings = []
    for path, workflow in scanned_files():
        findings += check_text(path, (REPO_ROOT / path).read_text(), workflow)
    for f in findings:
        print(f)
    if findings:
        guide = 'docs/agents/dist-release.md, "Pinning external inputs"'
        print(f"check_pins: {len(findings)} unpinned input(s); {guide}")
        return 1
    print("check_pins: every external input is pinned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
