# SPDX-License-Identifier: GPL-3.0-or-later
"""camcore machine import, and the real machine's profile it wrote (machine/printnc_fraese.*)."""
import json
from pathlib import Path

import pytest

from camcore.check import DEFAULT_MACHINE, default_machine, fast_sim_ini, sim_var
from camcore.machine_import import IniError, import_config, main, read_ini
from camcore.verify import Machine, machine_from_library, run

ROOT = Path(__file__).resolve().parent.parent
REAL_INI = ROOT / "machine" / "printnc-fraese" / "printnc.ini"
TOOLS = json.loads((ROOT / "examples" / "tools.json").read_text())

SAMPLE = """# small gantry mill
[EMC]
MACHINE = Sample
[RS274NGC]
PARAMETER_FILE = sample.var
[HALUI]
MDI_COMMAND = G10 L20 P1 X0
MDI_COMMAND = G10 L20 P1 Y0
[HAL]
HALFILE = sample.hal
[TRAJ]
COORDINATES = X Y Y Z A
MAX_LINEAR_VELOCITY = 50
[KINS]
KINEMATICS = trivkins coordinates=XYYZA kinstype=both
JOINTS = 5
[SPINDLE_0]
MIN_FORWARD_VELOCITY = 8000
MAX_FORWARD_VELOCITY = 20000
[AXIS_X]
MIN_LIMIT = 0
MAX_LIMIT = 600
MAX_VELOCITY = 50
MAX_ACCELERATION = 400
[JOINT_0]
HOME = 600
[AXIS_Y]
MIN_LIMIT = -5
MAX_LIMIT = 400.5
MAX_VELOCITY = 40
MAX_ACCELERATION = 400
[JOINT_1]
HOME = 400.5
[AXIS_Z]
MIN_LIMIT = -100
MAX_LIMIT = 0
MAX_VELOCITY = 20
MAX_ACCELERATION = 200
[AXIS_A]
MIN_LIMIT = -9999
MAX_LIMIT = 9999
MAX_VELOCITY = 180
MAX_ACCELERATION = 360
"""


def sample(tmp_path, ini=SAMPLE, hal="loadusr -W hal_manualtoolchange\n"):
    (tmp_path / "sample.ini").write_text(ini)
    (tmp_path / "sample.hal").write_text(hal)
    (tmp_path / "sample.var").write_text("5220\t1.000000\n5221\t50.5\n5222\t20\n5223\t-80.25\n5224\t0\n")
    return tmp_path / "sample.ini"


def test_import_reads_travel_g54_speeds_and_the_tool_change(tmp_path):
    files, notes = import_config(sample(tmp_path), tmp_path / "out" / "sample")
    assert [f.name for f in files] == ["sample.json", "sample_sim.ini", "sample_sim.var"]
    d = json.loads(files[0].read_text())
    assert d["travel"] == {"x": [0, 600], "y": [-5, 400.5], "z": [-100, 0]}
    assert d["work_offset"] == {"x": 50.5, "y": 20, "z": -80.25}
    assert d["has_a"] is False and any("A axis" in n for n in notes)
    assert d["rapid_rate"] == 40 * 60                      # the slower of X and Y, mm/min
    assert d["tool_change"] == "manual" and d["tool_table"] is None
    assert d["spindle_rpm"] == [8000, 20000]
    assert d["sim"] == {"ini": "sample_sim.ini"} and "body" not in d
    assert files[2].read_text() == sim_var(d["work_offset"])
    m = Machine.load(files[0])
    assert m.travel == d["travel"] and m.spindle_rpm == (8000, 20000)


def test_the_sim_ini_has_the_real_limits_on_one_joint_per_axis(tmp_path):
    files, _ = import_config(sample(tmp_path), tmp_path / "sample")
    ini = read_ini(files[1].read_text())
    assert ini["KINS"]["KINEMATICS"] == ["trivkins coordinates=XYZA"] and ini["KINS"]["JOINTS"] == ["4"]
    assert ini["TRAJ"]["COORDINATES"] == ["XYZA"]
    assert ini["AXIS_Y"]["MIN_LIMIT"] == ["-5"] and ini["JOINT_1"]["MAX_LIMIT"] == ["400.5"]
    assert ini["JOINT_1"]["HOME"] == ["400.5"] and ini["JOINT_0"]["HOME"] == ["600"]
    assert ini["JOINT_2"]["HOME"] == ["0"] and ini["JOINT_2"]["HOME_SEQUENCE"] == ["0"]   # Z first
    assert ini["AXIS_Z"]["MAX_VELOCITY"] == ["20"] and ini["JOINT_3"]["TYPE"] == ["ANGULAR"]
    assert "-no_use_hal_manualtoolchange" in ini["HAL"]["HALFILE"][0]
    assert "MAX_VELOCITY = 30000" in fast_sim_ini(files[1].read_text())


