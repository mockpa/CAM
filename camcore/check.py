# SPDX-License-Identifier: GPL-3.0-or-later
"""camcore check JOB.json: the one gate every program goes through.

Generates the G-code, dry-runs it with camcore-verify (machine JSON + the job's
stock), runs it through LinuxCNC in the sim container, writes the viewer, and
only then writes the .ngc to the output folder. If anything fails, the output
folder gets a report and nothing else; an older .ngc or viewer of the same job
is deleted, so a stale program can never be taken by mistake.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .body import scene
from . import toolbench
from .job import library_data, load_job, run_job
from .post import job_post
from .tooltable import to_tbl
from .verify import Machine, machine_from_library, run

MACHINES = Path(__file__).resolve().parent.parent / "machine"
DEFAULT_MACHINE = MACHINES / "printnc_fraese.json"           # imported from the real LinuxCNC config
PROVISIONAL_MACHINE = MACHINES / "printnc_provisional.json"   # the planned machine: ATC, A axis


def default_machine() -> Path:
    """The machine JSON for jobs without "machine": $CAMCORE_MACHINE, else the real machine."""
    env = os.environ.get("CAMCORE_MACHINE")
    return Path(env) if env else DEFAULT_MACHINE
SIM_IMAGE = "camcore-sim"
SIM_TIMEOUT = 3 * 3600                        # s
PROGRESS = re.compile(r"CAMCORE-PROGRESS line (\d+)\s*$")   # printed by sim/run_check.py every 2 s


def job_library(job: dict, base: Path) -> dict:
    """The job's tool library as raw dicts (library file or tool bench, plus inline tools)."""
    lib, _ = library_data(job, base)
    return {**lib, **job.get("tools", {})}


def sim_var(work_offset: dict) -> str:
    """LinuxCNC parameter file with G54 (5221..5224 = X Y Z A) set from the machine JSON."""
    vals = {5220: 1.0, 5221: work_offset["x"], 5222: work_offset["y"], 5223: work_offset["z"],
            5224: work_offset.get("a", 0.0)}
    return "".join(f"{k}\t{v:.6f}\n" for k, v in vals.items())


SIM_MAX_VELOCITY = 30000.0        # mm/s (deg/s for A): floor for the check's sim only
SIM_MAX_ACCELERATION = 1e6        # mm/s^2 (deg/s^2)
_SPEED_KEY = re.compile(r"^(\s*)(MAX_(?:LINEAR_|ANGULAR_)?(VELOCITY|ACCELERATION))(\s*=\s*)([-+0-9.eE]+)(.*)$")


def fast_sim_ini(text: str) -> str:
    """The sim INI for `camcore check`: every axis, joint and trajectory speed and
    acceleration limit raised to at least SIM_MAX_VELOCITY / SIM_MAX_ACCELERATION.

    The check asks whether LinuxCNC accepts and runs the whole program (soft limits,
    interpreter and motion errors). LinuxCNC slows every move down to meet these
    limits, so they only decide how long the sim takes: with the PrintNC's real ones
    the sign example took 187 s, with these 28 s. The sim GUI keeps the real INI."""
    section, out = "", []
    for line in text.splitlines(keepends=True):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].upper()
        body = line.rstrip("\r\n")
        m = _SPEED_KEY.match(body)
        if m and (section in ("TRAJ", "DISPLAY") or section.startswith(("AXIS_", "JOINT_"))):
            floor = SIM_MAX_VELOCITY if m[3] == "VELOCITY" else SIM_MAX_ACCELERATION
            value = max(float(m[5]), floor)
            text_value = f"{value:.0f}" if value.is_integer() else repr(value)
            line = f"{m[1]}{m[2]}{m[4]}{text_value}{m[6]}{line[len(body):]}"
        out.append(line)
    return "".join(out)


def sim_tool_table(mdata: dict, machine_path: Path, library: dict) -> str:
    """The controller's real tool.tbl if the machine names one (as on the machine), else one from the library."""
    if mdata.get("tool_table"):
        return (machine_path.parent / mdata["tool_table"]).read_text()
    return to_tbl(library)


