#!/usr/bin/env python3
"""路线二（pyslang -> FIRRTL 3.3.0 -> GSIM）全套 L0-L3 + L-Neg 验证脚本。"""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
SCRIPT = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
BUILD = ROOT / "build" / "route2_l3"
VERILATOR_INC = Path("/usr/share/verilator/include")

POS_TESTS = [
    ("L0", "Counter", ROOT / "tests/l0/counter.v", []),
    ("L1", "Alu", ROOT / "tests/l1/alu.v", ["add(", "sub(", "dshl(", "dshr(", "and(", "or(", "xor(", "mux("]),
    ("L1", "BitOps", ROOT / "tests/l1/bitops.v", ["cat(", "bits(", "mux(", "add(", "sub(", "xor("]),
    ("L2", "SyncFsm", ROOT / "tests/l2/sync_fsm.v", []),
    ("L2", "SyncRstLow", ROOT / "tests/l2/sync_rst_low.v", []),
    ("L2", "AsyncRstLow", ROOT / "tests/l2/async_rst_low.v", []),
    ("L2", "BusPack", ROOT / "tests/l2/bus_pack.v", []),
    ("L3", "HierParam", ROOT / "tests/l3/hier_param.v", ["inst ", "module LeafAlu"]),
    ("L3", "RegFile", ROOT / "tests/l3/regfile.v", ["cmem ", "read mport ", "write mport "]),
    ("L3", "SyncRam", ROOT / "tests/l3/sync_ram.v", ["cmem ", "read mport ", "write mport "]),
    ("L3b", "ByteEnSram", ROOT / "tests/l3b/byte_en_sram.v", ["cmem ", "read mport ", "write mport "]),
    ("L3b", "SharedPortSram", ROOT / "tests/l3b/shared_port_sram.v", ["cmem ", "read mport ", "write mport "]),
    ("L3b", "RegFile3R1W", ROOT / "tests/l3b/regfile_3r1w.v", ["cmem ", "read mport ", "write mport "]),
    ("L3b", "SameAddrRw", ROOT / "tests/l3b/same_addr_rw.v", ["cmem ", "read mport ", "write mport "]),
    ("L3.5", "Crc32", ROOT / "tests/l3_5/crc32.v", []),
    ("L3.5", "AesRound", ROOT / "tests/l3_5/aes_round.v", []),
    ("L3.5", "SyncFifo", ROOT / "tests/l3_5/sync_fifo.v", ["cmem ", "read mport ", "write mport "]),
    ("L3.5", "RrArbiter", ROOT / "tests/l3_5/rr_arbiter.v", ["dshl(UInt<1>(1)"]),
    ("L3SV", "SvTypesStructEnum", ROOT / "tests/l3_sv/sv_types_struct_enum.sv", []),
    ("L3SV", "SvExprControl", ROOT / "tests/l3_sv/sv_expr_control.sv", ["div(", "rem("]),
    ("L3SV", "SvUnpackedArrays", ROOT / "tests/l3_sv/sv_unpacked_arrays.sv", []),
]

NEG_TESTS = [
    ("neg_latch", "NegLatch", ROOT / "tests/l_neg/neg_latch.v", "LATCH_ERROR", "q"),
    ("neg_comb_loop", "NegCombLoop", ROOT / "tests/l_neg/neg_comb_loop.v", "COMB_LOOP_ERROR", None),
    ("neg_inout", "NegInout", ROOT / "tests/l_neg/neg_inout.v", "INOUT_ERROR", None),
    ("neg_xz", "NegXz", ROOT / "tests/l_neg/neg_xz.v", "FOUR_STATE_ERROR", None),
    ("neg_blackbox", "NegBlackbox", ROOT / "tests/l_neg/neg_blackbox.v", "BLACKBOX_ERROR", None),
    ("neg_multi_clk", "NegMultiClk", ROOT / "tests/l_neg/neg_multi_clk.v", "MULTI_CLK_ERROR", None),
    ("neg_negedge_clk", "NegNegedgeClk", ROOT / "tests/l_neg/neg_negedge_clk.v", "MULTI_CLK_ERROR", None),
    ("neg_sub_multi_clk", "NegSubMultiClk", ROOT / "tests/l_neg/neg_sub_multi_clk.v", "MULTI_CLK_ERROR", None),
    ("neg_multi_write_mem", "NegMultiWriteMem", ROOT / "tests/l_neg/neg_multi_write_mem.v", "MULTI_WRITE_MEM_ERROR", None),
    ("neg_nested_blackbox", "NegNestedBlackbox", ROOT / "tests/l_neg/neg_nested_blackbox.v", "BLACKBOX_ERROR", None),
    ("neg_inside_xz", "NegInsideXz", ROOT / "tests/l_neg/neg_inside_xz.sv", "FOUR_STATE_ERROR", None),
    ("neg_undriven", "NegUndriven", ROOT / "tests/l_neg/neg_undriven.v", "UNDRIVEN_SIGNAL_ERROR", None),
]


