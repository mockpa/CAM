# SPDX-License-Identifier: GPL-3.0-or-later
import json
import shutil
from pathlib import Path

import numpy as np

from camcore.check import check, fast_sim_ini, sim_var

ROOT = Path(__file__).parent.parent
EX = ROOT / "examples"
PRINTNC = ROOT / "machine" / "printnc_provisional.json"


def copy_job(tmp_path, name="sign_job.json", **changes):
    for f in ("tools.json", "sign.svg"):
        shutil.copy(EX / f, tmp_path / f)
    job = json.loads((EX / name).read_text())
    job.update(changes)
    p = tmp_path / name
    p.write_text(json.dumps(job))
    return p


def test_passing_job_writes_program_viewer_and_report(tmp_path):
    out = tmp_path / "out"
    assert check(copy_job(tmp_path), out, sim=False, log=lambda s: None)
    assert (out / "sign.ngc").read_text() == (EX / "sign.ngc").read_text()
    assert (out / "sign_view.html").exists()
    assert "PASSED WITHOUT SIM" in (out / "sign_report.txt").read_text()


def test_failing_job_writes_only_a_report_and_removes_the_old_program(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "sign.ngc").write_text("old program")
    (out / "sign_view.html").write_text("old viewer")
    job = json.loads((EX / "sign_job.json").read_text())
    job["shapes"]["recess"]["x"] = 1000                 # pocket runs past X max
    job["stock"]["x"] = [0, 1200]                       # still on the stock: verify's travel check finds it
    assert not check(copy_job(tmp_path, shapes=job["shapes"], stock=job["stock"]), out, sim=False,
                     log=lambda s: None)
    assert sorted(f.name for f in out.iterdir()) == ["sign_report.txt"]
    assert "outside machine travel" in (out / "sign_report.txt").read_text()


def test_job_without_stock_is_refused(tmp_path):
    p = copy_job(tmp_path)
    job = json.loads(p.read_text())
    del job["stock"]
    p.write_text(json.dumps(job))
    assert not check(p, tmp_path / "out", sim=False, log=lambda s: None)
    assert "no \"stock\"" in (tmp_path / "out" / "sign_report.txt").read_text()


def test_sim_g54_comes_from_the_machine_json():
    m = json.loads(PRINTNC.read_text())
    assert sim_var(m["work_offset"]) == (PRINTNC.parent / "printnc_sim.var").read_text()


def test_check_sim_raises_only_the_speed_limits():
    """The check's sim runs with speed and acceleration limits raised (LinuxCNC only
    slows down to meet them); soft limits, homing and everything else stay as they are."""
    ini = (ROOT / "machine" / "printnc_sim.ini").read_text()
    fast = fast_sim_ini(ini)
    old, new = ini.splitlines(), fast.splitlines()
    assert len(old) == len(new)
    changed = {(a, b) for a, b in zip(old, new) if a != b}
    assert changed == {("MAX_LINEAR_VELOCITY = 283", "MAX_LINEAR_VELOCITY = 30000"),
                       ("MAX_VELOCITY = 283", "MAX_VELOCITY = 30000"),
                       ("MAX_ACCELERATION = 2000", "MAX_ACCELERATION = 1000000"),
                       ("MAX_ACCELERATION = 360000", "MAX_ACCELERATION = 1000000")}
    # 2 x MAX_LINEAR_VELOCITY ([DISPLAY], [TRAJ]), 6 linear axes/joints x 2 keys, A's 2 accelerations
    assert sum(a != b for a, b in zip(old, new)) == 2 + 12 + 2
    assert "MAX_VELOCITY = 36000" in new and "MAX_ANGULAR_VELOCITY = 36000" in new   # already above
    assert "MAX_FEED_OVERRIDE = 50.0" in new and "MAX_LIMIT = 1035" in new
    # only in speed sections, comments and other keys untouched
    assert fast_sim_ini("[FOO]\nMAX_VELOCITY = 5\n[JOINT_0]\nMAX_VELOCITY = 5 ; x\r\n") == \
        "[FOO]\nMAX_VELOCITY = 5\n[JOINT_0]\nMAX_VELOCITY = 30000 ; x\r\n"


