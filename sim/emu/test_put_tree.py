# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

"""tools/vux_tool.py's put-tree: a host directory onto the card through the second stage,
the files the card already has the same (size and the second stage's crc) skipped. The
decision on a model card (put_files), the walk of the host's tree (tree_files), and the
command on the emulator's second stage."""

import binascii
import sys

import pytest
from s1_env import S2_PROMPT, card, stage2, start
from vux9k import EmuClock, EmuSerial, vux_tool

S2 = "VUX9K/STAGE2.BIN"


class ModelCard:
    """put_files' card as a dict ({path: data}), counting what it is asked."""

    def __init__(self, files=None, crc=True):
        self.files = dict(files or {})
        self.dirs = {""}
        for p in self.files:
            self.mkdir_p(p.rpartition("/")[0])
        self.has_crc = crc
        self.puts, self.crcs = [], []

    key = staticmethod(str.upper)

    def listdir(self, path):
        if path not in self.dirs:
            return None
        out: dict[str, int | None] = {}
        for p, data in self.files.items():
            parent, _, name = p.rpartition("/")
            if parent == path:
                out[name.upper()] = len(data)
        for d in self.dirs:
            parent, _, name = d.rpartition("/")
            if d and parent == path:
                out[name.upper()] = None
        return out

    def mkdir_p(self, path):
        parts = path.split("/") if path else []
        self.dirs |= {"/".join(parts[:i]) for i in range(1, len(parts) + 1)}

    def crc(self, path, size):
        self.crcs.append(path)
        if not self.has_crc:
            return None
        data = self.files[path]
        return binascii.crc32(data) & 0xFFFFFFFF, len(data)

    def put(self, path, data):
        self.puts.append(path)
        self.files[path] = data
        return f"[PUT] OK {len(data)} bytes"


TREE = {"A/ONE.TXT": b"one\n", "A/B/TWO.BIN": bytes(range(200)), "TOP.TXT": b"top\n"}


def test_put_files_sends_what_differs():
    c = ModelCard()
    sent, same = vux_tool.put_files(c, TREE)
    assert sent == list(TREE) and same == [] and c.files == TREE
    assert c.crcs == [], "nothing was on the card to compare"
    # Again: all the same, each checked by its CRC
    c.puts.clear()
    sent, same = vux_tool.put_files(c, TREE)
    assert sent == [] and same == list(TREE) and c.puts == [] and c.crcs == list(TREE)
    # The same size, other bytes (PYLIB.VER's case), and another size: both sent
    changed = dict(TREE, **{"A/ONE.TXT": b"ONE\n", "TOP.TXT": b"top, longer\n"})
    c.crcs.clear()
    sent, same = vux_tool.put_files(c, changed)
    assert sent == ["A/ONE.TXT", "TOP.TXT"] and same == ["A/B/TWO.BIN"]
    assert c.crcs == ["A/ONE.TXT", "A/B/TWO.BIN"], "a CRC only for the files of the same size"
    # force: every file, no CRC
    c.crcs.clear()
    sent, _ = vux_tool.put_files(c, changed, force=True)
    assert sent == list(changed) and c.crcs == []


def test_put_files_without_crc_sends_files_of_the_same_size():
    c = ModelCard(TREE, crc=False)
    sent, same = vux_tool.put_files(c, TREE)
    assert sent == list(TREE) and same == []


def test_put_files_refuses_a_file_where_the_card_has_a_directory():
    c = ModelCard({"A/B/TWO.BIN": b"x"})
    with pytest.raises(vux_tool.S2Error, match="a directory on the card"):
        vux_tool.put_files(c, {"A/b": b"x"})
    assert c.puts == []


def test_put_files_reports_each_put():
    seen = []
    vux_tool.put_files(ModelCard(), TREE, on_put=lambda p, d, s: seen.append((p, len(d))))
    assert seen == [(p, len(d)) for p, d in TREE.items()]


