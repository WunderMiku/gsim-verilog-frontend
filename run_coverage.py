#!/usr/bin/env python3
"""Run coverage.py (converter code coverage) and verilator --coverage (stimulus coverage)."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
SCRIPT = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
BUILD = ROOT / "build" / "coverage"
VERILATOR_INC = Path("/usr/share/verilator/include")

sys.path.insert(0, str(ROOT))
import run_route2


def run_cmd(cmd: list[str], env=None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, env=env, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def run_python_coverage() -> dict:
    cov_data_dir = BUILD / "py_data"
    cov_data_dir.mkdir(parents=True, exist_ok=True)
    base_env = dict(os.environ)

    all_runs = []
    for level, top, src, _ in run_route2.POS_TESTS:
        all_runs.append((top, src, BUILD / "fir" / f"{top}.fir", True))
    for name, top, src, _, _ in run_route2.NEG_TESTS:
        all_runs.append((top, src, BUILD / "fir" / f"{name}.fir", False))

    for idx, (top, src, out_fir, expect_ok) in enumerate(all_runs):
        out_fir.parent.mkdir(parents=True, exist_ok=True)
        env = dict(base_env)
        env["COVERAGE_FILE"] = str(cov_data_dir / f".coverage.{idx}.{top}")
        r = run_cmd(
            [
                "coverage", "run", "--source", str(ROOT / "route2_pyslang"),
                str(SCRIPT), "--input", str(src), "--top", top, "--out", str(out_fir),
            ],
            env=env,
        )
        if expect_ok and r.returncode != 0:
            raise RuntimeError(f"coverage frontend failed for {top}: {r.stderr}")
        if not expect_ok and r.returncode == 0:
            raise RuntimeError(f"negative test {top} unexpectedly passed under coverage")

    comb_env = dict(base_env)
    comb_env["COVERAGE_FILE"] = str(BUILD / ".coverage")
    data_files = sorted(str(p) for p in cov_data_dir.glob(".coverage.*"))
    r_comb = run_cmd(["coverage", "combine", *data_files], env=comb_env)
    if r_comb.returncode != 0:
        raise RuntimeError(f"coverage combine failed:\n{r_comb.stderr}\n{r_comb.stdout}")

    r_txt = run_cmd(["coverage", "report", "-m"], env=comb_env)
    (BUILD / "py_cov.txt").write_text(r_txt.stdout + r_txt.stderr, encoding="utf-8")
    r_json = run_cmd(["coverage", "json", "-o", str(BUILD / "py_cov.json")], env=comb_env)
    if r_json.returncode != 0:
        raise RuntimeError(f"coverage json failed:\n{r_json.stderr}")
    j = json.loads((BUILD / "py_cov.json").read_text(encoding="utf-8"))
    totals = j.get("totals", {})
    print(f"[coverage.py] v2fir_pyslang.py: {totals.get('percent_covered_display', '?')}% "
          f"({totals.get('covered_lines', 0)}/{totals.get('num_statements', 0)} lines, "
          f"{totals.get('missing_lines', 0)} missing)")
    return totals


def parse_info_coverage(info_path: Path) -> dict[str, dict]:
    per_file: dict[str, dict] = {}
    cur = None
    for raw in info_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if raw.startswith("SF:"):
            cur = Path(raw[3:].strip()).name
            per_file.setdefault(cur, {"lines_found": 0, "lines_hit": 0})
        elif cur and raw.startswith("DA:"):
            parts = raw[3:].strip().split(",")
            if len(parts) >= 2:
                per_file[cur]["lines_found"] += 1
                if int(parts[1]) > 0:
                    per_file[cur]["lines_hit"] += 1
    return per_file


def run_verilator_coverage() -> dict:
    dat_dir = BUILD / "dat"
    annot_dir = BUILD / "verilator_annot"
    dat_dir.mkdir(parents=True, exist_ok=True)
    annot_dir.mkdir(parents=True, exist_ok=True)

    per_mod = {}
    dat_files = []
    for level, top, src, _ in run_route2.POS_TESTS:
        tdir = BUILD / "vbuild" / top
        vdir = tdir / "verilator"
        gen_dir = tdir / "gsim_cpp"
        fir_path = BUILD / "fir" / f"{top}.fir"
        vdir.mkdir(parents=True, exist_ok=True)

        rg = run_cmd([str(GSIM_BIN), "--dir", str(gen_dir), str(fir_path)])
        if rg.returncode != 0:
            raise RuntimeError(f"gsim failed for {top}:\n{rg.stderr}\n{rg.stdout}")

        rv = run_cmd([
            "verilator", "--cc", "--coverage-line", "--coverage-toggle",
            "--Mdir", str(vdir), "--top-module", top,
            "-Wno-lint", "-Wno-UNOPTFLAT", str(src),
        ])
        if rv.returncode != 0:
            raise RuntimeError(f"verilator --coverage failed for {top}:\n{rv.stderr}")
        rm = run_cmd(["make", "-C", str(vdir), "-f", f"V{top}.mk", "CXX=clang++-19", "-j4"])
        if rm.returncode != 0:
            raise RuntimeError(f"verilator make failed for {top}:\n{rm.stderr}")

        gsim_cpps = sorted(gen_dir.glob("*.cpp"))
        driver = ROOT / "harness" / f"test_{top}.cpp"
        exe = tdir / f"cov_{top}"
        rc = run_cmd([
            "clang++-19", "--std=c++20", "-O1", "-DVM_COVERAGE=1",
            f"-I{gen_dir}", f"-I{vdir}", f"-I{VERILATOR_INC}",
            *[str(p) for p in gsim_cpps],
            str(driver),
            str(vdir / f"V{top}__ALL.a"),
            str(VERILATOR_INC / "verilated.cpp"),
            str(VERILATOR_INC / "verilated_threads.cpp"),
            str(VERILATOR_INC / "verilated_cov.cpp"),
            "-pthread", "-o", str(exe),
        ])
        if rc.returncode != 0:
            raise RuntimeError(f"compile cov_{top} failed:\n{rc.stderr[-600:]}")

        dat_path = dat_dir / f"{top}.dat"
        env = dict(os.environ)
        env["VERILATOR_COV_OUT"] = str(dat_path)
        rr = run_cmd([str(exe)], env=env)
        if rr.returncode != 0:
            raise RuntimeError(f"cov_{top} failed:\n{rr.stderr}\n{rr.stdout}")
        dat_files.append(str(dat_path))

        # Per-module info
        mod_info = dat_dir / f"{top}.info"
        ri = run_cmd(["verilator_coverage", "--write-info", str(mod_info), str(dat_path)])
        if ri.returncode != 0:
            raise RuntimeError(f"verilator_coverage failed for {top}:\n{ri.stderr}")
        parsed = parse_info_coverage(mod_info)
        lf = sum(v["lines_found"] for v in parsed.values())
        lh = sum(v["lines_hit"] for v in parsed.values())
        # Parse toggle and branch coverage directly from SystemC::Coverage-3 .dat
        tog_tot = 0
        tog_hit = 0
        br_tot = 0
        br_hit = 0
        for ln in dat_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not ln.startswith("C '"):
                continue
            m = re.search(r"'\s+(\d+)\s*$", ln)
            if not m:
                continue
            hit = int(m.group(1)) > 0
            if "\x01page\x02v_toggle/" in ln:
                tog_tot += 1
                if hit:
                    tog_hit += 1
            elif "\x01page\x02v_branch/" in ln:
                br_tot += 1
                if hit:
                    br_hit += 1
        lpct = round(100.0 * lh / lf, 1) if lf else 100.0
        tpct = round(100.0 * tog_hit / tog_tot, 1) if tog_tot else 100.0
        bpct = round(100.0 * br_hit / br_tot, 1) if br_tot else 100.0
        print(
            f"  [verilator_cov] {level:4s} {top:15s} | "
            f"line {lh:3d}/{lf:3d} ({lpct:5.1f}%) | "
            f"toggle {tog_hit:3d}/{tog_tot:3d} ({tpct:5.1f}%) | "
            f"branch {br_hit:3d}/{br_tot:3d} ({bpct:5.1f}%)"
        )
        per_mod[top] = {
            "level": level,
            "line_hit": lh,
            "line_total": lf,
            "line_pct": lpct,
            "toggle_hit": tog_hit,
            "toggle_total": tog_tot,
            "toggle_pct": tpct,
            "branch_hit": br_hit,
            "branch_total": br_tot,
            "branch_pct": bpct,
        }

    merged_info = BUILD / "verilator.info"
    r_all = run_cmd(["verilator_coverage", "--annotate", str(annot_dir), "--write-info", str(merged_info), *dat_files])
    if r_all.returncode != 0:
        raise RuntimeError(f"merged verilator_coverage failed:\n{r_all.stderr}")
    return per_mod


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)
    py_totals = run_python_coverage()
    print("")
    v_mods = run_verilator_coverage()
    summary = {"python_coverage": py_totals, "verilator_coverage": v_mods}
    (BUILD / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nSaved coverage summary to {BUILD / 'summary.json'}")


if __name__ == "__main__":
    main()