def manual_machine(tmp_path):
    """The provisional PrintNC without a tool changer (as it is built now)."""
    m = json.loads(PRINTNC.read_text())
    m["tool_change"] = "manual"
    m.pop("atc_pockets", None)
    for k in ("sim",):                                   # relative paths: keep them pointing at machine/
        m[k] = {**m[k], "ini": str(PRINTNC.parent / m[k]["ini"])}
    p = tmp_path / "manual.json"
    p.write_text(json.dumps(m))
    return p


def test_manual_tool_changes_write_one_program_per_tool(tmp_path):
    from camcore.verify import Machine, machine_from_library, run
    out = tmp_path / "out"
    (out).mkdir()
    (out / "sign.ngc").write_text("old single program")
    assert check(copy_job(tmp_path), out, manual_machine(tmp_path), sim=False, log=lambda s: None)
    files = sorted(f.name for f in out.glob("sign_*.ngc"))
    assert files == ["sign_1_T1.ngc", "sign_2_T4.ngc", "sign_3_T1.ngc"]     # the cut-out (em3) stays last
    assert not (out / "sign.ngc").exists()
    progs = [(out / f).read_text() for f in files]
    assert progs[0].splitlines()[1] == ("(program 1 of 3: T1 em3 D3.175 - mount it, touch off Z on the stock "
                                        "top at X80 Y45, then run)")
    assert progs[1].splitlines()[1].startswith("(program 2 of 3: T4 v60 D12.7 - mount it, touch off Z")
    assert all(p.count(" M6 ") == 1 for p in progs)                         # one tool each
    report = (out / "sign_report.txt").read_text()
    assert "manual tool changes: 3 programs" in report and "PASSED WITHOUT SIM" in report
    # the two programs cut exactly what the single program cuts
    machine = machine_from_library(Machine.load(PRINTNC), json.loads((EX / "tools.json").read_text()))
    job = json.loads((EX / "sign_job.json").read_text())
    stock = None
    for prog in progs:
        issues, _, stock = run(prog, machine, job["stock"], start=stock)
        assert not [i for i in issues if i.level == "error"]
    _, _, single = run((EX / "sign.ngc").read_text(), machine, job["stock"])
    assert np.allclose(stock.h, single.h)


def test_the_touch_off_spot_is_on_uncut_stock(tmp_path):
    from camcore.check import TOUCHOFF_RADIUS, touchoff_spot
    from camcore.verify import Stock
    s = Stock({"type": "box", "x": [0, 100], "y": [0, 50], "z": [-10, 0]})
    assert touchoff_spot(s) == (50, 25)                            # the middle of fresh stock
    s.h[:150, :] = -1                                              # X 0..74.5 cut down
    x, y = touchoff_spot(s)
    assert x >= 75 + TOUCHOFF_RADIUS - 0.5 and 10 <= y <= 40
    s.h[:, :] = -0.1                                               # the whole top faced
    assert touchoff_spot(s) is None


def test_no_touch_off_spot_left_fails_the_check(tmp_path):
    job = json.loads((EX / "sign_job.json").read_text())
    st = job["stock"]
    face = {"op": "pocket", "id": "face", "shape": "all", "tool": "em6", "depth": 0.5, "step_down": 0.5}
    job["shapes"]["all"] = {"type": "rect", "x": st["x"][0] - 5, "y": st["y"][0] - 5,
                            "w": st["x"][1] - st["x"][0] + 10, "h": st["y"][1] - st["y"][0] + 10}
    p = copy_job(tmp_path, shapes=job["shapes"], operations=[face] + job["operations"])
    assert not check(p, tmp_path / "out", manual_machine(tmp_path), sim=False, log=lambda s: None)
    report = (tmp_path / "out" / "sign_report.txt").read_text()
    assert "no uncut stock top" in report and not list((tmp_path / "out").glob("*.ngc"))


def test_one_tool_jobs_stay_one_program_on_a_manual_machine(tmp_path):
    job = json.loads((EX / "sign_job.json").read_text())
    ops = [op for op in job["operations"] if op["tool"] == "em3"]
    out = tmp_path / "out"
    assert check(copy_job(tmp_path, operations=ops), out, manual_machine(tmp_path), sim=False, log=lambda s: None)
    assert [f.name for f in out.glob("*.ngc")] == ["sign.ngc"]
