#!/usr/bin/env python3
"""Compile ServSoc (unmodified serv_synth_wrapper WITH_CSR=0) and run rv32ui-p-* tests + -O3 throughput benchmark."""

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
SERV_RTL = ROOT / "ext_tests" / "serv" / "rtl"
RISCV_TESTS = ROOT / "ext_tests" / "riscv-tests" / "isa"
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
V2FIR = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
VERILATOR_INC = Path("/usr/share/verilator/include")
BUILD = ROOT / "build" / "l4" / "serv_soc"

SERV_MODULES = [
    "synth_wrapper", "top", "rf_ram_if", "state", "decode", "immdec",
    "ctrl", "alu", "bufreg", "bufreg2", "mem_if", "rf_if",
]

# Skip tests requiring CSR/trap/Zifencei/memory-ordering/misaligned-exception support (WITH_CSR=0)
SKIP_TESTS = {
    "fence": "requires fence ordering/CSR semantics (skipped in minimal 2-state SoC)",
    "fence_i": "requires Zifencei self-modifying code flush semantics",
    "ma_data": "requires misaligned load/store trap CSR (WITH_CSR=0)",
    "ld_st": "RV64/CSR-adjacent or large load-store sequence; verify skip below",
    "st_ld": "RV64/CSR-adjacent or large load-store sequence; verify skip below",
}

ALL_RV32UI = [
    "simple",
    "add", "addi",
    "and", "andi",
    "auipc",
    "beq", "bge", "bgeu", "blt", "bltu", "bne",
    "jal", "jalr",
    "lb", "lbu", "lh", "lhu", "lw",
    "lui",
    "or", "ori",
    "sb", "sh", "sw",
    "sll", "slli",
    "slt", "slti", "sltiu", "sltu",
    "sra", "srai",
    "srl", "srli",
    "sub",
    "xor", "xori",
    "fence", "fence_i", "ma_data", "ld_st", "st_ld",
]


def run_cmd(cmd: list[str], cwd: Path | None = None, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)