def write_tree(root, files):
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def test_tree_files_walks_in_name_order(tmp_path):
    write_tree(tmp_path, {"Z.TXT": b"z", "A/X.TXT": b"x", "A/B/Y.TXT": b"y", "B.TXT": b"b"})
    (tmp_path / "EMPTY" / "SUB").mkdir(parents=True)
    files, empty = vux_tool.tree_files(str(tmp_path))
    assert list(files) == ["B.TXT", "Z.TXT", "A/X.TXT", "A/B/Y.TXT"]
    assert empty == ["EMPTY/SUB"]
    files, _ = vux_tool.tree_files(str(tmp_path), "\\VUX9K\\NEW\\")
    assert list(files)[0] == "VUX9K/NEW/B.TXT"


def test_tree_files_refuses_names_that_are_not_8_3(tmp_path):
    write_tree(tmp_path, {"OK.TXT": b"", "MANIFEST.json": b"{}", "LONGDIRNAME/A.TXT": b"", ".hidden": b""})
    (tmp_path / "Empty Dir").mkdir()
    with pytest.raises(SystemExit) as e:
        vux_tool.tree_files(str(tmp_path))
    msg = str(e.value)
    assert "nothing was written" in msg
    assert "MANIFEST.json" in msg and "LONGDIRNAME/A.TXT" in msg and ".hidden" in msg and "OK.TXT" not in msg
    assert "Empty Dir" in msg, "an empty directory is made too: its name is checked first"
    # Linux's tree takes any name
    files, _ = vux_tool.tree_files(str(tmp_path), short_names=False)
    assert "MANIFEST.json" in files


class ReplyPort:
    """A port whose second stage answers every command line with reply."""

    def __init__(self, reply):
        self.reply, self.out = reply, b""

    def write(self, data):
        self.out += f"{data.decode().rstrip(chr(13))}\n{self.reply}{S2_PROMPT.decode()}".encode()

    def flush(self):
        pass

    def read(self, n):
        data, self.out = self.out[:n], self.out[n:]
        return data


def test_a_second_stage_without_crc_is_asked_once(capsys):
    card_ = vux_tool.S2Card(ReplyPort("[ERR] unknown command (help lists them)\n"))
    assert card_.crc("A.TXT", 1) is None and card_.crc("B.TXT", 1) is None
    assert capsys.readouterr().out.count("has no crc") == 1


# ----- on the emulator's second stage --------------------------------------------------


@pytest.fixture
def emu_tool(monkeypatch, capsys):
    """(soc, tool): the second stage at its prompt from a card, and vux_tool's command line on it."""
    soc = start(card({S2: stage2(), "VUX9K/OLD.TXT": b"kept\n"}))
    monkeypatch.setattr(vux_tool, "time", EmuClock(soc))
    got, out = vux_tool.read_until(EmuSerial(soc, timeout=0.05), (S2_PROMPT.decode(),), 10.0)
    assert got, out
    monkeypatch.setattr(vux_tool, "open_port", lambda *a, **kw: EmuSerial(soc, timeout=0.05))

    def tool(*argv) -> str:
        capsys.readouterr()
        monkeypatch.setattr(sys, "argv", ["vux_tool.py", "--port", "socket://emulator", *argv])
        vux_tool.main()
        return capsys.readouterr().out

    return soc, tool