def test_a_and_remapped_m6(tmp_path):
    ini = SAMPLE.replace("[RS274NGC]\n", "[RS274NGC]\nREMAP = M6 modalgroup=6 prolog=change_prolog ngc=change\n")
    files, _ = import_config(sample(tmp_path, ini), tmp_path / "s", with_a=True)
    d = json.loads(files[0].read_text())
    assert d["has_a"] is True and d["work_offset"]["a"] == 0 and d["tool_change"] == "auto"
    files, _ = import_config(sample(tmp_path, hal="net estop iocontrol.0.emc-enable-in\n"), tmp_path / "t")
    assert json.loads(files[0].read_text())["tool_change"] == "auto"


def test_reimport_keeps_what_was_added_by_hand(tmp_path):
    files, _ = import_config(sample(tmp_path), tmp_path / "s")
    d = json.loads(files[0].read_text())
    d["body"] = {"spindle": []}
    d["travel"]["x"] = [0, 1]
    files[0].write_text(json.dumps(d))
    _, notes = import_config(sample(tmp_path), tmp_path / "s")
    d = json.loads(files[0].read_text())
    assert d["body"] == {"spindle": []} and d["travel"]["x"] == [0, 600]
    assert any("kept from the old s.json: body" in n for n in notes)


def test_bad_inis_are_refused(tmp_path):
    with pytest.raises(IniError, match="MIN_LIMIT 5.0 is not below"):
        import_config(sample(tmp_path, SAMPLE.replace("MIN_LIMIT = -100", "MIN_LIMIT = 5")), tmp_path / "s")
    with pytest.raises(IniError, match=r"\[AXIS_Z\] is missing"):
        import_config(sample(tmp_path, SAMPLE.replace("[AXIS_Z]", "[AXIS_W]")), tmp_path / "s")
    log = []
    assert main(["import", str(tmp_path / "nope.ini")], log=log.append) == 1 and "not imported" in log[0]


def test_the_real_profile_is_the_import_of_the_real_config(tmp_path):
    """machine/printnc_fraese.* are exactly what the import writes from machine/printnc-fraese/:
    re-run `camcore machine import machine/printnc-fraese/printnc.ini -o machine/printnc_fraese`
    after changing the config."""
    files, _ = import_config(REAL_INI, tmp_path / "printnc_fraese")
    for f in files:
        assert f.read_text() == (ROOT / "machine" / f.name).read_text(), f.name
    d = json.loads(files[0].read_text())
    assert d["travel"] == {"x": [0, 1020.8], "y": [0, 1020.4], "z": [-188, 0]}
    assert d["tool_change"] == "manual" and d["has_a"] is False and d["rapid_rate"] == 4500


def test_jobs_without_a_machine_use_the_real_one(monkeypatch):
    monkeypatch.delenv("CAMCORE_MACHINE")
    assert default_machine() == DEFAULT_MACHINE == ROOT / "machine" / "printnc_fraese.json"
    monkeypatch.setenv("CAMCORE_MACHINE", "/x/m.json")
    assert default_machine() == Path("/x/m.json")


def program(depth, rpm=12000, a=""):
    return (f"%\nG21 G90 G17 G94\nT1 M6\nG43 H1\nG0 X50 Y50\nG0 Z5\nS{rpm} M3\n"
            f"G1 Z{depth} F100{a}\nG0 Z5\nM5\nM30\n%\n")


def errors(gcode):
    m = machine_from_library(Machine.load(DEFAULT_MACHINE), TOOLS)
    return [i.message for i in run(gcode, m, None)[0] if i.level == "error"]


def test_the_real_limits_are_checked():
    """G54 Z -167.77 leaves 20.23 mm of Z travel below the stock top (Z travel ends at -188)."""
    assert errors(program(-20)) == []
    assert any("outside machine travel" in e for e in errors(program(-21)))
    assert any("S30000: the spindle runs at 6000..24000 rpm" in e for e in errors(program(-1, rpm=30000)))
    assert any("no rotary axis" in e for e in errors(program(-1, a=" A90")))


def test_the_rotary_wizard_refuses_a_machine_without_a(tmp_path, monkeypatch, capsys):
    from camcore.wizard import main as wizard_main
    monkeypatch.delenv("CAMCORE_MACHINE")
    assert wizard_main([str(ROOT / "examples" / "pawn.stl"), "--yes", "--no-sim", "--no-open",
                        "-o", str(tmp_path)]) == 2
    assert not list(tmp_path.iterdir())
    assert "has no A axis" in capsys.readouterr().err