def run_sim(gcode: str, mdata: dict, machine_path: Path, library: dict, image: str,
            work_offset: dict | None = None, progress=None) -> tuple[bool, str]:
    """Run the program through LinuxCNC in the sim container, with G54 at `work_offset`
    (default: the machine JSON's). Returns (ok, log). `progress(line)` is called with
    the program line the sim has reached as it runs; those lines stay out of the log."""
    if shutil.which("docker") is None:
        return False, "docker not found (install it, or use --no-sim for a quick iteration)"
    sim = mdata.get("sim")
    if not sim or "ini" not in sim:
        return False, f"{machine_path} has no \"sim\": {{\"ini\": ...}} entry"
    with tempfile.TemporaryDirectory(prefix="camcore-sim-") as tmp:
        work = Path(tmp)
        work.chmod(0o755)                     # the container user must be able to read it
        (work / "program.ngc").write_text(gcode)
        (work / "machine.ini").write_text(fast_sim_ini((machine_path.parent / sim["ini"]).read_text()))
        (work / "machine.var").write_text(sim_var(work_offset or mdata["work_offset"]))
        (work / "tool.tbl").write_text(sim_tool_table(mdata, machine_path, library))
        p = subprocess.Popen(["docker", "run", "--rm", "-v", f"{work}:/work", image, "check", "/work/program.ngc"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        timed_out = threading.Event()
        timer = threading.Timer(SIM_TIMEOUT, lambda: (timed_out.set(), p.kill()))
        timer.start()
        out = []
        try:
            for line in p.stdout:
                m = PROGRESS.match(line)
                if not m:
                    out.append(line)
                elif progress is not None:
                    progress(int(m[1]))
            p.wait()
        finally:
            timer.cancel()
        if timed_out.is_set():
            return False, "LinuxCNC sim timed out after 3 h"
    log = "".join(out).strip()
    if "Unable to find image" in log or "pull access denied" in log:
        log += f"\n\nBuild the sim image first: cd sim && docker build -t {image} ."
    return p.returncode == 0, log


TOUCHOFF_RADIUS = 10.0     # mm of uncut stock top around a touch-off spot (room for the length sensor)


def manual_tool_change(mdata: dict) -> bool:
    """The machine has no tool changer: M6 waits while the operator swaps the tool, and
    nothing measures its length, so each tool's program starts with a Z touch-off."""
    return mdata.get("tool_change") == "manual"


def by_tool(paths) -> list[list]:
    """The toolpaths in runs of one tool, in cutting order."""
    runs = []
    for tp in paths:
        if runs and runs[-1][0].tool == tp.tool:
            runs[-1].append(tp)
        else:
            runs.append([tp])
    return runs


def touchoff_spot(stock) -> tuple[float, float] | None:
    """(x, y) on the box stock's top that is still uncut and farthest from any cut and the
    stock edges, or None if no spot has TOUCHOFF_RADIUS of uncut top around it."""
    import numpy as np
    from scipy.ndimage import distance_transform_edt
    uncut = np.pad(stock.h >= stock.top - 1e-6, 1)        # the padding is the stock edge
    dist = distance_transform_edt(uncut)[1:-1, 1:-1] * stock.res
    nx, ny = dist.shape
    off_centre = np.hypot(*np.meshgrid(np.arange(nx) - (nx - 1) / 2, np.arange(ny) - (ny - 1) / 2, indexing="ij"))
    best = dist >= dist.max() - 1e-9                       # ties: the one nearest the stock centre
    i, j = np.unravel_index(int(np.argmin(np.where(best, off_centre, np.inf))), dist.shape)
    if dist[i, j] < TOUCHOFF_RADIUS:
        return None
    return stock.x0 + i * stock.res, stock.y0 + j * stock.res


def _with_comments(gcode: str, comments: list[str]) -> str:
    """The program with comment lines after its first line (the "%")."""
    head, sep, rest = gcode.partition("\n")
    return head + sep + "".join(f"({c})\n" for c in comments) + rest


def check(job_path, out_dir="out", machine_path=None, sim: bool = True, image: str = SIM_IMAGE,
          log=print, progress=None) -> bool:
    """`progress(line, total)`, if given, follows the LinuxCNC sim through the program.

    On a machine with manual tool changes (machine JSON "tool_change": "manual") a job with
    several tools becomes one program per tool, NAME_1_T3.ngc, NAME_2_T5.ngc, ...: each is
    verified on the stock the earlier ones leave and names where to touch off Z on uncut top."""
    job_path = Path(job_path)
    name = job_path.stem.removesuffix("_job")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    view, report = out / f"{name}_view.html", out / f"{name}_report.txt"
    scene_file = out / f"{name}_scene.json"
    for f in [out / f"{name}.ngc", view, scene_file, *out.glob(f"{name}_[0-9]*_T*.ngc")]:
        f.unlink(missing_ok=True)             # never leave an older program next to a new report

    lines = [f"camcore check {job_path}"]
    ok = True

    def fail(msg):
        nonlocal ok
        ok = False
        lines.append(f"FAILED: {msg}")

    job, base = load_job(job_path)
    if machine_path is None:
        machine_path = base / job["machine"] if "machine" in job else default_machine()
    machine_path = Path(machine_path)
    mdata = json.loads(machine_path.read_text())
    lines.append(f"machine: {machine_path}")
    bench = None
    if toolbench.is_bench(job.get("tool_library")):
        try:                                  # every check starts from the bench's latest commit
            bench = toolbench.current(refresh=True)
            lines.append(f"tools: {bench.describe()} ({toolbench.bench_url()})")
            if bench.warning:
                lines.append(f"warning: {bench.warning}")
        except (OSError, RuntimeError) as e:
            fail(f"tool bench: {e}")
    try:
        library = job_library(job, base)
    except (OSError, ValueError) as e:
        fail(f"tool library: {e}")
        library = dict(job.get("tools", {}))

    machine = machine_from_library(Machine.load(machine_path), library)
    stock = job.get("stock")
    from . import verify
    if verify.KERNEL is None:
        log("note: verify runs in pure Python, several times slower (CAMCORE_VERIFY_PYTHON is set, or "
            "camcore_verify_kernel is not installed: pip install ./rust/verify_kernel)")

    programs = []                             # [file, gcode, comments, tool], in running order
    try:
        paths = run_job(job, base)
        lines += [f"note: {n}" for tp in paths for n in tp.notes]
        runs = by_tool(paths) if manual_tool_change(mdata) else [paths]
        unnumbered = sorted({r[0].tool.name for r in runs if r[0].tool.number is None})
        if len(runs) > 1 and unnumbered:      # each program's post would call its tool T1
            raise ValueError(f"give every tool a \"number\" (one program per tool): {', '.join(unnumbered)}")
        if len(runs) == 1:
            programs = [[out / f"{name}.ngc", job_post(job).emit(paths), [], None]]
        else:
            programs = [[out / f"{name}_{i}_T{job_post(job).tool_number(r[0].tool)}.ngc",
                         job_post(job).emit(r), [], r[0].tool] for i, r in enumerate(runs, start=1)]
        for prog in programs:
            if bench is not None:             # which tool data the program was made with
                prog[2].append(bench.describe())
    except Exception as e:                    # noqa: BLE001 - any failure here must end in a report
        fail(f"G-code generation: {type(e).__name__}: {e}")

    if programs and stock is None:
        fail("the job has no \"stock\"; camcore-verify needs it to find crashes")
    split = len(programs) > 1
    if split and stock is not None:
        lines.append(f"manual tool changes: {len(programs)} programs, one per tool, run in this order")
        if stock.get("type") != "box":
            fail("one program per tool needs Z touched off on the stock top for each tool; for rotary stock "
                 "that is not supported yet: use one tool per job")
        elif stock["z"][1] != 0:
            fail(f"one program per tool touches off Z0 on the stock top, but this stock's top is "
                 f"Z{stock['z'][1]:g}: put the top at Z0")
    all_motions, all_issues, texts, offset, stock_sim = [], [], [], 0, None
    if ok and programs and stock is not None:
        from dataclasses import replace
        for i, prog in enumerate(programs, start=1):
            path, gcode, comments, tool = prog
            if split:
                spot = touchoff_spot(stock_sim if stock_sim is not None else verify.Stock(stock))
                tnum = job_post(job).tool_number(tool)
                if spot is None:
                    fail(f"{path.name}: no uncut stock top with {TOUCHOFF_RADIUS:g} mm around it is left to touch "
                         f"off T{tnum} on (the earlier programs cut it): split the job differently")
                    break
                where = f"X{spot[0]:.0f} Y{spot[1]:.0f}"
                comments.append(f"program {i} of {len(programs)}: T{tnum} {tool.name} D{tool.diameter:g} - mount it, "
                                f"touch off Z on the stock top at {where}, then run")
                lines.append(f"  {i}. {path.name}: T{tnum} {tool.name}, touch off Z on the stock top at {where}")
            prog[1] = gcode = _with_comments(gcode, comments)
            issues, motions, stock_sim = run(gcode, machine, stock, start=stock_sim)
            errors = [x for x in issues if x.level == "error"]
            label = f"verify {path.name}" if split else "verify"
            lines.append(f"{label}: {len(motions)} moves, {len(errors)} errors, {len(issues) - len(errors)} warnings")
            lines += [f"  {x}" for x in issues]
            if errors:
                fail(f"camcore-verify found errors in {path.name}")
            all_motions += [replace(m, line=m.line + offset) for m in motions]
            all_issues += [replace(x, line=x.line + offset) for x in issues]
            texts.append(gcode)
            offset += len(gcode.splitlines())

    if ok and any(op.get("op") == "inlay" and op.get("fit_with") for op in job.get("operations", [])):
        from .inlay_fit import fit_for
        log("checking the inlay fit against the pocket job...")
        try:
            result = fit_for(job_path, job, base, machine_path)
            lines.append("inlay fit: " + ("OK" if result.ok else "FAILED"))
            lines += [f"  {s}" for s in result.lines()]
            if not result.ok:
                fail("the inlay plug does not fit its pocket")
        except Exception as e:            # noqa: BLE001 - any failure here must end in a report
            fail(f"inlay fit: {type(e).__name__}: {e}")

    if ok and sim:
        log("running the LinuxCNC sim (about a minute for ~10000 moves)...")
        done = 0
        total = sum(len(g.splitlines()) for _, g, _, _ in programs)
        for path, gcode, _, _ in programs:
            sim_ok, sim_log = run_sim(gcode, mdata, machine_path, library, image, machine.offset_for(stock),
                                      progress=(lambda n, d=done: progress(d + n, total)) if progress else None)
            done += len(gcode.splitlines())
            lines.append(("LinuxCNC sim " + path.name if split else "LinuxCNC sim") + ": "
                         + ("OK" if sim_ok else "FAILED"))
            lines += [f"  {s}" for s in sim_log.splitlines()]
            if not sim_ok:
                fail("LinuxCNC sim")
                break
    elif ok:
        lines.append("LinuxCNC sim: SKIPPED (--no-sim). Do not run this program on the machine.")

    if ok:
        from .viewer import write_viewer
        title = programs[0][0].name if not split else f"{name}: {len(programs)} programs"
        write_viewer(view, all_motions, machine, stock, stock_sim, all_issues, title=title,
                     program_text="".join(texts))
        if machine.body is not None:           # the sim GUI's vismach model (sim/camcore_vismach.py)
            offset = machine.offset_for(stock)
            data = scene(machine.body, offset, stock, machine.tools)
            if mdata.get("sim", {}).get("ini"):   # so the GUI runs the same LinuxCNC setup as the check
                data["sim"] = {"ini": (machine_path.parent / mdata["sim"]["ini"]).read_text(),
                               "var": sim_var(offset), "tool_tbl": sim_tool_table(mdata, machine_path, library)}
            scene_file.write_text(json.dumps(data))
            lines.append(f"wrote {scene_file}")
        for path, gcode, _, _ in programs:    # last: the programs only exist if everything above passed
            path.write_text(gcode)
            lines.append(f"wrote {path}")
        lines.append(f"wrote {view}")
        lines.append("PASSED" if sim else "PASSED WITHOUT SIM")
    report.write_text("\n".join(lines) + "\n")
    for s in lines:
        log(s)
    log(f"report: {report}")
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(prog="camcore check",
                                 description="Generate, verify and sim-check a job; write the .ngc only if all pass")
    ap.add_argument("job")
    ap.add_argument("-o", "--out-dir", default="out", help="output folder (default: out)")
    ap.add_argument("--machine", help="machine JSON (default: the job's \"machine\", else "
                                      "machine/printnc_fraese.json, or $CAMCORE_MACHINE)")
    ap.add_argument("--no-sim", action="store_true", help="skip the LinuxCNC sim for a quick iteration")
    ap.add_argument("--sim-image", default=SIM_IMAGE, help=f"sim Docker image (default: {SIM_IMAGE})")
    args = ap.parse_args(argv)
    ok = check(args.job, args.out_dir, args.machine, sim=not args.no_sim, image=args.sim_image)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
