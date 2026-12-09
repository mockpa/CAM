# SPDX-License-Identifier: GPL-3.0-or-later
"""camcore machine import: a camcore machine profile from the real LinuxCNC config.

    camcore machine import machine/printnc-fraese/printnc.ini -o machine/printnc_fraese

reads the INI, its PARAMETER_FILE (G54) and HAL files and writes
  OUT.json          verify's machine JSON: travel and rapid rate from [AXIS_*], the G54 of the
                    parameter file as work_offset, "tool_change": "manual" when M6 is
                    hal_manualtoolchange without a remap, the A axis only with --a
  OUT_sim.ini       the sim's INI: the same axis limits, velocities, accelerations and home
                    positions on simulated HAL (basic_sim), Y as one joint (a gantry's second
                    Y joint only follows the first)
  OUT_sim.var       G54 for manual sim runs (camcore check writes its own from work_offset)

The tool table is not imported: the tool bench is the source of tool numbers (toolbench.py
writes the machine's tool.tbl from it). Nothing in the LinuxCNC config describes the machine
body (spindle, gantry, table); add a "body" by hand once it is measured (see body.py).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LINEAR = "XYZ"


class IniError(ValueError):
    pass


def read_ini(text: str) -> dict:
    """LinuxCNC INI as {SECTION: {KEY: [values]}} (keys may repeat; # and ; start comments
    only at the start of a line, as in LinuxCNC)."""
    out, section = {}, None
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        m = re.fullmatch(r"\[([^\]]+)\]", s)
        if m:
            section = out.setdefault(m[1].strip().upper(), {})
            continue
        if "=" not in s or section is None:
            raise IniError(f"line {n}: {s!r} is not KEY = VALUE inside a [SECTION]")
        k, v = s.split("=", 1)
        section.setdefault(k.strip().upper(), []).append(v.strip())
    return out


def get(ini: dict, section: str, key: str, default=None):
    vals = ini.get(section, {}).get(key)
    if not vals:
        if default is not None:
            return default
        raise IniError(f"[{section}] {key} is missing")
    return vals[-1]


def num(ini: dict, section: str, key: str, default=None) -> float:
    v = get(ini, section, key, default)
    try:
        return float(v)
    except (TypeError, ValueError):
        raise IniError(f"[{section}] {key} = {v!r} is not a number") from None


def coordinates(ini: dict) -> str:
    """The axis letters, e.g. "XYZA" for COORDINATES = X Y Y Z A (gantry: Y twice)."""
    raw = get(ini, "TRAJ", "COORDINATES", "")
    if not raw:
        m = re.search(r"coordinates=(\S+)", get(ini, "KINS", "KINEMATICS", ""), re.I)
        raw = m[1] if m else ""
    letters = "".join(dict.fromkeys(c for c in raw.upper() if c.isalpha()))
    if not set(LINEAR) <= set(letters):
        raise IniError(f"coordinates {raw!r}: camcore needs X, Y and Z")
    return letters


def axis(ini: dict, letter: str) -> dict:
    sec = f"AXIS_{letter}"
    if sec not in ini:
        raise IniError(f"[{sec}] is missing")
    lo, hi = num(ini, sec, "MIN_LIMIT"), num(ini, sec, "MAX_LIMIT")
    if lo >= hi:
        raise IniError(f"[{sec}] MIN_LIMIT {lo} is not below MAX_LIMIT {hi}")
    return {"min": lo, "max": hi, "vel": num(ini, sec, "MAX_VELOCITY"), "acc": num(ini, sec, "MAX_ACCELERATION")}


def joints_of(ini: dict, letter: str) -> list[int]:
    """Joint numbers of an axis (trivkins: joints in COORDINATES order)."""
    raw = get(ini, "TRAJ", "COORDINATES", "") or ""
    letters = [c for c in raw.upper() if c.isalpha()]
    return [i for i, c in enumerate(letters) if c == letter]


def home(ini: dict, letter: str, ax: dict) -> float:
    """Where the axis stands after homing: HOME of its first joint, inside the limits."""
    js = joints_of(ini, letter)
    h = num(ini, f"JOINT_{js[0]}", "HOME", 0.0) if js else 0.0
    return min(max(h, ax["min"]), ax["max"])


def read_var(text: str) -> dict:
    """LinuxCNC parameter file as {number: value}."""
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            out[int(parts[0])] = float(parts[1])
    return out


def g54(var: dict) -> dict:
    """G54 (parameters 5221..5224) as camcore's work_offset."""
    return {k: round(var.get(p, 0.0), 6) for k, p in zip("xyza", range(5221, 5225))}


def manual_tool_change(ini: dict, ini_dir: Path) -> bool:
    """M6 is hal_manualtoolchange (loaded in a HAL file) and not remapped."""
    if any(re.match(r"M0*6\b", r.strip(), re.I) for r in ini.get("RS274NGC", {}).get("REMAP", [])):
        return False
    hal = []
    for key in ("HALFILE", "POSTGUI_HALFILE"):
        for f in ini.get("HAL", {}).get(key, []):
            p = ini_dir / f
            if p.is_file():
                hal.append(p.read_text(errors="replace"))
    return any("hal_manualtoolchange" in h for h in hal)