def build_simulators() -> tuple[Path, Path, Path, dict]:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    BUILD.mkdir(parents=True, exist_ok=True)
    gen_dir = BUILD / "gsim_cpp"
    vdir = BUILD / "verilator"
    bins_dir = BUILD / "bins"
    bins_dir.mkdir(parents=True, exist_ok=True)

    serv_files = [str(SERV_RTL / f"serv_{m}.v") for m in SERV_MODULES]
    all_v = serv_files + [str(ROOT / "tests" / "l4" / "serv_soc_top.v")]
    fir_path = BUILD / "ServSoc.fir"
    timing_path = BUILD / "fe_timing.json"

    t0 = time.perf_counter()
    rf = run_cmd(["python3", str(V2FIR), "--input", *all_v, "--top", "ServSoc", "--out", str(fir_path), "--timing-json", str(timing_path)])
    fe_wall_ms = round((time.perf_counter() - t0) * 1000, 1)
    if rf.returncode != 0:
        raise RuntimeError(f"v2fir failed:\n{rf.stderr}\n{rf.stdout}")
    timing = json.loads(timing_path.read_text(encoding="utf-8"))
    fir_lines = len(fir_path.read_text(encoding="utf-8").splitlines())

    rg = run_cmd([str(GSIM_BIN), "--dir", str(gen_dir), str(fir_path)])
    glog = rg.stdout + "\n" + rg.stderr
    (BUILD / "gsim.log").write_text(glog, encoding="utf-8")
    if rg.returncode != 0 or glog.count("NO Loop!") < 2:
        raise RuntimeError(f"gsim failed (NO Loop={glog.count('NO Loop!')}):\n{glog[-800:]}")

    rv = run_cmd(["verilator", "--cc", "--Mdir", str(vdir), "--top-module", "ServSoc", "-Wno-lint", "-Wno-UNOPTFLAT", *all_v])
    if rv.returncode != 0:
        raise RuntimeError(f"verilator --cc failed:\n{rv.stderr}\n{rv.stdout}")
    # Build Verilator ref with -O3 for fair throughput comparison
    rm = run_cmd(["make", "-C", str(vdir), "-f", "VServSoc.mk", "CXX=clang++-19", "OPT_FAST=-O3", "-j4"])
    if rm.returncode != 0:
        raise RuntimeError(f"verilator make failed:\n{rm.stderr}\n{rm.stdout}")
    vlib = vdir / "VServSoc__ALL.a"

    gsim_cpps = [str(p) for p in sorted(gen_dir.glob("*.cpp"))]
    driver = str(ROOT / "harness" / "test_ServSoc.cpp")

    diff_exe = BUILD / "diff_ServSoc"
    rc1 = run_cmd([
        "clang++-19", "--std=c++20", "-O2",
        f"-I{gen_dir}", f"-I{vdir}", f"-I{VERILATOR_INC}",
        *gsim_cpps, driver, str(vlib),
        str(VERILATOR_INC / "verilated.cpp"),
        str(VERILATOR_INC / "verilated_threads.cpp"),
        "-pthread", "-o", str(diff_exe),
    ])
    if rc1.returncode != 0:
        raise RuntimeError(f"diff compile failed:\n{rc1.stderr[-800:]}")

    bench_gsim = BUILD / "bench_gsim"
    rc2 = run_cmd([
        "clang++-19", "--std=c++20", "-O3", "-DBENCH_GSIM_ONLY",
        f"-I{gen_dir}", *gsim_cpps, driver, "-o", str(bench_gsim),
    ])
    if rc2.returncode != 0:
        raise RuntimeError(f"bench_gsim compile failed:\n{rc2.stderr[-800:]}")

    bench_ver = BUILD / "bench_verilator"
    rc3 = run_cmd([
        "clang++-19", "--std=c++20", "-O3", "-DBENCH_VERILATOR_ONLY",
        f"-I{vdir}", f"-I{VERILATOR_INC}", driver, str(vlib),
        str(VERILATOR_INC / "verilated.cpp"),
        str(VERILATOR_INC / "verilated_threads.cpp"),
        "-pthread", "-o", str(bench_ver),
    ])
    if rc3.returncode != 0:
        raise RuntimeError(f"bench_verilator compile failed:\n{rc3.stderr[-800:]}")

    m_nodes = re.search(r"\[cppEmitter\] define (\d+) nodes (\d+) superNodes", glog)
    m_init = re.search(r"\[removeDeadNodes\] remove \d+ deadNodes \((\d+) ->", glog)
    m_alias = re.search(r"\[aliasAnalysis\] remove (\d+) alias", glog)
    m_dead = sum(int(x) for x in re.findall(r"\[removeDeadNodes\] remove (\d+) deadNodes", glog))
    m_tm = re.search(r"Timer\.main\(\)\.total = (\d+) ms", glog)

    build_info = {
        "fir_lines": fir_lines,
        "fe_wall_ms": fe_wall_ms,
        "fe_timing": timing,
        "no_loop": glog.count("NO Loop!"),
        "init_nodes": int(m_init.group(1)) if m_init else None,
        "final_nodes": int(m_nodes.group(1)) if m_nodes else None,
        "super_nodes": int(m_nodes.group(2)) if m_nodes else None,
        "dead_removed": m_dead,
        "alias_removed": int(m_alias.group(1)) if m_alias else 0,
        "gsim_emit_ms": int(m_tm.group(1)) if m_tm else None,
    }
    return diff_exe, bench_gsim, bench_ver, build_info


def compile_rv_test(name: str, bins_dir: Path) -> Path:
    src = RISCV_TESTS / "rv32ui" / f"{name}.S"
    elf = bins_dir / f"rv32ui-p-{name}.elf"
    bin_path = bins_dir / f"rv32ui-p-{name}.bin"
    rc = run_cmd([
        "riscv64-unknown-elf-gcc",
        "-march=rv32i", "-mabi=ilp32",
        "-nostdlib", "-nostartfiles", "-static",
        "-I", str(ROOT / "tests" / "l4"),
        "-I", str(RISCV_TESTS / "macros" / "scalar"),
        "-I", str(RISCV_TESTS / "rv32ui"),
        "-T", str(ROOT / "tests" / "l4" / "link.ld"),
        str(src), "-o", str(elf),
    ])
    if rc.returncode != 0:
        raise RuntimeError(f"gcc failed for {name}:\n{rc.stderr}")
    ro = run_cmd(["riscv64-unknown-elf-objcopy", "-O", "binary", str(elf), str(bin_path)])
    if ro.returncode != 0:
        raise RuntimeError(f"objcopy failed for {name}:\n{ro.stderr}")
    return bin_path


def parse_kv(text: str) -> dict:
    out = {}
    for m in re.finditer(r"(\w+)=([0-9.]+)", text):
        v = m.group(2)
        out[m.group(1)] = float(v) if "." in v else int(v)
    return out


