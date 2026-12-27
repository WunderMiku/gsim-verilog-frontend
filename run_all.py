#!/usr/bin/env python3
"""End-to-end verification matrix for Route 1 (sv2v+Yosys) and Route 2 (pyslang) on L0-L2 + L-Neg."""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
BUILD = ROOT / "build" / "matrix"
VERILATOR_INC = Path("/usr/share/verilator/include")

ROUTES = {
    "route1_yosys": ROOT / "route1_yosys" / "v2fir_yosys.py",
    "route2_pyslang": ROOT / "route2_pyslang" / "v2fir_pyslang.py",
}

POS_TESTS = [
    ("L0", "Counter", ROOT / "tests/l0/counter.v", []),
    ("L1", "Alu", ROOT / "tests/l1/alu.v", ["add(", "sub(", "dshl(", "dshr(", "and(", "or(", "xor(", "mux("]),
    ("L1", "BitOps", ROOT / "tests/l1/bitops.v", ["cat(", "bits(", "mux(", "add(", "sub(", "xor("]),
    ("L2", "SyncFsm", ROOT / "tests/l2/sync_fsm.v", []),
    ("L2", "SyncRstLow", ROOT / "tests/l2/sync_rst_low.v", []),
    ("L2", "AsyncRstLow", ROOT / "tests/l2/async_rst_low.v", []),
    ("L2", "BusPack", ROOT / "tests/l2/bus_pack.v", []),
]

NEG_TESTS = [
    ("neg_latch", "NegLatch", ROOT / "tests/l_neg/neg_latch.v", "LATCH_ERROR", "q"),
    ("neg_comb_loop", "NegCombLoop", ROOT / "tests/l_neg/neg_comb_loop.v", "COMB_LOOP_ERROR", None),
    ("neg_inout", "NegInout", ROOT / "tests/l_neg/neg_inout.v", "INOUT_ERROR", None),
    ("neg_xz", "NegXz", ROOT / "tests/l_neg/neg_xz.v", "FOUR_STATE_ERROR", None),
    ("neg_blackbox", "NegBlackbox", ROOT / "tests/l_neg/neg_blackbox.v", "BLACKBOX_ERROR", None),
    ("neg_multi_clk", "NegMultiClk", ROOT / "tests/l_neg/neg_multi_clk.v", "MULTI_CLK_ERROR", None),
    ("neg_negedge_clk", "NegNegedgeClk", ROOT / "tests/l_neg/neg_negedge_clk.v", "MULTI_CLK_ERROR", None),
]


def run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def parse_gsim_stats(log: str, cpp_text: str) -> dict:
    stats = {
        "no_loop": log.count("NO Loop!"),
        "init_nodes": None,
        "final_nodes": None,
        "dead_removed": 0,
        "alias_removed": 0,
        "split_nodes": 0,
        "super_final": None,
        "emit_ms": None,
        "has_subreset": "subReset" in cpp_text,
    }
    m = re.search(r"\[removeDeadNodes\] remove \d+ deadNodes \((\d+) ->", log)
    if m:
        stats["init_nodes"] = int(m.group(1))
    for dm in re.finditer(r"\[removeDeadNodes\] remove (\d+) deadNodes", log):
        stats["dead_removed"] += int(dm.group(1))
    am = re.search(r"\[aliasAnalysis\] remove (\d+) alias", log)
    if am:
        stats["alias_removed"] = int(am.group(1))
    sm = re.search(r"\[splitNode\] split (\d+) nodes", log)
    if sm:
        stats["split_nodes"] = int(sm.group(1))
    fm = re.search(r"\[cppEmitter\] define (\d+) nodes (\d+) superNodes", log)
    if fm:
        stats["final_nodes"] = int(fm.group(1))
        stats["super_final"] = int(fm.group(2))
    tm = re.search(r"Timer\.main\(\)\.total = (\d+) ms", log)
    if tm:
        stats["emit_ms"] = int(tm.group(1))
    return stats


def build_verilator_ref(top: str, src: Path, vdir: Path) -> Path:
    if vdir.exists():
        shutil.rmtree(vdir)
    vdir.mkdir(parents=True, exist_ok=True)
    r = run_cmd([
        "verilator", "--cc", "--Mdir", str(vdir), "--top-module", top,
        "-Wno-lint", "-Wno-UNOPTFLAT", str(src),
    ])
    if r.returncode != 0:
        raise RuntimeError(f"verilator --cc failed for {top}:\n{r.stderr}\n{r.stdout}")
    r2 = run_cmd(["make", "-C", str(vdir), "-f", f"V{top}.mk", "CXX=clang++-19", "-j4"])
    if r2.returncode != 0:
        raise RuntimeError(f"verilator make failed for {top}:\n{r2.stderr}\n{r2.stdout}")
    return vdir / f"V{top}__ALL.a"