def _num(v: float):
    return int(v) if float(v).is_integer() else v


def machine_profile(ini: dict, ini_dir: Path, with_a: bool = False) -> tuple[dict, list[str]]:
    """(machine JSON dict without the "sim" entry, notes for the user)."""
    letters = coordinates(ini)
    axes = {c: axis(ini, c) for c in letters if c in LINEAR}
    notes = []
    has_a = "A" in letters and with_a
    if "A" in letters and not with_a:
        notes.append("A axis in the INI left out (has_a false): rotary and indexed jobs are refused; "
                     "import with --a once the rotary unit is commissioned")
    if with_a and "A" not in letters:
        raise IniError("--a: the INI has no A axis")
    pfile = ini_dir / get(ini, "RS274NGC", "PARAMETER_FILE", "linuxcnc.var")
    if pfile.is_file():
        offset = g54(read_var(pfile.read_text()))
    else:
        offset = {"x": 0, "y": 0, "z": 0, "a": 0}
        notes.append(f"no parameter file {pfile.name}: G54 set to 0 0 0")
    if not has_a:
        offset.pop("a")
    for c in "xyz":
        lo, hi = axes[c.upper()]["min"], axes[c.upper()]["max"]
        if not lo <= offset[c] <= hi:
            notes.append(f"G54 {c.upper()} {offset[c]} is outside the {c.upper()} travel {lo}..{hi}")
    manual = manual_tool_change(ini, ini_dir)
    if not manual:
        notes.append("M6 is remapped or not hal_manualtoolchange: tool_change \"auto\" (one program per job)")
    rapid = min(axes["X"]["vel"], axes["Y"]["vel"]) * 60
    name = get(ini, "EMC", "MACHINE", "LinuxCNC")
    d = {
        "_comment": f"Imported from the LinuxCNC config of {name} by `camcore machine import`. "
                    "Re-run the import after changing the INI or G54; it keeps the keys it does not write "
                    "(add a measured \"body\" by hand).",
        "travel": {c.lower(): [_num(axes[c]["min"]), _num(axes[c]["max"])] for c in LINEAR},
        "work_offset": {k: _num(v) for k, v in offset.items()},
        "has_a": has_a,
        "rapid_rate": _num(rapid),
    }
    d["tool_change"] = "manual" if manual else "auto"
    d["tool_table"] = None
    spindle = ini.get("SPINDLE_0", {})
    if "MAX_FORWARD_VELOCITY" in spindle:
        d["spindle_rpm"] = [_num(num(ini, "SPINDLE_0", "MIN_FORWARD_VELOCITY", 0)),
                            _num(num(ini, "SPINDLE_0", "MAX_FORWARD_VELOCITY"))]
    d["stock"] = {"type": "box", "x": [0, 160], "y": [0, 90], "z": [-18, 0]}
    return d, notes


