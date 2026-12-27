#!/usr/bin/env python3
"""Scan L4 CPU candidates (serv_rf_top, serv_synth_wrapper, picorv32) without bypassing 4-state gates."""

import glob
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
V2FIR = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
OUT_DIR = ROOT / "build" / "l4" / "scan"


def scan_target(name: str, top: str, files: list[str], extra_args: list[str]) -> dict:
    tdir = OUT_DIR / name
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir(parents=True, exist_ok=True)
    fir = tdir / f"{top}.fir"
    tjson = tdir / "timing.json"
    cpp = tdir / "gsim_cpp"

    cmd = ["python3", str(V2FIR), "--input", *files, "--top", top, "--out", str(fir), "--timing-json", str(tjson), *extra_args]
    r1 = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    entry = {"name": name, "top": top, "files_count": len(files), "extra_args": extra_args}
    if r1.returncode != 0:
        err = (r1.stderr + "\n" + r1.stdout).strip()
        entry.update(status="FAIL_FE", error=err.splitlines()[0] if err else f"rc={r1.returncode}", full_error=err[:1000])
        return entry

    timing = json.loads(tjson.read_text(encoding="utf-8")) if tjson.exists() else {}
    fir_lines = len(fir.read_text(encoding="utf-8").splitlines())
    r2 = subprocess.run([str(GSIM_BIN), "--dir", str(cpp), str(fir)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    glog = r2.stdout + "\n" + r2.stderr
    (tdir / "gsim.log").write_text(glog, encoding="utf-8")
    if r2.returncode != 0 or glog.count("NO Loop!") < 2:
        entry.update(status="FAIL_GSIM", fir_lines=fir_lines, timing=timing, no_loop=glog.count("NO Loop!"), error=glog[-600:])
        return entry

    cpps = sorted(cpp.glob("*.cpp"))
    r3 = subprocess.run(["clang++-19", "--std=c++20", "-fsyntax-only", f"-I{cpp}", *[str(p) for p in cpps]], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
    if r3.returncode != 0:
        entry.update(status="FAIL_CC", fir_lines=fir_lines, timing=timing, error=r3.stderr[-600:])
        return entry

    import re
    m = re.search(r"\[cppEmitter\] define (\d+) nodes (\d+) superNodes", glog)
    entry.update(
        status="PASS",
        fir_lines=fir_lines,
        timing=timing,
        no_loop=glog.count("NO Loop!"),
        final_nodes=int(m.group(1)) if m else None,
        super_nodes=int(m.group(2)) if m else None,
    )
    return entry


def main() -> None:
    serv_rtl = ROOT / "ext_tests" / "serv" / "rtl"
    serv_rf_files = sorted(str(p) for p in serv_rtl.glob("serv_*.v") if p.name != "serv_synth_wrapper.v")
    serv_wrap_files = [
        str(serv_rtl / f"serv_{n}.v")
        for n in ("synth_wrapper", "top", "rf_ram_if", "state", "decode", "immdec", "ctrl", "alu", "bufreg", "bufreg2", "mem_if", "rf_if")
    ]
    pico_files = [str(ROOT / "ext_tests" / "picorv32" / "picorv32.v")]

    results = [
        scan_target("serv_rf_top_default", "serv_rf_top", serv_rf_files, []),
        scan_target("serv_synth_wrapper_no_csr", "serv_synth_wrapper", serv_wrap_files, ["-P", "WITH_CSR=0"]),
        scan_target("picorv32_synthesis", "picorv32", pico_files, ["-D", "SYNTHESIS"]),
    ]

    out_path = ROOT / "build" / "l4" / "core_scan.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    for r in results:
        summary = r.get("error") or f"fir={r.get('fir_lines')}L nodes={r.get('final_nodes')} pure={r.get('timing', {}).get('pure_ms')}ms"
        print(f"[{r['status']}] {r['name']:28s} | top={r['top']} | {summary}")


if __name__ == "__main__":
    main()