def test_put_tree_on_the_second_stage(emu_tool, tmp_path):
    soc, tool = emu_tool
    files = {"LINUX/IMAGE": bytes((i * 37) & 0xFF for i in range(1300)), "LINUX/PYLIB.VER": b"0123456789abcdef\n"}
    files["LINUX/BIN/HELLO"] = b"#!/bin/sh\necho hello\n"
    write_tree(tmp_path, files)
    out = tool("put-tree", str(tmp_path), "VUX9K")
    assert "[PUT] VUX9K/LINUX/IMAGE: OK 1300 bytes" in out, out
    assert out.count("[PUT] VUX9K/") == 3 and "[TREE] 3 put" in out, out
    ser = EmuSerial(soc, timeout=0.05)
    for rel, data in files.items():
        got = vux_tool.s2_cmd(ser, f"crc VUX9K/{rel}")
        assert got == f"[CRC] {binascii.crc32(data) & 0xFFFFFFFF:08X} {len(data)}\n", (rel, got)
    # Again: nothing sent
    out = tool("put-tree", str(tmp_path), "VUX9K")
    assert "[PUT]" not in out and out.count("[SAME]") == 3 and "[TREE] 0 put (0 bytes), 3 the same" in out, out
    # The version of the same size but other digits is sent, the rest not
    (tmp_path / "LINUX" / "PYLIB.VER").write_bytes(b"fedcba9876543210\n")
    out = tool("put-tree", str(tmp_path), "VUX9K")
    assert "[TREE] 1 put (17 bytes), 2 the same" in out, out
    assert vux_tool.s2_cmd(ser, "cat VUX9K/LINUX/PYLIB.VER") == "fedcba9876543210\n"
    out = tool("put-tree", "--force", str(tmp_path), "VUX9K")
    assert "[TREE] 3 put" in out, out
    # A file only on the card stays
    assert vux_tool.s2_cmd(ser, "cat VUX9K/OLD.TXT") == "kept\n"


def test_put_tree_leaves_the_second_stage_to_install(emu_tool, tmp_path):
    soc, tool = emu_tool
    write_tree(
        tmp_path,
        {"VUX9K/STAGE2.BIN": b"not a second stage", "VUX9K/APPS/A.BIN": b"a", "VUX9K/APPS/EMPTY.TXT": b""}
        | {"VUX9K/ONLYE/E.TXT": b""},
    )
    out = tool("put-tree", str(tmp_path))
    assert "[SKIP] VUX9K/STAGE2.BIN: install-stage2" in out and "[TREE] 1 put" in out, out
    # The second stage's put refuses a length of 0 (fw_common's upload_v2_vectors/empty.txt):
    # an empty file is left out, not the tree stopped half put (seen on the board)
    assert "[SKIP] VUX9K/APPS/EMPTY.TXT: empty" in out, out
    # A directory of only empty files is still made
    assert vux_tool.s2_cmd(EmuSerial(soc, timeout=0.05), "ls VUX9K/ONLYE") == "", "made, and empty"
    assert vux_tool.s2_cmd(EmuSerial(soc, timeout=0.05), "cat VUX9K/APPS/A.BIN") == "a\n"
    assert vux_tool.s2_cmd(EmuSerial(soc, timeout=0.05), "ls VUX9K/STAGE2.BIN").split()[1] == str(len(stage2()))


def test_put_tree_writes_nothing_for_a_name_that_is_not_8_3(emu_tool, tmp_path):
    soc, tool = emu_tool
    write_tree(tmp_path, {"A.TXT": b"a", "MANIFEST.json": b"{}"})
    before = bytes(soc.sd_image())
    with pytest.raises(SystemExit):
        tool("put-tree", str(tmp_path))
    assert bytes(soc.sd_image()) == before


# ----- linux-put-tree's side: vuxlink list and sum, a model of the shell ---------------


class ModelShell:
    """linux_run's answers for LinuxCard: vuxlink list/sum and mkdir -p over files
    ({path: data}, the shell's directory "")."""

    def __init__(self, files):
        self.files = dict(files)
        self.dirs = {d for p in files for d in self.parents(p)}
        self.lines = []

    @staticmethod
    def parents(path):
        parts = path.split("/")[:-1]
        return ["/".join(parts[: i + 1]) for i in range(len(parts))]

    def __call__(self, ser, line, timeout, what):
        self.lines.append(line)
        cmd, *args = line.split()
        if cmd == "mkdir":
            path = args[-1]
            self.dirs |= set(self.parents(path + "/x"))
            return ""
        sub, path = args
        if sub == "sum":
            if path not in self.files:
                return "[NONE]"
            data = self.files[path]
            return f"[SUM] {binascii.crc32(data) & 0xFFFFFFFF:08X} {len(data)}"
        assert sub == "list"
        root = "" if path == "." else path
        if root and root not in self.dirs:
            return "[NONE]"
        pre = root + "/" if root else ""
        out = [f"[D] {d[len(pre) :]}" for d in sorted(self.dirs) if d.startswith(pre)]
        out += [f"[F] {len(v)} {p[len(pre) :]}" for p, v in self.files.items() if p.startswith(pre)]
        return "\r\n".join(out + [f"[OK] {len(out)}"])


