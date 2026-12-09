# SPDX-License-Identifier: GPL-3.0-or-later
"""camcore tools: the central tool bench (toolbench.py) from the command line.

    camcore tools add            question by question, like the rotary wizard (flags answer them)
    camcore tools number em6 7   give em6 tool number 7
    camcore tools remove em6     delete a tool
    camcore tools pull | show | sync-tbl ...   see toolbench.py

Every change is checked, committed to the bench repository and pushed; the desktop app's
"Add tool" dialog builds its form from the same QUESTIONS.
"""
from __future__ import annotations

import argparse
import copy
import math
import re
import sys
from dataclasses import dataclass
from typing import Callable

from . import toolbench
from .tools import Tool
from .wizard import Asker, WizardError, choice, fmt, number, yes_no

KINDS = ("flat", "ball", "bull", "vbit")
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


class Session:
    """The bench's tools as loaded (`inventory`) and the answers so far (`a`)."""

    def __init__(self, inventory: dict):
        self.inventory, self.a = inventory, {}

    def owner(self, number: int) -> str | None:
        return next((k for k, t in self.inventory.items() if t.get("number") == number), None)


@dataclass(frozen=True)
class Question:
    """Like wizard.Question, plus `when` (the question applies only if it returns True)."""
    key: str
    text: Callable
    default: Callable
    parse: Callable
    options: Callable | None = None
    when: Callable = lambda s: True


def _cut_height(s) -> float:
    """A V-bit's cutting height: where its cone reaches the full diameter."""
    return (s.a["diameter"] / 2) / math.tan(math.radians(s.a["v_angle"]) / 2)


def _flute_default(s) -> str:
    if s.a["kind"] == "vbit":
        return fmt(round(_cut_height(s), 1))
    return fmt(round(max(3.0, 3 * s.a["diameter"]), 1))


def suggest_name(s) -> str:
    a = s.a
    d = fmt(a["diameter"])
    base = {"flat": f"em{d}", "ball": f"ball{d}", "bull": f"bull{d}r{fmt(a.get('corner_radius', 0))}",
            "vbit": f"v{fmt(a.get('v_angle', 90))}-{d}"}[a["kind"]]
    name, n = base, 2
    while name in s.inventory:
        name, n = f"{base}-{n}", n + 1
    return name


def _name(s):
    def parse(v):
        v = v.strip()
        if not NAME.match(v):
            raise WizardError(f"{v!r}: use letters, digits and . _ + - (no spaces)")
        if v in s.inventory:
            raise WizardError(f"{v!r} is already in the tool bench")
        return v
    return parse


def _number(s):
    def parse(v):
        try:
            n = int(v.strip())
        except ValueError:
            raise WizardError(f"{v!r} is not a whole number") from None
        if n < 1:
            raise WizardError("tool numbers start at 1")
        if s.owner(n):
            raise WizardError(f"T{n} is {s.owner(n)} already")
        return n
    return parse


def _with_cutting(s) -> list[str]:
    return ["-"] + [k for k, t in s.inventory.items() if t.get("cutting")]


QUESTIONS = [
    Question("kind", lambda s: f"Kind ({'/'.join(KINDS)})", lambda s: "flat", lambda s: choice(KINDS),
             lambda s: list(KINDS)),
    Question("diameter", lambda s: "Cutting diameter, mm" + (" (the widest part of the cone)"
                                                               if s.a.get("kind") == "vbit" else ""),
             lambda s: "6", lambda s: number(0.1, 100)),
    Question("corner_radius", lambda s: "Corner radius, mm", lambda s: fmt(min(1.0, s.a["diameter"] / 4)),
             lambda s: number(0.01, s.a["diameter"] / 2, why_hi=" (at most half the diameter)"),
             when=lambda s: s.a.get("kind") == "bull"),
    Question("v_angle", lambda s: "Included angle, degrees", lambda s: "60",
             lambda s: number(10, 170), lambda s: ["30", "60", "90", "120"],
             when=lambda s: s.a.get("kind") == "vbit"),
    Question("flute_length", lambda s: "Flute length (cutting length), mm", _flute_default,
             lambda s: number(0.1, 200)),
    Question("center_cutting", lambda s: "Centre cutting: may it plunge straight down? (y/n)",
             lambda s: "y" if s.a.get("kind") in ("ball", "vbit") else "n", lambda s: yes_no,
             lambda s: ["y", "n"]),
    Question("gauge_length", lambda s: "Spindle nose to tool tip, mm (an estimate; for the collision check)",
             lambda s: fmt(round(s.a["flute_length"] + 20)), lambda s: number(1, 300)),
    Question("cutting_from", lambda s: "Copy feeds and speeds per material from (tool, or - for none yet)",
             lambda s: "-", lambda s: choice(_with_cutting(s)), _with_cutting),
    Question("number", lambda s: "Tool number (T in LinuxCNC; M6 asks for the tool by it)",
             lambda s: str(toolbench.next_number(s.inventory)), _number),
    Question("name", lambda s: "Name (short, unique; jobs refer to it)", suggest_name, _name),
]


