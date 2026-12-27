#!/usr/bin/env python3
"""Scan lowRISC Ibex modules through v2fir_pyslang.py in strict vs --x-assign=0 modes."""

import json
import subprocess
import time
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
IBEX_DIR = ROOT / "ext_tests" / "ibex"
IBEX_RTL = IBEX_DIR / "rtl"
PRIM_RTL = IBEX_DIR / "vendor" / "lowrisc_ip" / "ip" / "prim" / "rtl"
PRIM_GEN = IBEX_DIR / "vendor" / "lowrisc_ip" / "ip" / "prim_generic" / "rtl"
DV_UTILS = IBEX_DIR / "vendor" / "lowrisc_ip" / "dv" / "sv" / "dv_utils"
V2FIR = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
OUT_DIR = ROOT / "build" / "l4b"

IBEX_FILES = [
    IBEX_RTL / "ibex_pkg.sv",
    IBEX_RTL / "ibex_cheriot_pkg.sv",
    PRIM_RTL / "prim_secded_pkg.sv",
    PRIM_GEN / "prim_buf.sv",
    IBEX_RTL / "ibex_alu.sv",
    IBEX_RTL / "ibex_compressed_decoder.sv",
    IBEX_RTL / "ibex_controller.sv",
    IBEX_RTL / "ibex_counter.sv",
    IBEX_RTL / "ibex_csr.sv",
    IBEX_RTL / "ibex_cs_registers.sv",
    IBEX_RTL / "ibex_decoder.sv",
    IBEX_RTL / "ibex_ex_block.sv",
    IBEX_RTL / "ibex_id_stage.sv",
    IBEX_RTL / "ibex_if_stage.sv",
    IBEX_RTL / "ibex_load_store_unit.sv",
    IBEX_RTL / "ibex_multdiv_slow.sv",
    IBEX_RTL / "ibex_multdiv_fast.sv",
    IBEX_RTL / "ibex_prefetch_buffer.sv",
    IBEX_RTL / "ibex_fetch_fifo.sv",
    IBEX_RTL / "ibex_wb_stage.sv",
    IBEX_RTL / "ibex_pmp.sv",
    IBEX_RTL / "ibex_cheriot_ex.sv",
    IBEX_RTL / "ibex_register_file_ff.sv",
    IBEX_RTL / "ibex_core.sv",
]

TARGETS = [
    ("ibex_alu", []),
    ("ibex_decoder", []),
    ("ibex_register_file_ff", []),
    ("ibex_controller", []),
    ("ibex_id_stage", []),
    ("ibex_core", [
        "-P", "ibex_core.PMPEnable=0",
        "-P", "ibex_core.RV32E=0",
        "-P", "ibex_core.RV32M=ibex_pkg::RV32MSlow",
        "-P", "ibex_core.RV32B=ibex_pkg::RV32BNone",
        "-P", "ibex_core.RV32ZC=ibex_pkg::RV32Zca",
        "-P", "ibex_core.BranchTargetALU=0",
        "-P", "ibex_core.WritebackStage=0",
        "-P", "ibex_core.ICache=0",
        "-P", "ibex_core.BranchPredictor=0",
        "-P", "ibex_core.DbgTriggerEn=0",
        "-P", "ibex_core.SecureIbex=0",
        "-P", "ibex_core.DummyInstructions=0",
        "-P", "ibex_core.RegFileECC=0",
        "-P", "ibex_core.MemECC=0",
    ]),
    ("ibex_core_no_m", [
        "-P", "ibex_core.PMPEnable=0",
        "-P", "ibex_core.RV32E=0",
        "-P", "ibex_core.RV32M=ibex_pkg::RV32MNone",
        "-P", "ibex_core.RV32B=ibex_pkg::RV32BNone",
        "-P", "ibex_core.RV32ZC=ibex_pkg::RV32Zca",
        "-P", "ibex_core.BranchTargetALU=0",
        "-P", "ibex_core.WritebackStage=0",
        "-P", "ibex_core.ICache=0",
        "-P", "ibex_core.BranchPredictor=0",
        "-P", "ibex_core.DbgTriggerEn=0",
        "-P", "ibex_core.SecureIbex=0",
        "-P", "ibex_core.DummyInstructions=0",
        "-P", "ibex_core.RegFileECC=0",
        "-P", "ibex_core.MemECC=0",
    ]),
]