def main() -> None:
    diff_exe, bench_gsim, bench_ver, build_info = build_simulators()
    bins_dir = BUILD / "bins"
    print("=== ServSoc Build Summary ===")
    print(json.dumps(build_info, indent=2))

    # Only skip fence/fence_i/ma_data upfront; actually attempt ld_st/st_ld to check if they run cleanly on CSR-less RV32I!
    hard_skip = {
        "fence": "requires fence ordering semantics",
        "fence_i": "requires Zifencei instruction-fetch flush",
        "ma_data": "requires misaligned load/store trap CSR (WITH_CSR=0)",
    }

    results = []
    pass_bins = []
    print("\n=== Running rv32ui-p-* Differential Tests (ServSoc GSIM vs Verilator) ===")
    for name in ALL_RV32UI:
        if name in hard_skip:
            print(f"  [SKIP] rv32ui-p-{name:8s} | {hard_skip[name]}")
            results.append({"test": f"rv32ui-p-{name}", "status": "SKIP", "reason": hard_skip[name]})
            continue
        try:
            bin_path = compile_rv_test(name, bins_dir)
        except Exception as e:
            print(f"  [FAIL_CC] rv32ui-p-{name:8s} | {str(e).splitlines()[0]}")
            results.append({"test": f"rv32ui-p-{name}", "status": "FAIL_CC", "reason": str(e)[:400]})
            continue
        rr = run_cmd([str(diff_exe), str(bin_path), "--max-cycles", "250000"])
        out = (rr.stdout + " " + rr.stderr).strip()
        if rr.returncode == 0:
            kv = parse_kv(out)
            print(f"  [PASS] rv32ui-p-{name:8s} | cycles={kv.get('cycles')} words={kv.get('words')} mismatches=0")
            results.append({"test": f"rv32ui-p-{name}", "status": "PASS", **kv})
            pass_bins.append((name, bin_path, kv.get("cycles", 0)))
        else:
            print(f"  [FAIL] rv32ui-p-{name:8s} | rc={rr.returncode} | {out}")
            results.append({"test": f"rv32ui-p-{name}", "status": "FAIL", "rc": rr.returncode, "output": out[:400]})

    # -O3 standalone throughput comparison on representative long-running test (fallback to longest passing)
    bench_summary = []
    if pass_bins:
        pass_bins_sorted = sorted(pass_bins, key=lambda x: x[2], reverse=True)
        chosen = []
        for nm in ("add", "sll", "lw", pass_bins_sorted[0][0]):
            for item in pass_bins:
                if item[0] == nm and item not in chosen:
                    chosen.append(item)
                    break
        print("\n=== -O3 Standalone Throughput Benchmark (GSIM vs Verilator) ===")
        for name, bin_path, cyc in chosen:
            reps = max(1, min(100, int(1500000 / max(cyc, 1000))))
            rg = run_cmd([str(bench_gsim), str(bin_path), "--max-cycles", "250000", "--reps", str(reps)], timeout=180)
            rv = run_cmd([str(bench_ver), str(bin_path), "--max-cycles", "250000", "--reps", str(reps)], timeout=180)
            gk = parse_kv(rg.stdout)
            vk = parse_kv(rv.stdout)
            ratio = round(gk["khz"] / vk["khz"], 2) if gk.get("khz") and vk.get("khz") else None
            print(f"  rv32ui-p-{name:6s} reps={reps:3d} | GSIM={gk.get('khz')} KHz ({gk.get('ms')} ms) | Verilator={vk.get('khz')} KHz ({vk.get('ms')} ms) | ratio={ratio}x")
            bench_summary.append({"test": f"rv32ui-p-{name}", "reps": reps, "gsim": gk, "verilator": vk, "gsim_over_verilator": ratio})

    passed = sum(1 for r in results if r["status"] == "PASS")
    skipped = sum(1 for r in results if r["status"] == "SKIP")
    failed = sum(1 for r in results if r["status"] not in ("PASS", "SKIP"))
    print(f"\n=== RV32UI SUMMARY: PASS={passed} SKIP={skipped} FAIL={failed} TOTAL={len(results)} ===")

    out_json = ROOT / "build" / "l4" / "riscv_results.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps({
        "build": build_info,
        "summary": {"pass": passed, "skip": skipped, "fail": failed, "total": len(results)},
        "tests": results,
        "bench_o3": bench_summary,
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