def main() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)

    # Pre-build Verilator reference libraries once per top module
    vrefs: dict[str, tuple[Path, Path]] = {}
    print("=== Building Verilator Reference Models ===")
    for _, top, src, _ in POS_TESTS:
        vdir = BUILD / "verilator" / top
        lib = build_verilator_ref(top, src, vdir)
        vrefs[top] = (vdir, lib)
        print(f"  [OK] V{top} -> {lib.name}")

    pos_results = []
    neg_results = []

    print("\n=== Positive Tests (L0-L2) ===")
    for route_name, script in ROUTES.items():
        print(f"\n--- {route_name} ---")
        for level, top, src, req_ops in POS_TESTS:
            tdir = BUILD / route_name / top
            gen_dir = tdir / "gsim_cpp"
            fir_path = tdir / f"{top}.fir"
            tdir.mkdir(parents=True, exist_ok=True)

            t0 = time.perf_counter()
            rf = run_cmd(["python3", str(script), "--input", str(src), "--top", top, "--out", str(fir_path)])
            fe_ms = round((time.perf_counter() - t0) * 1000, 1)
            if rf.returncode != 0:
                print(f"  [FAIL] {level} {top}: frontend failed: {rf.stderr.strip()}")
                pos_results.append({"route": route_name, "level": level, "top": top, "status": "FAIL_FRONTEND", "err": rf.stderr.strip()})
                continue

            fir_text = fir_path.read_text(encoding="utf-8")
            fir_lines = len(fir_text.splitlines())
            missing_ops = [op for op in req_ops if op not in fir_text]
            word_level_ok = (len(missing_ops) == 0)

            rg = run_cmd([str(GSIM_BIN), "--dir", str(gen_dir), str(fir_path)])
            gsim_log = rg.stdout + "\n" + rg.stderr
            (tdir / "gsim.log").write_text(gsim_log, encoding="utf-8")
            if rg.returncode != 0:
                print(f"  [FAIL] {level} {top}: gsim failed (rc={rg.returncode})")
                pos_results.append({"route": route_name, "level": level, "top": top, "status": "FAIL_GSIM", "err": gsim_log[-400:]})
                continue

            gsim_cpps = sorted(gen_dir.glob("*.cpp"))
            cpp_text = "\n".join(p.read_text(encoding="utf-8") for p in gsim_cpps)
            stats = parse_gsim_stats(gsim_log, cpp_text)

            # Compile and run difftest with ASan + UBSan
            vdir, vlib = vrefs[top]
            driver = ROOT / "harness" / f"test_{top}.cpp"
            exe = tdir / f"diff_{top}"
            compile_cmd = [
                "clang++-19", "--std=c++20", "-O1",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                f"-I{gen_dir}", f"-I{vdir}", f"-I{VERILATOR_INC}",
                *[str(p) for p in gsim_cpps],
                str(driver),
                str(vlib),
                str(VERILATOR_INC / "verilated.cpp"),
                str(VERILATOR_INC / "verilated_threads.cpp"),
                "-pthread", "-o", str(exe),
            ]
            rc_c = run_cmd(compile_cmd)
            if rc_c.returncode != 0:
                print(f"  [FAIL] {level} {top}: compile failed:\n{rc_c.stderr[-600:]}")
                pos_results.append({"route": route_name, "level": level, "top": top, "status": "FAIL_COMPILE", "err": rc_c.stderr[-400:]})
                continue

            rc_r = run_cmd([str(exe)])
            run_out = (rc_r.stdout + rc_r.stderr).strip()
            ok = (rc_r.returncode == 0) and word_level_ok and stats["no_loop"] >= 2
            status = "PASS" if ok else "FAIL"
            if not word_level_ok:
                status = f"FAIL_OPS({','.join(missing_ops)})"
            elif rc_r.returncode != 0:
                status = "FAIL_DIFF"
            elif stats["no_loop"] < 2:
                status = "FAIL_LOOP"

            rec = {
                "route": route_name, "level": level, "top": top, "status": status,
                "fe_ms": fe_ms, "fir_lines": fir_lines, "word_level_ok": word_level_ok,
                "missing_ops": missing_ops, "run_out": run_out, **stats,
            }
            pos_results.append(rec)
            print(
                f"  [{status}] {level} {top:12s} | fir={fir_lines:3d}L | "
                f"IR {stats['init_nodes']}->{stats['final_nodes']} "
                f"(dead-{stats['dead_removed']} alias-{stats['alias_removed']} split+{stats['split_nodes']}) | "
                f"subRst={int(stats['has_subreset'])} | gsim={stats['emit_ms']}ms fe={fe_ms}ms | {run_out}"
            )

    print("\n=== Negative Tests (L-Neg) ===")
    for route_name, script in ROUTES.items():
        print(f"\n--- {route_name} ---")
        for name, top, src, expect_tag, expect_substr in NEG_TESTS:
            out_fir = BUILD / route_name / f"{name}.fir"
            r = run_cmd(["python3", str(script), "--input", str(src), "--top", top, "--out", str(out_fir)])
            msg = (r.stderr + "\n" + r.stdout).strip().splitlines()
            first_line = msg[0] if msg else ""
            ok = (r.returncode != 0) and (expect_tag in r.stderr) and (expect_substr is None or expect_substr in r.stderr)
            status = "PASS" if ok else "FAIL"
            neg_results.append({
                "route": route_name, "name": name, "top": top, "status": status,
                "rc": r.returncode, "expect_tag": expect_tag, "expect_substr": expect_substr,
                "msg": first_line,
            })
            print(f"  [{status}] {name:16s} | rc={r.returncode} | {first_line}")

    summary = {"positive": pos_results, "negative": neg_results}
    (BUILD / "results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    pos_pass = sum(1 for r in pos_results if r["status"] == "PASS")
    neg_pass = sum(1 for r in neg_results if r["status"] == "PASS")
    print(f"\n=== SUMMARY: Positive {pos_pass}/{len(pos_results)} PASS | Negative {neg_pass}/{len(neg_results)} PASS ===")
    if pos_pass != len(pos_results) or neg_pass != len(neg_results):
        sys.exit(1)


if __name__ == "__main__":
    main()
