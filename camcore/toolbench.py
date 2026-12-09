# SPDX-License-Identifier: GPL-3.0-or-later
"""The central tool bench: one git repository with every tool, shared by camcore and the machine.

The bench repository (default https://github.com/mockpa/cnc_tool_bench.git) holds ``tools.json``:
every tool by name, in the library format of ``examples/tools.json`` (geometry, ``gauge_length``,
``cutting`` data per material) with a permanent ``"number"``: its LinuxCNC tool number. There is
no automatic tool changer yet: M6 asks for the tool by number and any tool can be used.

camcore side: a job with ``"tool_library": "bench:"`` reads a local clone (``CAMCORE_BENCH_DIR``,
default ``~/.cache/camcore/tool_bench``) that is pulled once per process, and again at the start
of every ``camcore check`` (offline: the clone as it is, with a warning). Changes go through
``edit`` (checked, committed and pushed); ``camcore tools`` (tool_wizard.py) and the desktop app use it.

Machine side (``python3 toolbench.py sync-tbl``): rebuilds LinuxCNC's ``tool.tbl`` before LinuxCNC
starts: one row per bench tool (T = P = number). The machine owns the tool lengths: a row that
still holds the same tool (by name, in the row's comment) keeps its Z; a number that now names
another tool gets Z0. Rows for numbers the bench does not use are kept as they are. It refuses to
touch the table while LinuxCNC runs (LinuxCNC keeps the table in memory and writes it back).

This file uses only the standard library so it can be copied to the LinuxCNC PC alone.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

BENCH_URL = "https://github.com/mockpa/cnc_tool_bench.git"
PREFIX = "bench:"
TOOLS_FILE = "tools.json"
OLD_FILES = ("rack.json",)            # from before fixed numbers; edit() deletes them
GIT_TIMEOUT = 60                 # s, per git command
LINUXCNC_PROCESSES = ("linuxcncsvr", "milltask")


def is_bench(ref) -> bool:
    """Whether a job's "tool_library" value names the tool bench."""
    return isinstance(ref, str) and ref.strip() == PREFIX


def bench_url() -> str:
    return os.environ.get("CAMCORE_BENCH_URL") or BENCH_URL


def bench_dir() -> Path:
    if os.environ.get("CAMCORE_BENCH_DIR"):
        return Path(os.environ["CAMCORE_BENCH_DIR"]).expanduser()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "camcore" / "tool_bench"


@dataclass
class Bench:
    path: Path
    commit: str
    warning: str | None = None

    def describe(self) -> str:
        return f"tool bench {self.commit[:12]}" + (" (local changes)" if self.commit.endswith("+") else "")


def _git(path: Path | None, *args) -> subprocess.CompletedProcess:
    cmd = ["git"] + (["-C", str(path)] if path else []) + list(args)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env)


def sync(url: str | None = None, path: Path | None = None, pull: bool = True) -> Bench:
    """Clone the bench if there is no local copy, else (if `pull`) fast-forward it.
    A failed update keeps the local copy and says so in `warning`; a missing one raises."""
    url, path = url or bench_url(), Path(path or bench_dir())
    if os.environ.get("CAMCORE_BENCH_OFFLINE") == "1":
        pull = False
    warning = None
    if not (path / ".git").exists():
        if not pull:
            raise FileNotFoundError(f"no local copy of the tool bench at {path} (connect and run "
                                    f"`camcore tools pull`, or unset CAMCORE_BENCH_OFFLINE)")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            r = _git(None, "clone", "--quiet", url, str(path))
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"cloning the tool bench {url} timed out") from None
        if r.returncode:
            raise RuntimeError(f"cannot clone the tool bench {url}: {r.stderr.strip()}")
    elif pull:
        try:
            r = _git(path, "pull", "--ff-only", "--quiet")
            if r.returncode:
                warning = f"could not update the tool bench ({r.stderr.strip() or 'git pull failed'})"
        except subprocess.TimeoutExpired:
            warning = "could not update the tool bench (git pull timed out)"
    r = _git(path, "rev-parse", "HEAD")
    if r.returncode:
        raise RuntimeError(f"the tool bench at {path} has no commit yet ({r.stderr.strip()})")
    commit = r.stdout.strip()
    if _git(path, "status", "--porcelain").stdout.strip():
        commit += "+"
        local = f"the local tool bench {path} has uncommitted changes"
        warning = f"{warning}; {local}" if warning else local
    if warning:
        warning += f": using commit {commit[:12]}"
    return Bench(path, commit, warning)


_current: Bench | None = None