def sim_ini(ini: dict, name: str) -> str:
    """The sim's INI: real axis limits, speeds and homes on basic_sim, one joint per axis."""
    letters = [c for c in coordinates(ini) if c in LINEAR + "A"]
    axes = {c: axis(ini, c) for c in letters}
    coords = "".join(letters)
    traj_vel = num(ini, "TRAJ", "MAX_LINEAR_VELOCITY", max(axes[c]["vel"] for c in LINEAR))
    lines = [
        f"# Sim of {get(ini, 'EMC', 'MACHINE', 'the machine')}, written by `camcore machine import` from its INI:",
        "# the same axis limits, velocities, accelerations and home positions on simulated HAL.",
        "# One joint per axis (a gantry's second Y joint only follows the first). Do not edit:",
        "# re-run the import. Use with the .var (G54) as /work/machine.ini and /work/machine.var.",
        "",
        "[EMC]", f"MACHINE = {name}-sim", "VERSION = 1.1", "",
        "[DISPLAY]", "DISPLAY = axis", "OPEN_FILE = /work/program.ngc", "POSITION_OFFSET = RELATIVE",
        "POSITION_FEEDBACK = ACTUAL", "MAX_FEED_OVERRIDE = 50.0", f"MAX_LINEAR_VELOCITY = {_num(traj_vel)}",
        f"GEOMETRY = {coords}", "CYCLE_TIME = 0.100", "",
        "[TASK]", "TASK = milltask", "CYCLE_TIME = 0.010", "",
        "[RS274NGC]", "PARAMETER_FILE = sim.var", "SUBROUTINE_PATH = .", "",
        "[EMCMOT]", "EMCMOT = motmod", "COMM_TIMEOUT = 1.0", "BASE_PERIOD = 0", "SERVO_PERIOD = 1000000", "",
        "[HAL]", "HALUI = halui",
        "# -no_use_hal_manualtoolchange: tool changes complete instantly instead of popping a dialog",
        "HALFILE = LIB:basic_sim.tcl -no_use_hal_manualtoolchange", "",
        "[TRAJ]", f"COORDINATES = {coords}", "LINEAR_UNITS = mm", "ANGULAR_UNITS = degree",
        f"DEFAULT_LINEAR_VELOCITY = {_num(min(traj_vel, num(ini, 'TRAJ', 'DEFAULT_LINEAR_VELOCITY', 10)))}",
        f"MAX_LINEAR_VELOCITY = {_num(traj_vel)}",
    ]
    if "MAX_LINEAR_ACCELERATION" in ini.get("TRAJ", {}):
        lines.append(f"MAX_LINEAR_ACCELERATION = {_num(num(ini, 'TRAJ', 'MAX_LINEAR_ACCELERATION'))}")
    if "A" in axes:
        lines += ["DEFAULT_ANGULAR_VELOCITY = 30", f"MAX_ANGULAR_VELOCITY = {_num(axes['A']['vel'])}"]
    lines += ["", "[EMCIO]", "# Without EMCIO = io, task never sees io finish E-stop reset and hangs there.",
              "EMCIO = io", "CYCLE_TIME = 0.100", "TOOL_TABLE = tool.tbl", "",
              "[KINS]", f"KINEMATICS = trivkins coordinates={coords}", f"JOINTS = {len(letters)}"]
    for j, c in enumerate(letters):
        a = axes[c]
        h = home(ini, c, a)
        lims = [f"MIN_LIMIT = {_num(a['min'])}", f"MAX_LIMIT = {_num(a['max'])}",
                f"MAX_VELOCITY = {_num(a['vel'])}", f"MAX_ACCELERATION = {_num(a['acc'])}"]
        seq = 0 if c == "Z" else 1
        lines += ["", f"[AXIS_{c}]", *lims, f"[JOINT_{j}]", f"TYPE = {'ANGULAR' if c == 'A' else 'LINEAR'}",
                  *lims, f"HOME = {_num(h)}", f"HOME_OFFSET = {_num(h)}", f"HOME_SEQUENCE = {seq}"]
    return "\n".join(lines) + "\n"


def sim_var(offset: dict) -> str:
    from .check import sim_var as var
    return var(offset)


def dump(d: dict) -> str:
    """JSON with short lists and the small dicts (travel, offsets) on one line."""
    text = json.dumps(d, indent=2, ensure_ascii=False)
    text = re.sub(r"\[\s+([^\[\]{}]*?)\s+\]", lambda m: "[" + re.sub(r",\s+", ", ", m[1]) + "]", text)
    text = re.sub(r"\{\s+([^{}\[]*?)\s+\}", lambda m: "{" + re.sub(r",\s+", ", ", re.sub(r"\s*\n\s*", " ", m[1])) + "}", text)
    return text + "\n"


def import_config(ini_path, out_stem, with_a: bool = False) -> tuple[list[Path], list[str]]:
    """Write OUT.json, OUT_sim.ini and OUT_sim.var; returns (files, notes)."""
    ini_path, out_stem = Path(ini_path), Path(out_stem)
    ini = read_ini(ini_path.read_text(errors="replace"))
    d, notes = machine_profile(ini, ini_path.parent, with_a)
    name = out_stem.name
    d["sim"] = {"ini": f"{name}_sim.ini"}
    old_path = out_stem.with_name(f"{name}.json")
    if old_path.is_file():                      # keep what was added by hand (body, ...)
        old = json.loads(old_path.read_text())
        kept = [k for k in old if k not in d]
        d.update({k: old[k] for k in kept})
        if kept:
            notes.append(f"kept from the old {old_path.name}: {', '.join(kept)}")
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    files = [out_stem.with_name(f"{name}.json"), out_stem.with_name(f"{name}_sim.ini"),
             out_stem.with_name(f"{name}_sim.var")]
    files[0].write_text(dump(d))
    files[1].write_text(sim_ini(ini, name))
    files[2].write_text(sim_var(d["work_offset"]))
    return files, notes


def main(argv=None, log=print) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    ap = argparse.ArgumentParser(prog="camcore machine", description="Machine profiles from LinuxCNC configs")
    sub = ap.add_subparsers(dest="cmd", required=True)
    im = sub.add_parser("import", help="write OUT.json, OUT_sim.ini and OUT_sim.var from a LinuxCNC INI")
    im.add_argument("ini")
    im.add_argument("-o", "--out", help="output path without extension (default: the INI's name next to it)")
    im.add_argument("--a", action="store_true", help="include the A axis (rotary jobs allowed)")
    args = ap.parse_args(argv)
    ini = Path(args.ini)
    try:
        files, notes = import_config(ini, Path(args.out) if args.out else ini.with_suffix(""), args.a)
    except (OSError, IniError) as e:
        log(f"not imported: {e}")
        return 1
    for n in notes:
        log(f"note: {n}")
    for f in files:
        log(f"wrote {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
