# SPDX-License-Identifier: GPL-3.0-or-later
"""The central tool bench: one git repository with every tool, shared by camcore and the machine.

The bench repository (default https://github.com/mockpa/cnc_tool_bench.git) holds:

- ``tools.json``: every tool you own, in the library format of ``examples/tools.json``
  but without ``"number"`` (geometry, ``gauge_length``, ``cutting`` data per material);
- ``rack.json``: what is loaded in the changer, ``{"pockets": 6, "rack": {"1": "em3", ...}}``.
  A tool's number (ATC pocket = LinuxCNC tool number) comes only from here.

camcore side: a job with ``"tool_library": "bench:"`` reads a local clone (``CAMCORE_BENCH_DIR``,
default ``~/.cache/camcore/tool_bench``) that is pulled once per process, and again at the start
of every ``camcore check`` (offline: the clone as it is, with a warning). Tools not in the rack
have no number, and a job that uses one is refused: the post would otherwise number it itself,
on a pocket that holds another tool.

Machine side (``python3 toolbench.py sync-tbl``): rebuilds LinuxCNC's ``tool.tbl`` from the
rack before LinuxCNC starts. The machine owns the tool lengths: a row whose pocket still holds
the same tool (by name, in the row's comment) keeps its measured Z; a pocket whose tool changed
gets Z0 until the M6 remap measures it. Rows for numbers outside 1..pockets (the probe, T99)
are kept as they are. It refuses to touch the table while LinuxCNC runs (LinuxCNC keeps the
table in memory and writes it back).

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
TOOLS_FILE, RACK_FILE = "tools.json", "rack.json"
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


def rack_of(rack: dict, inventory: dict) -> tuple[int, dict[int, str]]:
    """(pockets, {pocket: tool name}) after checking rack.json against the inventory."""
    pockets = rack.get("pockets")
    if not isinstance(pockets, int) or pockets < 1:
        raise ValueError("rack.json needs \"pockets\": the number of ATC pockets (e.g. 6)")
    out = {}
    for key, name in rack.get("rack", {}).items():
        try:
            n = int(key)
        except ValueError:
            raise ValueError(f"rack.json: pocket {key!r} is not a number") from None
        if not 1 <= n <= pockets:
            raise ValueError(f"rack.json: pocket {n} is outside 1..{pockets}")
        if name not in inventory:
            raise ValueError(f"rack.json: pocket {n} holds {name!r}, which is not in tools.json")
        if name in out.values():
            raise ValueError(f"rack.json: {name!r} is in more than one pocket")
        out[n] = name
    return pockets, dict(sorted(out.items()))


def library(inventory: dict, rack: dict) -> tuple[dict, list[str]]:
    """(library, unracked names): the racked tools as a camcore library (number = pocket),
    and the names of the inventory's tools that are not loaded."""
    for name, t in inventory.items():
        if "number" in t:
            raise ValueError(f"tools.json: {name!r} has a \"number\"; pockets are set in rack.json only")
    _, pockets = rack_of(rack, inventory)
    lib = {name: {**inventory[name], "number": n} for n, name in pockets.items()}
    return lib, [k for k in inventory if k not in lib]


def load(path: Path) -> tuple[dict, list[str]]:
    return library(_read(path, TOOLS_FILE), _read(path, RACK_FILE))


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


def merge_tbl(lib_inventory: dict, rack: dict, old_text: str) -> tuple[str, list[str]]:
    """(new tool.tbl, messages). Pockets 1..N follow the rack; Z (and X..W offsets) stay
    from the old row only if the pocket still holds the same tool; other rows are kept."""
    pockets, rack_map = rack_of(rack, lib_inventory)
    old = parse_tbl(old_text)
    rows, msgs = [], []
    for n in sorted(set(old) | set(rack_map)):
        if n in rack_map:
            name = rack_map[n]
            words = {"T": str(n), "P": str(n), "Z": "0", "D": f"{float(lib_inventory[name]['diameter']):.4f}"}
            prev = old.get(n)
            if prev and prev[1] == name:
                words.update({k: v for k, v in prev[0].items() if k in "XYZABCUVW"})
            elif prev:
                msgs.append(f"T{n}: {prev[1] or 'unnamed tool'} -> {name}, length reset to 0 (measured on the next M6)")
            else:
                msgs.append(f"T{n}: {name} loaded, length 0 until the next M6 measures it")
            rows.append(_row(words, name))
        elif 1 <= n <= pockets:
            msgs.append(f"T{n}: {old[n][1] or 'unnamed tool'} removed (pocket {n} is empty in rack.json)")
        else:
            rows.append(_row(*old[n]))           # probe, manual tools: not the bench's business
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
        inventory, rack = _read(bench.path, TOOLS_FILE), _read(bench.path, RACK_FILE)
        old = tbl.read_text() if tbl.exists() else ""
        new, msgs = merge_tbl(inventory, rack, old)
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
    ap = argparse.ArgumentParser(prog="camcore tools", description="The central tool bench (git repository)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull", help="clone or update the local copy camcore uses")
    sub.add_parser("show", help="list the rack and the tools not loaded")
    s = sub.add_parser("sync-tbl", help="machine side: rebuild LinuxCNC's tool.tbl from the rack, "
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
        lib, unracked = load(bench.path)
    except (OSError, RuntimeError, ValueError) as e:
        print(f"toolbench: {e}", file=sys.stderr)
        return 1
    if bench.warning:
        print(f"WARNING: {bench.warning}", file=sys.stderr)
    print(f"{bench.describe()} at {bench.path}")
    if args.cmd == "show":
        for name, t in lib.items():
            print(f"  T{t['number']:<3} {name:<12} {t.get('kind', 'flat'):<5} D{t['diameter']}")
        if unracked:
            print("  not loaded: " + ", ".join(unracked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