def run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def parse_gsim_stats(log: str, cpp_text: str, hdr_text: str) -> dict:
    stats = {
        "no_loop": log.count("NO Loop!"),
        "init_nodes": None,
        "final_nodes": None,
        "dead_removed": 0,
        "alias_removed": 0,
        "split_nodes": 0,
        "split_updated": 0,
        "pattern1": 0,
        "pattern2": 0,
        "super_final": None,
        "emit_ms": None,
        "has_subreset": "subReset" in cpp_text,
        "mem_arrays": [m for m in re.findall(r"uint\d+_t\s+\w+\[\d+\];", hdr_text) if "activeFlags" not in m],
    }
    m = re.search(r"\[removeDeadNodes\] remove \d+ deadNodes \((\d+) ->", log)
    if m:
        stats["init_nodes"] = int(m.group(1))
    for dm in re.finditer(r"\[removeDeadNodes\] remove (\d+) deadNodes", log):
        stats["dead_removed"] += int(dm.group(1))
    am = re.search(r"\[aliasAnalysis\] remove (\d+) alias", log)
    if am:
        stats["alias_removed"] = int(am.group(1))
    su = re.search(r"\[splitNode\] update (\d+) nodes", log)
    if su:
        stats["split_updated"] = int(su.group(1))
    sm = re.search(r"\[splitNode\] split (\d+) nodes", log)
    if sm:
        stats["split_nodes"] = int(sm.group(1))
    p1 = re.search(r"\[patternDetect\] find (\d+) pattern1", log)
    if p1:
        stats["pattern1"] = int(p1.group(1))
    p2 = re.search(r"\[patternDetect\] find (\d+) pattern2", log)
    if p2:
        stats["pattern2"] = int(p2.group(1))
    fm = re.search(r"\[cppEmitter\] define (\d+) nodes (\d+) superNodes", log)
    if fm:
        stats["final_nodes"] = int(fm.group(1))
        stats["super_final"] = int(fm.group(2))
    tm = re.search(r"Timer\.main\(\)\.total = (\d+) ms", log)
    if tm:
        stats["emit_ms"] = int(tm.group(1))
    return stats


