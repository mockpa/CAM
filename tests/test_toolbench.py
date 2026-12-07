# SPDX-License-Identifier: GPL-3.0-or-later
"""The central tool bench: a local git repository stands in for GitHub."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from camcore import toolbench
from camcore.check import check
from camcore.job import run_job
from camcore.post import job_post
from camcore.project import rebase

ROOT = Path(__file__).parent.parent
EX = ROOT / "examples"


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


def write_bench(path, inventory, rack):
    (path / "tools.json").write_text(json.dumps(inventory, indent=1))
    (path / "rack.json").write_text(json.dumps(rack, indent=1))


def example_bench():
    """examples/tools.json split into inventory + rack, plus a tool that is not loaded."""
    lib = json.loads((EX / "tools.json").read_text())
    inventory = {k: {kk: vv for kk, vv in v.items() if kk != "number"} for k, v in lib.items()}
    inventory["em10"] = {"diameter": 10.0, "kind": "flat", "flute_length": 30, "gauge_length": 50}
    rack = {"pockets": 6, "rack": {str(v["number"]): k for k, v in lib.items()}}
    return inventory, rack


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """(origin repo, commit) with the example tools; camcore's clone goes to tmp_path/cache."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.email", "t@example.com")
    git(origin, "config", "user.name", "t")
    write_bench(origin, *example_bench())
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "tools")
    monkeypatch.setenv("CAMCORE_BENCH_URL", str(origin))
    monkeypatch.setenv("CAMCORE_BENCH_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CAMCORE_BENCH_OFFLINE", raising=False)
    monkeypatch.setattr(toolbench, "_current", None)
    return origin