def applicable(s: Session):
    return [q for q in QUESTIONS if q.when(s)]


def ask_all(s: Session, ask: Asker, args=None):
    for q in QUESTIONS:
        if q.when(s):
            given = getattr(args, q.key, None) if args is not None else None
            s.a[q.key] = ask(q.text(s), q.default(s), q.parse(s), given)


def tool_entry(s: Session) -> dict:
    """The tools.json entry for the answers (checked like a library tool)."""
    a = s.a
    t = {"number": a["number"], "kind": a["kind"], "diameter": a["diameter"]}
    if a["kind"] == "bull":
        t["corner_radius"] = a["corner_radius"]
    if a["kind"] == "vbit":
        t["v_angle"] = a["v_angle"]
    t.update(flute_length=a["flute_length"], center_cutting=a["center_cutting"], gauge_length=a["gauge_length"])
    if a.get("cutting_from", "-") != "-":
        t["cutting"] = copy.deepcopy(s.inventory[a["cutting_from"]]["cutting"])
    try:
        Tool.from_dict({"name": a["name"], **t})
    except (TypeError, ValueError) as e:
        raise WizardError(str(e)) from None
    return t


def add_change(name: str, entry: dict):
    def change(inventory):
        if name in inventory:
            raise ValueError(f"{name!r} is already in the tool bench")
        inventory[name] = entry
    return change


def add_message(name: str, entry: dict) -> str:
    return f"Add T{entry['number']} {name}: {entry['kind']} D{fmt(entry['diameter'])}"


def number_change(name: str, number: int):
    def change(inventory):
        if name not in inventory:
            raise ValueError(f"{name!r} is not in the tool bench")
        inventory[name]["number"] = number          # toolbench.library refuses a taken number
    return change


def remove_change(name: str):
    def change(inventory):
        if name not in inventory:
            raise ValueError(f"{name!r} is not in the tool bench")
        del inventory[name]
    return change


def _bench_session() -> Session:
    bench = toolbench.current(refresh=True)
    if bench.warning:
        raise RuntimeError(bench.warning)
    return Session(toolbench.load(bench.path))


def main(argv=None, input_fn=input, log=print) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] not in (["add"], ["number"], ["remove"]):
        return toolbench.main(argv)
    ap = argparse.ArgumentParser(prog="camcore tools", description="Change the central tool bench "
                                 "(each change is committed and pushed)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add a tool, question by question")
    a.add_argument("--yes", action="store_true", help="take the suggested answer for every question not given")
    for q in QUESTIONS:
        a.add_argument(f"--{q.key.replace('_', '-')}", dest=q.key)
    n = sub.add_parser("number", help="give a tool another tool number")
    n.add_argument("name")
    n.add_argument("number", type=int)
    rm = sub.add_parser("remove", help="delete a tool from the bench")
    rm.add_argument("name")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "add":
            s = _bench_session()
            ask_all(s, Asker(args.yes, input_fn, log), args)
            entry = tool_entry(s)
            change, msg = add_change(s.a["name"], entry), add_message(s.a["name"], entry)
        elif args.cmd == "number":
            change, msg = number_change(args.name, args.number), f"{args.name}: T{args.number}"
        else:
            change, msg = remove_change(args.name), f"Remove {args.name}"
        bench = toolbench.edit(change, msg)
    except (WizardError, ValueError, RuntimeError, OSError) as e:
        log(f"not changed: {e}")
        return 1
    except EOFError:
        log("not changed: input ended")
        return 1
    log(f"{msg}: pushed as {bench.describe()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
