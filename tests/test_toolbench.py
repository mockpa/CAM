# SPDX-License-Identifier: GPL-3.0-or-later
"""The central tool bench: a bare local git repository stands in for GitHub."""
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


def write_bench(path, inventory):
    (path / "tools.json").write_text(json.dumps(inventory, indent=1))


def example_bench():
    """examples/tools.json (numbers 1..5) plus em10 as T12."""
    inv = json.loads((EX / "tools.json").read_text())
    inv["em10"] = {"number": 12, "diameter": 10.0, "kind": "flat", "flute_length": 30, "gauge_length": 50}
    return inv


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """A working repo with the example tools, pushed to a bare origin that camcore clones
    (to tmp_path/cache) and pushes to. Returns the working repo."""
    work, origin = tmp_path / "work", tmp_path / "origin.git"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "t")
    write_bench(work, example_bench())
    git(work, "add", ".")
    git(work, "commit", "-qm", "tools")
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], check=True)
    git(work, "remote", "add", "origin", str(origin))
    git(work, "fetch", "-q", "origin")
    git(work, "branch", "-q", "-u", "origin/main")
    monkeypatch.setenv("CAMCORE_BENCH_URL", str(origin))
    monkeypatch.setenv("CAMCORE_BENCH_DIR", str(tmp_path / "cache"))
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@example.com")
    for k in ("CAMCORE_BENCH_OFFLINE", "CAMCORE_BENCH_PUSH_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(toolbench, "_current", None)
    return work


def head(work):
    return subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def commit_change(work, inventory, msg="change"):
    """Someone else changes the bench (commit in the working repo, push to origin)."""
    git(work, "pull", "-q")
    write_bench(work, inventory)
    git(work, "commit", "-qam", msg)
    git(work, "push", "-q")
    return head(work)


def origin_tools(work):
    git(work, "pull", "-q")
    return json.loads((work / "tools.json").read_text())


# --- tool numbers ---------------------------------------------------------------------------------

def test_every_tool_has_its_own_number():
    inv = example_bench()
    assert toolbench.library(inv) is inv
    assert toolbench.next_number(inv) == 6
    assert toolbench.next_number({}) == 1


@pytest.mark.parametrize("change, message", [
    (lambda inv: inv["em3"].pop("number"), "needs a \"number\""),
    (lambda inv: inv["em3"].update(number=0), "needs a \"number\""),
    (lambda inv: inv["em3"].update(number="1"), "needs a \"number\""),
    (lambda inv: inv["em10"].update(number=2), "both have number 2"),
])
def test_bad_numbers_are_refused(change, message):
    inv = example_bench()
    change(inv)
    with pytest.raises(ValueError, match=message):
        toolbench.library(inv)


# --- the local clone ------------------------------------------------------------------------------

def test_clone_then_pull(bench):
    first = toolbench.current()
    assert first.warning is None and (first.path / "tools.json").exists()
    inv = example_bench()
    inv["em10"]["number"] = 6
    new = commit_change(bench, inv)
    assert toolbench.current().commit == first.commit          # pulled once per process
    assert toolbench.current(refresh=True).commit == new
    assert toolbench.load(toolbench.current().path)["em10"]["number"] == 6


def test_offline_keeps_the_local_copy_with_a_warning(bench, tmp_path, monkeypatch):
    first = toolbench.current()
    monkeypatch.setenv("CAMCORE_BENCH_URL", str(tmp_path / "gone"))
    shutil.move(tmp_path / "origin.git", tmp_path / "gone_for_now")
    again = toolbench.current(refresh=True)
    assert again.commit == first.commit and "could not update" in again.warning


def test_local_edits_are_flagged(bench):
    b = toolbench.current()
    (b.path / "tools.json").write_text("{}")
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


def test_check_pulls_and_records_the_commit(bench, tmp_path):
    p, _ = bench_sign_job(tmp_path)
    toolbench.current()                                         # an older clone ...
    inv = example_bench()
    inv["em10"]["flute_length"] = 31
    new = commit_change(bench, inv)                            # ... and a newer commit upstream
    out = tmp_path / "out"
    assert check(p, out, sim=False, log=lambda s: None)
    ngc = (out / "sign.ngc").read_text().splitlines()
    assert ngc[:2] == ["%", f"(tool bench {new[:12]})"]
    assert ngc[:1] + ngc[2:] == (EX / "sign.ngc").read_text().splitlines()
    assert f"tools: tool bench {new[:12]}" in (out / "sign_report.txt").read_text()


def test_check_fails_on_a_broken_bench(bench, tmp_path):
    p, _ = bench_sign_job(tmp_path)
    inv = example_bench()
    inv["em10"]["number"] = 1
    commit_change(bench, inv)
    assert not check(p, tmp_path / "out", sim=False, log=lambda s: None)
    report = (tmp_path / "out" / "sign_report.txt").read_text()
    assert "both have number 1" in report and not (tmp_path / "out" / "sign.ngc").exists()


def test_save_as_leaves_the_bench_reference_alone(tmp_path):
    job = {"tool_library": "bench:", "machine": "m.json"}
    moved = rebase(job, tmp_path, tmp_path / "sub")
    assert moved["tool_library"] == "bench:" and moved["machine"] == "../m.json"


# --- LinuxCNC tool.tbl ----------------------------------------------------------------------------

OLD_TBL = """T1 P1 Z41.2370 D3.1750 ;em3
T2 P2 Z52.0010 D6.0000 ;em6
T3 P3 Z38.5000 D3.0000 ;ball3
T7 P7 Z60.0000 D8.0000 ;em8
T99 P99 Z120.5000 D2.0000 ;probe
"""


def test_tbl_keeps_lengths_only_for_the_same_tool():
    inv = example_bench()
    inv["em10"]["number"] = 3                                  # T3 is em10 now
    del inv["ball3"]
    new, msgs = toolbench.merge_tbl(inv, OLD_TBL)
    assert new == ("T1 P1 Z41.2370 D3.1750 ;em3\n"
                   "T2 P2 Z52.0010 D6.0000 ;em6\n"
                   "T3 P3 Z0 D10.0000 ;em10\n"
                   "T4 P4 Z0 D12.7000 ;v60\n"
                   "T5 P5 Z0 D12.7000 ;v90\n"
                   "T7 P7 Z60.0000 D8.0000 ;em8\n"             # not the bench's: kept
                   "T99 P99 Z120.5000 D2.0000 ;probe\n")
    assert msgs == ["T3: ball3 -> em10, Z reset to 0", "T4: v60 added", "T5: v90 added"]


def test_tbl_parses_what_it_writes():
    inv = example_bench()
    new, _ = toolbench.merge_tbl(inv, OLD_TBL)
    again, msgs = toolbench.merge_tbl(inv, new)
    assert again == new and msgs == []


def test_tbl_reads_the_machines_own_table():
    """The PrintNC's tool.tbl as LinuxCNC wrote it: spaces before the comment, umlauts."""
    old = "T1 P1 Z0.000 D6.000 ; 6-mm-Schaftfräser\nT2 P2 Z0.000 D1.000 ; 1-mm-Kugelfräser\n"
    inv = {"6-mm-Schaftfräser": {"number": 1, "diameter": 6.0, "kind": "flat"}}
    new, msgs = toolbench.merge_tbl(inv, old)
    assert new == "T1 P1 Z0.000 D6.0000 ;6-mm-Schaftfräser\nT2 P2 Z0.000 D1.000 ;1-mm-Kugelfräser\n"
    assert msgs == []


def test_sync_tbl_writes_a_backup_and_refuses_while_linuxcnc_runs(bench, tmp_path, monkeypatch):
    tbl = tmp_path / "tool.tbl"
    tbl.write_text(OLD_TBL)
    log = []
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: True)
    assert toolbench.sync_tbl(tbl, log=log.append) == 1 and tbl.read_text() == OLD_TBL
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: False)
    assert toolbench.sync_tbl(tbl, log=log.append) == 0
    assert (tmp_path / "tool.tbl.bak").read_text() == OLD_TBL
    text = tbl.read_text()
    assert text.startswith("T1 P1 Z41.2370 D3.1750 ;em3\n") and "T12 P12 Z0 D10.0000 ;em10" in text
    assert "T99 P99 Z120.5000 D2.0000 ;probe" in text