def test_linux_card_lists_once_and_sums_what_has_the_same_size(monkeypatch):
    shell = ModelShell({"proj/a.txt": b"aaa", "proj/sub/b.py": b"print(1)\n", "other.txt": b"x"})
    monkeypatch.setattr(vux_tool, "linux_run", shell)
    put = []

    def linux_put(ser, data, path, **kw):
        put.append(path)
        return "[OK]"

    monkeypatch.setattr(vux_tool, "linux_put", linux_put)
    files = {
        "proj/a.txt": b"AAA",
        "proj/sub/b.py": b"print(1)\n",
        "proj/new/c.md": b"# c\n",
        "proj/Long Name.txt": b"z",
    }
    sent, same = vux_tool.put_files(vux_tool.LinuxCard(None, "proj"), files)
    assert same == ["proj/sub/b.py"] and sent == ["proj/a.txt", "proj/new/c.md", "proj/Long Name.txt"] == put
    assert [ln for ln in shell.lines if "list" in ln] == ["vuxlink list proj"], "one list of the tree"
    assert [ln for ln in shell.lines if "sum" in ln] == ["vuxlink sum proj/a.txt", "vuxlink sum proj/sub/b.py"]
    assert "mkdir -p proj/new" in shell.lines


def test_linux_card_into_a_directory_that_isnt_there(monkeypatch):
    shell = ModelShell({})
    monkeypatch.setattr(vux_tool, "linux_run", shell)
    monkeypatch.setattr(vux_tool, "linux_put", lambda ser, data, path, **kw: "[OK]")
    sent, same = vux_tool.put_files(vux_tool.LinuxCard(None, "/mnt/sd/proj/new"), {"/mnt/sd/proj/new/a/b.txt": b"b"})
    assert sent == ["/mnt/sd/proj/new/a/b.txt"] and same == []
    assert "mkdir -p /mnt/sd/proj/new/a" in shell.lines


def test_linux_card_wants_a_directory_below_the_root():
    for dest in ("", "/", "//"):
        with pytest.raises(vux_tool.LinkError, match="below /"):
            vux_tool.LinuxCard(None, dest)
    assert vux_tool.LinuxCard(None, "a//b/").root == vux_tool.tree_dest("a//b/", short_names=False) == "a/b"


def test_linux_card_reports_vuxlink_errors(monkeypatch):
    monkeypatch.setattr(vux_tool, "linux_run", lambda *a: "[ERR] proj: not a directory")
    with pytest.raises(vux_tool.LinkError, match="not a directory"):
        vux_tool.LinuxCard(None, "proj").listdir("proj")
    monkeypatch.setattr(vux_tool, "linux_run", lambda *a: "-sh: vuxlink: not found")
    with pytest.raises(vux_tool.LinkError, match="not found"):
        vux_tool.LinuxCard(None, "x").listdir("x")


def test_tree_files_keeps_linux_paths(tmp_path):
    write_tree(tmp_path, {"Long Name.txt": b"", "a/b.txt": b""})
    files, _ = vux_tool.tree_files(str(tmp_path), "/mnt/sd/proj/x/", short_names=False)
    assert list(files) == ["/mnt/sd/proj/x/Long Name.txt", "/mnt/sd/proj/x/a/b.txt"]