def run_one(top: str, extra_args: list[str], x_assign: str) -> dict:
    real_top = "ibex_core" if top == "ibex_core_no_m" else top
    fir_path = OUT_DIR / f"{top}_{x_assign}.fir"
    timing_path = OUT_DIR / f"{top}_{x_assign}.timing.json"
    gsim_dir = OUT_DIR / f"{top}_{x_assign}_gsim"
    cmd = [
        "python3", str(V2FIR),
        "--input", *[str(p) for p in IBEX_FILES],
        "--top", real_top,
        "--out", str(fir_path),
        "-I", str(PRIM_RTL),
        "-I", str(DV_UTILS),
        "-D", "SYNTHESIS",
        "--x-assign", x_assign,
        "--timing-json", str(timing_path),
        *extra_args,
    ]
    t0 = time.perf_counter()
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    if r.returncode != 0:
        err_lines = [ln.strip() for ln in (r.stderr + "\n" + r.stdout).splitlines() if ln.strip()]
        summary = err_lines[-1] if (err_lines and err_lines[0].startswith("Traceback")) else (err_lines[0] if err_lines else "unknown")
        return {
            "top": top, "x_assign": x_assign, "status": "FAIL_FE",
            "fe_ms": wall_ms, "err": summary,
            "err_tail": "\n".join(err_lines[-15:]),
        }
    timing = json.loads(timing_path.read_text(encoding="utf-8")) if timing_path.exists() else {}
    fir_lines = len(fir_path.read_text(encoding="utf-8").splitlines())
    rg = subprocess.run([str(GSIM_BIN), "--dir", str(gsim_dir), str(fir_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    glog = rg.stdout + "\n" + rg.stderr
    (OUT_DIR / f"{top}_{x_assign}.gsim.log").write_text(glog, encoding="utf-8")
    no_loop = glog.count("NO Loop!")
    if rg.returncode != 0 or no_loop < 2:
        err_lines = [ln.strip() for ln in glog.splitlines() if ln.strip()]
        return {
            "top": top, "x_assign": x_assign, "status": "FAIL_GSIM" if rg.returncode != 0 else "FAIL_LOOP",
            "fe_ms": wall_ms, "pure_ms": timing.get("pure_ms"),
            "fir_lines": fir_lines, "no_loop": no_loop,
            "err": "\n".join(err_lines[-6:]),
        }
    import re
    m_def = re.search(r"\[cppEmitter\] define (\d+) nodes (\d+) superNodes", glog)
    m_t = re.search(r"Timer\.main\(\)\.total = (\d+) ms", glog)
    return {
        "top": top, "x_assign": x_assign, "status": "PASS",
        "fe_ms": wall_ms, "parse_ms": timing.get("parse_ms"),
        "lower_ms": timing.get("lower_ms"), "pure_ms": timing.get("pure_ms"),
        "fir_lines": fir_lines, "no_loop": no_loop,
        "final_nodes": int(m_def.group(1)) if m_def else None,
        "super_nodes": int(m_def.group(2)) if m_def else None,
        "gsim_ms": int(m_t.group(1)) if m_t else None,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    for top, extra in TARGETS:
        for mode in ("error", "0"):
            res = run_one(top, extra, mode)
            results.append(res)
            if res["status"] == "PASS":
                print(
                    f"  [PASS] {top:22s} x={mode:5s} | fir={res['fir_lines']:6d}L "
                    f"| nodes={res['final_nodes']} super={res['super_nodes']} "
                    f"| pure={res['pure_ms']}ms gsim={res['gsim_ms']}ms"
                )
            else:
                print(f"  [{res['status']}] {top:22s} x={mode:5s} | {res['err']}")
    out_json = OUT_DIR / "ibex_scan.json"
    out_json.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved {out_json}")


if __name__ == "__main__":
    main()