def build_verilator_ref(top: str, src: Path, vdir: Path) -> Path:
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

    pos_results = []
    neg_results = []

    print("=== Route 2 (pyslang 12.3) Positive Tests (L0-L3.5) ===")
    for level, top, src, req_tokens in POS_TESTS:
        tdir = BUILD / top
        gen_dir = tdir / "gsim_cpp"
        vdir = tdir / "verilator"
        fir_path = tdir / f"{top}.fir"
        timing_path = tdir / "fe_timing.json"
        tdir.mkdir(parents=True, exist_ok=True)

        vlib = build_verilator_ref(top, src, vdir)

        t0 = time.perf_counter()
        rf = run_cmd([
            "python3", str(SCRIPT),
            "--input", str(src), "--top", top, "--out", str(fir_path),
            "--timing-json", str(timing_path),
        ])
        fe_ms = round((time.perf_counter() - t0) * 1000, 1)
        if rf.returncode != 0:
            print(f"  [FAIL_FE] {level} {top}: {rf.stderr.strip()}")
            pos_results.append({"level": level, "top": top, "status": "FAIL_FE", "err": rf.stderr.strip()})
            continue

        fe_timing = json.loads(timing_path.read_text(encoding="utf-8")) if timing_path.exists() else {}
        fe_import_ms = fe_timing.get("import_pyslang_ms")
        fe_parse_ms = fe_timing.get("parse_ms")
        fe_lower_ms = fe_timing.get("lower_ms")
        fe_pure_ms = fe_timing.get("pure_ms")

        fir_text = fir_path.read_text(encoding="utf-8")
        fir_lines = len(fir_text.splitlines())
        missing = [tok for tok in req_tokens if tok not in fir_text]

        rg = run_cmd([str(GSIM_BIN), "--dir", str(gen_dir), str(fir_path)])
        gsim_log = rg.stdout + "\n" + rg.stderr
        (tdir / "gsim.log").write_text(gsim_log, encoding="utf-8")
        if rg.returncode != 0:
            print(f"  [FAIL_GSIM] {level} {top}: rc={rg.returncode}\n{gsim_log[-400:]}")
            pos_results.append({"level": level, "top": top, "status": "FAIL_GSIM", "err": gsim_log[-400:]})
            continue

        gsim_cpps = sorted(gen_dir.glob("*.cpp"))
        gsim_hdrs = sorted(gen_dir.glob("*.h"))
        cpp_text = "\n".join(p.read_text(encoding="utf-8") for p in gsim_cpps)
        hdr_text = "\n".join(p.read_text(encoding="utf-8") for p in gsim_hdrs)
        stats = parse_gsim_stats(gsim_log, cpp_text, hdr_text)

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
            print(f"  [FAIL_COMPILE] {level} {top}:\n{rc_c.stderr[-600:]}")
            pos_results.append({"level": level, "top": top, "status": "FAIL_COMPILE", "err": rc_c.stderr[-400:]})
            continue

        rc_r = run_cmd([str(exe)])
        run_out = (rc_r.stdout + rc_r.stderr).strip()
        ok = (rc_r.returncode == 0) and not missing and stats["no_loop"] >= 2
        status = "PASS" if ok else (f"FAIL_TOK({','.join(missing)})" if missing else ("FAIL_DIFF" if rc_r.returncode != 0 else "FAIL_LOOP"))
        mem_info = f" mem={stats['mem_arrays']}" if stats["mem_arrays"] else ""
        print(
            f"  [{status}] {level:4s} {top:14s} | fir={fir_lines:5d}L | "
            f"IR {stats['init_nodes']}->{stats['final_nodes']} "
            f"(dead-{stats['dead_removed']} alias-{stats['alias_removed']} split+{stats['split_nodes']} p1={stats['pattern1']} p2={stats['pattern2']}) | "
            f"subRst={int(stats['has_subreset'])}{mem_info} | gsim={stats['emit_ms']}ms "
            f"fe={fe_ms}ms (imp={fe_import_ms} parse={fe_parse_ms} low={fe_lower_ms} pure={fe_pure_ms}) | {run_out}"
        )
        pos_results.append({
            "level": level, "top": top, "status": status, "fir_lines": fir_lines,
            "fe_ms": fe_ms, "fe_import_ms": fe_import_ms, "fe_parse_ms": fe_parse_ms,
            "fe_lower_ms": fe_lower_ms, "fe_pure_ms": fe_pure_ms,
            "missing": missing, "run_out": run_out, **stats,
        })

    print("\n=== Route 2 (pyslang 12.3) Negative Tests (L-Neg) ===")
    for name, top, src, expect_tag, expect_substr in NEG_TESTS:
        out_fir = BUILD / f"{name}.fir"
        r = run_cmd(["python3", str(SCRIPT), "--input", str(src), "--top", top, "--out", str(out_fir)])
        msg = (r.stderr + "\n" + r.stdout).strip().splitlines()
        first_line = msg[0] if msg else ""
        ok = (r.returncode != 0) and (expect_tag in r.stderr) and (expect_substr is None or expect_substr in r.stderr)
        status = "PASS" if ok else "FAIL"
        print(f"  [{status}] {name:18s} | rc={r.returncode} | {first_line}")
        neg_results.append({
            "name": name, "top": top, "status": status, "rc": r.returncode,
            "expect_tag": expect_tag, "msg": first_line,
        })

    (BUILD / "results.json").write_text(json.dumps({"positive": pos_results, "negative": neg_results}, indent=2), encoding="utf-8")
    pp = sum(1 for r in pos_results if r["status"] == "PASS")
    np = sum(1 for r in neg_results if r["status"] == "PASS")
    print(f"\n=== SUMMARY: Positive {pp}/{len(pos_results)} PASS | Negative {np}/{len(neg_results)} PASS ===")
    if pp != len(pos_results) or np != len(neg_results):
        sys.exit(1)


if __name__ == "__main__":
    main()