def test_sync_tbl_leaves_the_table_on_a_broken_bench(bench, tmp_path, monkeypatch):
    monkeypatch.setattr(toolbench, "linuxcnc_running", lambda: False)
    inv = example_bench()
    inv["em10"]["number"] = 1
    commit_change(bench, inv)
    tbl = tmp_path / "tool.tbl"
    tbl.write_text(OLD_TBL)
    log = []
    assert toolbench.sync_tbl(tbl, log=log.append) == 1
    assert tbl.read_text() == OLD_TBL and "left unchanged" in log[-1]


# --- changing the bench ---------------------------------------------------------------------------

def test_edit_commits_and_pushes(bench):
    b = toolbench.edit(lambda inv: inv["em10"].update(flute_length=33), "em10 flutes")
    inv = origin_tools(bench)
    assert inv["em10"]["flute_length"] == 33
    assert b.warning is None and b.commit == head(bench)
    assert (bench / "tools.json").read_text().count("\n") == len(inv) + 2      # one tool per line


def test_edit_removes_the_old_rack_file(bench):
    git(bench, "pull", "-q")
    (bench / "rack.json").write_text('{"pockets": 6, "rack": {}}')
    git(bench, "add", "rack.json")
    git(bench, "commit", "-qm", "old layout")
    git(bench, "push", "-q")
    toolbench.edit(lambda inv: None, "drop rack.json")
    git(bench, "pull", "-q")
    assert not (bench / "rack.json").exists()


def test_an_invalid_edit_changes_nothing(bench):
    before = origin_tools(bench)
    with pytest.raises(ValueError, match="both have number 1"):
        toolbench.edit(lambda inv: inv["em10"].update(number=1), "bad")
    assert origin_tools(bench) == before
    assert not toolbench.current().commit.endswith("+")


def test_an_edit_against_an_old_view_is_refused(bench):
    seen = toolbench.current().commit
    inv = example_bench()
    inv["em10"]["flute_length"] = 31
    commit_change(bench, inv)                                  # someone else pushed meanwhile
    with pytest.raises(RuntimeError, match="changed since it was loaded"):
        toolbench.edit(lambda inv: inv.pop("em10"), "remove em10", base=seen)
    assert "em10" in origin_tools(bench)


def test_a_failed_push_is_rolled_back(bench, monkeypatch, tmp_path):
    first = toolbench.current().commit
    monkeypatch.setenv("CAMCORE_BENCH_PUSH_URL", str(tmp_path / "nowhere"))
    with pytest.raises(RuntimeError, match="cannot push"):
        toolbench.edit(lambda inv: inv.pop("em10"), "remove em10")
    again = toolbench.sync(pull=False)
    assert again.commit == first and again.warning is None


def test_github_edits_are_pushed_over_ssh(monkeypatch):
    monkeypatch.delenv("CAMCORE_BENCH_PUSH_URL", raising=False)
    assert toolbench.push_url(toolbench.BENCH_URL) == "git@github.com:mockpa/cnc_tool_bench.git"