def commit_change(origin, inventory, rack, msg="change"):
    write_bench(origin, inventory, rack)
    git(origin, "commit", "-qam", msg)
    return subprocess.run(["git", "-C", str(origin), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


# --- inventory and rack ---------------------------------------------------------------------------

def test_numbers_come_from_the_rack_only():
    inv, rack = example_bench()
    lib, unracked = toolbench.library(inv, rack)
    assert {k: v["number"] for k, v in lib.items()} == {"em3": 1, "em6": 2, "ball3": 3, "v60": 4, "v90": 5}
    assert unracked == ["em10"]
    assert lib["em6"]["cutting"] == inv["em6"]["cutting"]


@pytest.mark.parametrize("change, message", [
    (lambda inv, rack: inv["em3"].update(number=1), "pockets are set in rack.json only"),
    (lambda inv, rack: rack["rack"].update({"6": "nope"}), "not in tools.json"),
    (lambda inv, rack: rack["rack"].update({"6": "em3"}), "more than one pocket"),
    (lambda inv, rack: rack["rack"].update({"7": "em10"}), "outside 1..6"),
    (lambda inv, rack: rack.pop("pockets"), "\"pockets\""),
])
def test_bad_bench_files_are_refused(change, message):
    inv, rack = example_bench()
    change(inv, rack)
    with pytest.raises(ValueError, match=message):
        toolbench.library(inv, rack)


# --- the local clone ------------------------------------------------------------------------------

def test_clone_then_pull(bench, tmp_path):
    first = toolbench.current()
    assert first.warning is None and (first.path / "rack.json").exists()
    inv, rack = example_bench()
    rack["rack"]["6"] = "em10"
    head = commit_change(bench, inv, rack)
    assert toolbench.current().commit == first.commit          # pulled once per process
    assert toolbench.current(refresh=True).commit == head
    assert toolbench.load(toolbench.current().path)[0]["em10"]["number"] == 6


def test_offline_keeps_the_local_copy_with_a_warning(bench, tmp_path, monkeypatch):
    first = toolbench.current()
    monkeypatch.setenv("CAMCORE_BENCH_URL", str(tmp_path / "gone"))
    shutil.move(bench, tmp_path / "gone_for_now")
    again = toolbench.current(refresh=True)
    assert again.commit == first.commit and "could not update" in again.warning


def test_local_edits_are_flagged(bench):
    b = toolbench.current()
    (b.path / "rack.json").write_text('{"pockets": 6, "rack": {}}')
    again = toolbench.current(refresh=True)
    assert again.commit.endswith("+") and "uncommitted" in again.warning


def test_no_local_copy_while_offline_is_an_error(bench, monkeypatch):
    monkeypatch.setenv("CAMCORE_BENCH_OFFLINE", "1")
    with pytest.raises(FileNotFoundError, match="camcore tools pull"):
        toolbench.current()


# --- jobs -----------------------------------------------------------------------------------------

def bench_sign_job(tmp_path, **changes):
    shutil.copy(EX / "sign.svg", tmp_path / "sign.svg")
    job = json.loads((EX / "sign_job.json").read_text())
    job.update(tool_library="bench:", **changes)
    p = tmp_path / "sign_job.json"
    p.write_text(json.dumps(job))
    return p, job


def test_a_bench_job_makes_the_same_program_as_the_library_file(bench, tmp_path):
    _, job = bench_sign_job(tmp_path)
    assert job_post(job).emit(run_job(job, tmp_path)) == (EX / "sign.ngc").read_text()


def test_a_tool_that_is_not_in_the_rack_is_refused(bench, tmp_path):
    _, job = bench_sign_job(tmp_path)
    job["operations"][0]["tool"] = "em10"
    with pytest.raises(ValueError, match="not loaded in the changer"):
        run_job(job, tmp_path)


def test_check_pulls_and_records_the_commit(bench, tmp_path):
    p, _ = bench_sign_job(tmp_path)
    toolbench.current()                                         # an older clone ...
    inv, rack = example_bench()
    inv["em10"]["flute_length"] = 31
    head = commit_change(bench, inv, rack)                     # ... and a newer commit upstream
    out = tmp_path / "out"
    assert check(p, out, sim=False, log=lambda s: None)
    ngc = (out / "sign.ngc").read_text().splitlines()
    assert ngc[:2] == ["%", f"(tool bench {head[:12]})"]
    assert ngc[:1] + ngc[2:] == (EX / "sign.ngc").read_text().splitlines()
    assert f"tools: tool bench {head[:12]}" in (out / "sign_report.txt").read_text()


def test_check_fails_on_a_broken_bench(bench, tmp_path):
    p, _ = bench_sign_job(tmp_path)
    inv, rack = example_bench()
    rack["rack"]["6"] = "em3"
    commit_change(bench, inv, rack)
    assert not check(p, tmp_path / "out", sim=False, log=lambda s: None)
    report = (tmp_path / "out" / "sign_report.txt").read_text()
    assert "more than one pocket" in report and not (tmp_path / "out" / "sign.ngc").exists()


def test_save_as_leaves_the_bench_reference_alone(tmp_path):
    job = {"tool_library": "bench:", "machine": "m.json"}
    moved = rebase(job, tmp_path, tmp_path / "sub")
    assert moved["tool_library"] == "bench:" and moved["machine"] == "../m.json"


# --- LinuxCNC tool.tbl ----------------------------------------------------------------------------

OLD_TBL = """T1 P1 Z41.2370 D3.1750 ;em3
T2 P2 Z52.0010 D6.0000 ;em6
T3 P3 Z38.5000 D3.0000 ;ball3
T6 P6 Z60.0000 D8.0000 ;em8
T99 P99 Z120.5000 D2.0000 ;probe
"""


def test_tbl_keeps_measured_lengths_only_for_the_same_tool():
    inv, rack = example_bench()
    rack["rack"]["3"] = "em10"                                 # ball3 swapped for em10
    del rack["rack"]["4"]
    new, msgs = toolbench.merge_tbl(inv, rack, OLD_TBL)
    assert new == ("T1 P1 Z41.2370 D3.1750 ;em3\n"
                   "T2 P2 Z52.0010 D6.0000 ;em6\n"
                   "T3 P3 Z0 D10.0000 ;em10\n"
                   "T5 P5 Z0 D12.7000 ;v90\n"
                   "T99 P99 Z120.5000 D2.0000 ;probe\n")
    assert msgs == ["T3: ball3 -> em10, length reset to 0 (measured on the next M6)",
                    "T5: v90 loaded, length 0 until the next M6 measures it",
                    "T6: em8 removed (pocket 6 is empty in rack.json)"]


def test_tbl_parses_what_it_writes():
    inv, rack = example_bench()
    new, _ = toolbench.merge_tbl(inv, rack, OLD_TBL)
    again, msgs = toolbench.merge_tbl(inv, rack, new)
    assert again == new and msgs == []


def test_sync_tbl_writes_a_backup_and_refuses_while_linuxcnc_runs(bench, tmp_path, monkeypatch):
    tbl = tmp_path / "tool.tbl"
    tbl.write_text(OLD_TBL)
    log = []
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: True)
    assert toolbench.sync_tbl(tbl, log=log.append) == 1 and tbl.read_text() == OLD_TBL
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: False)
    assert toolbench.sync_tbl(tbl, log=log.append) == 0
    assert (tmp_path / "tool.tbl.bak").read_text() == OLD_TBL
    assert tbl.read_text().startswith("T1 P1 Z41.2370 D3.1750 ;em3\n")
    assert "T99 P99 Z120.5000 D2.0000 ;probe" in tbl.read_text()


def test_sync_tbl_leaves_the_table_on_a_bad_rack(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: False)
    inv, rack = example_bench()
    rack["rack"]["6"] = "missing"
    commit_change(bench, inv, rack)
    tbl = tmp_path / "tool.tbl"
    tbl.write_text(OLD_TBL)
    log = []
    assert toolbench.sync_tbl(tbl, log=log.append) == 1
    assert tbl.read_text() == OLD_TBL and "left unchanged" in log[-1]