def current(refresh: bool = False) -> Bench:
    """The bench this process uses: synced on first use, and again with refresh=True
    (camcore check, so every check starts from the repository's latest state)."""
    global _current
    if _current is None or refresh or _current.path != bench_dir():
        _current = sync()
    return _current


def _read(path: Path, name: str) -> dict:
    f = path / name
    try:
        return json.loads(f.read_text())
    except FileNotFoundError:
        raise ValueError(f"the tool bench has no {name} ({f})") from None
    except json.JSONDecodeError as e:
        raise ValueError(f"tool bench {name}: {e}") from None


def library(inventory: dict) -> dict:
    """The bench's tools as a camcore library, after checking every tool has its own number."""
    seen = {}
    for name, t in inventory.items():
        n = t.get("number")
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise ValueError(f"tools.json: {name!r} needs a \"number\" (its LinuxCNC tool number, 1 or more)")
        if n in seen:
            raise ValueError(f"tools.json: {name!r} and {seen[n]!r} both have number {n}")
        seen[n] = name
    return inventory


def load(path: Path) -> dict:
    return library(_read(path, TOOLS_FILE))


def next_number(inventory: dict) -> int:
    """The lowest tool number no bench tool uses."""
    used = {t.get("number") for t in inventory.values()}
    return next(n for n in range(1, len(used) + 2) if n not in used)


# --- changing the bench --------------------------------------------------------------------------

def push_url(url: str) -> str:
    """Where edits are pushed: $CAMCORE_BENCH_PUSH_URL, else GitHub over ssh (reading needs no
    login, writing does), else the fetch URL."""
    if os.environ.get("CAMCORE_BENCH_PUSH_URL"):
        return os.environ["CAMCORE_BENCH_PUSH_URL"]
    if url.startswith("https://github.com/"):
        return "git@github.com:" + url.removeprefix("https://github.com/")
    return url


def dump_tools(inventory: dict) -> str:
    """tools.json with one tool per line (readable diffs: one changed tool, one changed line)."""
    rows = [f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in inventory.items()]
    return "{\n" + ",\n".join(rows) + ("\n" if rows else "") + "}\n"


def edit(change, message: str, base: str | None = None, url: str | None = None,
         path: Path | None = None) -> Bench:
    """Change the bench and publish it: pull, `change(inventory)` (mutates it), check the
    result like load(), commit, push. `base`: the commit the change was made against (the
    desktop app's view); if the bench has moved on since, nothing is changed. Any failure
    leaves the local copy at the published state and raises."""
    url, path = url or bench_url(), Path(path or bench_dir())
    bench = sync(url, path)
    if bench.warning:
        raise RuntimeError(f"not changing the tool bench: {bench.warning}")
    if base is not None and base != bench.commit:
        raise RuntimeError(f"the tool bench changed since it was loaded ({base[:12]} -> {bench.commit[:12]}): "
                           f"reload it and make the change again")
    inventory = _read(path, TOOLS_FILE)
    change(inventory)
    library(inventory)                            # raises before anything is written
    text = dump_tools(inventory)
    old_files = [f for f in OLD_FILES if (path / f).exists()]
    if text == (path / TOOLS_FILE).read_text() and not old_files:
        return bench
    (path / TOOLS_FILE).write_text(text)
    for f in old_files:
        _git(path, "rm", "-q", f)

    def undo(why):
        _git(path, "reset", "--hard", bench.commit)
        raise RuntimeError(why)
    r = _git(path, "commit", "-q", "-m", message, "--", TOOLS_FILE, *old_files)
    if r.returncode:
        undo(f"cannot commit to the tool bench: {(r.stderr or r.stdout).strip()}")
    try:
        r = _git(path, "push", "-q", push_url(url), "HEAD")
    except subprocess.TimeoutExpired:
        undo("pushing the tool bench timed out; nothing was changed")
    if r.returncode:
        undo(f"cannot push the tool bench ({r.stderr.strip()}); nothing was changed")
    _git(path, "fetch", "-q", "origin")           # so origin/... knows the pushed commit
    global _current
    _current = sync(url, path, pull=False)
    return _current


# --- LinuxCNC tool.tbl ----------------------------------------------------------------------------

def parse_tbl(text: str) -> dict[int, tuple[dict, str]]:
    """{tool number: ({word letter: value text}, comment)} of a LinuxCNC tool table."""
    rows = {}
    for line in text.splitlines():
        body, _, comment = line.partition(";")
        words = {}
        for w in body.split():
            words[w[0].upper()] = w[1:]
        if "T" in words:
            rows[int(float(words["T"]))] = (words, comment.strip())
    return rows


