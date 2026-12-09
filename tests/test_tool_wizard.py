# SPDX-License-Identifier: GPL-3.0-or-later
"""camcore tools add / number / remove against a local bench (fixture from test_toolbench)."""
import pytest

from camcore import toolbench
from camcore.tool_wizard import Session, main, suggest_name, tool_entry
from test_toolbench import bench, example_bench, origin_tools  # noqa: F401 - bench is a fixture


def run(argv, answers=()):
    it, log = iter(answers), []
    code = main(argv, input_fn=lambda prompt: (log.append(prompt), next(it))[1], log=log.append)
    return code, log


def test_add_takes_every_suggestion_with_yes(bench):
    code, log = run(["add", "--yes", "--diameter", "8"])
    assert code == 0, log
    assert origin_tools(bench)["em8"] == {"number": 6, "kind": "flat", "diameter": 8.0, "flute_length": 24.0,
                                          "center_cutting": False, "gauge_length": 44.0}
    assert "pushed as tool bench" in log[-1] and "Add T6 em8" in log[-1]


def test_add_asks_only_what_applies_to_the_kind(bench):
    answers = ["vbit", "12.7", "", "", "", "", "v90", "", ""]     # kind, d, angle, flute, centre, gauge, ...
    code, log = run(["add"], answers)
    assert code == 0, log
    prompts = [p for p in log if p.endswith(": ")]
    assert any(p.startswith("Included angle") for p in prompts)
    assert not any(p.startswith("Corner radius") for p in prompts)
    inv = origin_tools(bench)
    t = inv["v60-12.7"]
    assert t["v_angle"] == 60 and t["center_cutting"] is True and t["number"] == 6
    assert t["flute_length"] == pytest.approx(11.0)        # cone height: 6.35 / tan 30
    assert t["cutting"] == inv["v90"]["cutting"]


def test_add_asks_again_after_a_bad_answer(bench):
    answers = ["mill", "flat", "-3", "6", "", "", "", "", "2", "7", "em6", "em6-b"]
    code, log = run(["add"], answers)
    assert code == 0, log
    assert any("is not one of" in m for m in log) and any("too small" in m for m in log)
    assert any("T2 is em6 already" in m for m in log)
    assert any("already in the tool bench" in m for m in log)
    assert origin_tools(bench)["em6-b"]["number"] == 7


def test_number_and_remove(bench):
    assert run(["number", "em10", "8"])[0] == 0
    assert origin_tools(bench)["em10"]["number"] == 8
    code, log = run(["number", "em10", "1"])
    assert code == 1 and "both have number 1" in log[-1]
    assert run(["remove", "em6"])[0] == 0
    assert "em6" not in origin_tools(bench)
    code, log = run(["remove", "nope"])
    assert code == 1 and "not in the tool bench" in log[-1]


def test_bull_nose_needs_a_corner_radius_that_fits():
    s = Session(example_bench())
    s.a = {"kind": "bull", "diameter": 6.0, "corner_radius": 1.0, "flute_length": 18, "center_cutting": False,
           "gauge_length": 40, "cutting_from": "-", "number": 9}
    assert suggest_name(s) == "bull6r1"
    s.a["name"] = "bull6r1"
    assert tool_entry(s)["corner_radius"] == 1.0
    assert toolbench.library({**s.inventory, "bull6r1": tool_entry(s)})