def _row(words: dict, comment: str) -> str:
    order = "TPXYZABCUVWDIJQ"
    text = " ".join(f"{k}{words[k]}" for k in order if k in words)
    return f"{text} ;{comment}" if comment else text


def merge_tbl(inventory: dict, old_text: str) -> tuple[str, list[str]]:
    """(new tool.tbl, messages): a row per bench tool, T = P = its number. Z (and the X..W
    offsets) stay from the old row only if it names the same tool; rows for numbers the
    bench does not use are kept unchanged."""
    library(inventory)
    by_number = {t["number"]: name for name, t in inventory.items()}
    old = parse_tbl(old_text)
    rows, msgs = [], []
    for n in sorted(set(old) | set(by_number)):
        if n not in by_number:
            rows.append(_row(*old[n]))
            continue
        name = by_number[n]
        words = {"T": str(n), "P": str(n), "Z": "0", "D": f"{float(inventory[name]['diameter']):.4f}"}
        prev = old.get(n)
        if prev and prev[1] == name:
            words.update({k: v for k, v in prev[0].items() if k in "XYZABCUVW"})
        elif prev:
            msgs.append(f"T{n}: {prev[1] or 'unnamed tool'} -> {name}, Z reset to 0")
        else:
            msgs.append(f"T{n}: {name} added")
        rows.append(_row(words, name))
    return "\n".join(rows) + "\n", msgs


def linuxcnc_running() -> bool:
    for proc in Path("/proc").glob("[0-9]*/comm"):
        try:
            if proc.read_text().strip() in LINUXCNC_PROCESSES:
                return True
        except OSError:
            continue
    return False


def sync_tbl(tbl: Path, url: str | None = None, path: Path | None = None, log=print) -> int:
    """Pull the bench and rewrite `tbl` (machine side). Returns a process exit code;
    anything short of a valid new table leaves the old one untouched."""
    if linuxcnc_running():
        log("toolbench: LinuxCNC is running; tool.tbl left alone (sync before starting LinuxCNC)")
        return 1
    try:
        bench = sync(url, path)
        inventory = _read(bench.path, TOOLS_FILE)
        old = tbl.read_text() if tbl.exists() else ""
        new, msgs = merge_tbl(inventory, old)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
        log(f"toolbench: {e}; tool.tbl left unchanged")
        return 1
    if bench.warning:
        log(f"toolbench: WARNING {bench.warning}")
    for m in msgs:
        log(f"toolbench: {m}")
    if new != old:
        if tbl.exists():
            tbl.with_name(tbl.name + ".bak").write_text(old)
        tmp = tbl.with_name(tbl.name + ".tmp")
        tmp.write_text(new)
        tmp.replace(tbl)
        log(f"toolbench: wrote {tbl} from {bench.describe()}")
    else:
        log(f"toolbench: {tbl} is up to date with {bench.describe()}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="camcore tools", description="The central tool bench (git repository)",
                                 epilog="camcore also has: add, number NAME N, remove NAME (camcore/tool_wizard.py)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull", help="clone or update the local copy camcore uses")
    sub.add_parser("show", help="list the tools")
    s = sub.add_parser("sync-tbl", help="machine side: rebuild LinuxCNC's tool.tbl from the bench, "
                                        "keeping measured lengths (run before LinuxCNC starts)")
    s.add_argument("tbl", type=Path, help="the tool.tbl named in the machine INI")
    for p in sub.choices.values():
        p.add_argument("--url", help=f"bench repository (default: $CAMCORE_BENCH_URL or {BENCH_URL})")
        p.add_argument("--dir", type=Path, help="local copy (default: $CAMCORE_BENCH_DIR or ~/.cache/camcore/tool_bench)")
    args = ap.parse_args(argv)
    if args.cmd == "sync-tbl":
        return sync_tbl(args.tbl, args.url, args.dir)
    try:
        bench = sync(args.url, args.dir)
        lib = load(bench.path)
    except (OSError, RuntimeError, ValueError) as e:
        print(f"toolbench: {e}", file=sys.stderr)
        return 1
    if bench.warning:
        print(f"WARNING: {bench.warning}", file=sys.stderr)
    print(f"{bench.describe()} at {bench.path}: {len(lib)} tools")
    if args.cmd == "show":
        for name, t in sorted(lib.items(), key=lambda kv: kv[1]["number"]):
            print(f"  T{t['number']:<4} {name:<14} {t.get('kind', 'flat'):<5} D{t['diameter']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
