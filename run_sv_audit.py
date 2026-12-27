#!/usr/bin/env python3
"""批量审计路线二 v2fir_pyslang.py 在 sv-tests / Yosys / Verilator 可综合子集上的表现。

严格保持 /home/antigravity/gsim 与 route2_pyslang/v2fir_pyslang.py 只读不动。
输出 /home/antigravity/gsim-verilog/build/sv_audit/audit_results.json 及聚类摘要。
"""

import concurrent.futures
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path("/home/antigravity/gsim-verilog")
EXT = ROOT / "ext_tests"
V2FIR = ROOT / "route2_pyslang" / "v2fir_pyslang.py"
GSIM_BIN = Path("/home/antigravity/gsim/build/gsim/gsim")
OUT_DIR = ROOT / "build" / "sv_audit"

REJECT_TAGS = (
    "[FOUR_STATE_ERROR]",
    "[INOUT_ERROR]",
    "[LATCH_ERROR]",
    "[COMB_LOOP_ERROR]",
    "[MULTI_CLK_ERROR]",
    "[BLACKBOX_ERROR]",
)

SIM_PAT = re.compile(
    r"\b(initial|final|class|endclass|fork|join|join_any|join_none|wait|force|release|"
    r"specify|endspecify|primitive|endprimitive|program|endprogram|real|shortreal|"
    r"realtime|string|chandle|event|covergroup|property|sequence|assert\s+property|"
    r"assume\s+property|cover\s+property|expect)\b|"
    r'import\s+"DPI|'
    r"\$(display|write|finish|stop|monitor|fatal|error|warning|info|random|urandom|"
    r"urandom_range|time|stime|realtime|fopen|fclose|fdisplay|readmemh|readmemb|dumpfile|dumpvars)\b|"
    r"#\s*\d"
)

SV_CHAPTERS = [f"chapter-{i}" for i in (5, 6, 7, 9, 10, 11, 12, 13, 22, 23, 25, 26)]
SV_GENERICS = ["desc", "iface", "member", "number", "preproc", "struct", "typedef", "union"]

YOSYS_SKIP = {
    "real_cond.v", "real_rtoi.v", "realexpr.v", "specify.v",
    "string_format.v", "verilog_primitives.v", "const_branch_finish.v",
    "wandwor.v",
}

VL_BAD_STEM = re.compile(
    r"_(bad|uvm|dpi|vpi|class|rand|assert|sva|timing|delay|fork|file|pli|trace|"
    r"cov|lint|unsup|debug|dump|compiler|waiver|sarif|json_only|flag_)|"
    r"^t_(c_this|flag_|json_only_|sarif|std_waiver|waiveroutput|verilated_)",
    re.I,
)


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//.*", "", text)
    return text


def detect_sv_features(clean_src: str) -> list[str]:
    """根据源码正则自动标注涉及的 SystemVerilog 语法特性（用于矩阵聚合）。"""
    feats = []
    checks = [
        ("preproc_macro", r"`(define|ifdef|ifndef|elsif|else|endif)\b"),
        ("logic_bit_types", r"\b(logic|bit)\b"),
        ("signed_type", r"\b(signed|\$signed|\$unsigned)\b"),
        ("enum_type", r"\benum\b"),
        ("typedef_type", r"\btypedef\b"),
        ("packed_struct", r"\bstruct\s+packed\b"),
        ("unpacked_struct", r"\bstruct\b(?!\s+packed)"),
        ("union_type", r"\bunion\b"),
        ("unpacked_array", r"\b(reg|logic|wire|bit|int)\s*(\[[^\]]+\]\s*)?[A-Za-z_]\w*\s*\[[^\]]+\]"),
        ("multidim_array", r"\[[^\]]+\]\s*\[[^\]]+\]"),
        ("always_comb", r"\balways_comb\b"),
        ("always_ff", r"\balways_ff\b"),
        ("always_latch", r"\balways_latch\b"),
        ("always_star", r"\balways\s*@\s*(\(\s*\*\s*\)|\*)"),
        ("async_reset", r"\b(posedge|negedge)\s+\w+\s*(or|,)\s*(posedge|negedge)\b"),
        ("negedge_clk", r"\bnegedge\b"),
        ("blocking_nonblocking", r"<="),
        ("compound_assign", r"(\+=|-=|\*=|&=|\|=|\^=|<<=|>>=)"),
        ("inc_dec_op", r"(\+\+|--)"),
        ("case_stmt", r"\bcase\s*\("),
        ("casex_casez", r"\bcase[xz]\b"),
        ("unique_priority_case", r"\b(unique|unique0|priority)\s+(case|if)\b"),
        ("inside_op", r"\binside\b"),
        ("for_loop", r"\bfor\s*\("),
        ("foreach_loop", r"\bforeach\b"),
        ("while_repeat_loop", r"\b(while|repeat|do)\b"),
        ("genvar_generate", r"\b(genvar|generate|endgenerate)\b"),
        ("function_decl", r"\bfunction\b"),
        ("task_decl", r"\btask\b"),
        ("param_localparam", r"\b(parameter|localparam)\b"),
        ("type_param", r"\bparameter\s+type\b"),
        ("defparam", r"\bdefparam\b"),
        ("interface_modport", r"\b(interface|modport)\b"),
        ("package_import", r"\b(package|import\s+\w+::)\b"),
        ("indexed_part_select", r"\[\s*[^\]]+[\+\-]:"),
        ("dynamic_shift", r"(<<<|>>>|<<|>>)"),
        ("div_mod_pow", r"(\*\*|/(?!/)|%)"),
        ("replication_concat", r"\{\s*\d+\s*\{"),
        ("cast_op", r"\w+'\("),
        ("implicit_port_star", r"\.\*"),
        ("named_param_override", r"#\s*\("),
        ("four_state_xz", r"('([sS]?[bBoOdDhH][0-9a-fA-F_]*[xXzZ?]|[xXzZ])|===|!==)"),
        ("inout_port", r"\binout\b"),
        ("tri_pull", r"\b(tri|tri0|tri1|pullup|pulldown|bufif0|bufif1|notif0|notif1)\b"),
        ("signed_cast_width", r"\b(int|integer|shortint|longint|byte)\b"),
        ("size_bits_sysfn", r"\$(clog2|bits|size|left|right|high|low|dimensions)\b"),
        ("local_var_decl", r"\balways[_\w]*\b[\s\S]{0,80}\b(int|logic|reg)\s+\w+"),
    ]
    for name, pat in checks:
        if re.search(pat, clean_src):
            feats.append(name)
    return feats


def collect_candidates() -> tuple[list[dict], dict]:
    cands = []
    meta = {
        "sv_tests": {"total": 0, "selected_dirs": 0, "skip_should_fail": 0, "skip_multifile": 0, "skip_sim": 0, "skip_nomod": 0, "kept": 0},
        "yosys_simple": {"total": 0, "skip_nonsynth": 0, "kept": 0},
        "yosys_memories": {"total": 0, "kept": 0},
        "verilator": {"total": 0, "skip_name": 0, "skip_inc": 0, "skip_sim": 0, "skip_nomod": 0, "kept": 0},
    }

    # 1. sv-tests
    sv_all = list((EXT / "sv-tests/tests").rglob("*.sv")) + list((EXT / "sv-tests/tests").rglob("*.v"))
    meta["sv_tests"]["total"] = len(sv_all)
    sv_files = []
    for d in SV_CHAPTERS:
        p = EXT / "sv-tests/tests" / d
        if p.exists():
            sv_files.extend(sorted(p.rglob("*.sv")) + sorted(p.rglob("*.v")))
    for d in SV_GENERICS:
        p = EXT / "sv-tests/tests/generic" / d
        if p.exists():
            sv_files.extend(sorted(p.rglob("*.sv")) + sorted(p.rglob("*.v")))
    meta["sv_tests"]["selected_dirs"] = len(sv_files)
    for p in sv_files:
        txt = p.read_text(errors="ignore")
        if ":should_fail_because:" in txt:
            meta["sv_tests"]["skip_should_fail"] += 1
            continue
        m_files = re.search(r":files:\s*(.+)", txt)
        if (m_files and len(m_files.group(1).strip().split()) > 1) or "`include" in txt:
            meta["sv_tests"]["skip_multifile"] += 1
            continue
        clean = strip_comments(txt)
        if SIM_PAT.search(clean):
            meta["sv_tests"]["skip_sim"] += 1
            continue
        if not re.search(r"\bmodule\s+[A-Za-z_]", clean):
            meta["sv_tests"]["skip_nomod"] += 1
            continue
        rel = str(p.relative_to(EXT / "sv-tests"))
        m_top = re.search(r":top_module:\s*(\S+)", txt)
        hint_top = m_top.group(1) if m_top else None
        cands.append({
            "corpus": "sv-tests",
            "path": str(p),
            "rel": rel,
            "hint_top": hint_top,
            "features": detect_sv_features(clean),
            "section": str(p.relative_to(EXT / "sv-tests/tests").parts[0]),
        })
        meta["sv_tests"]["kept"] += 1

    # 2. yosys/tests/simple
    ys_s = sorted([p for p in (EXT / "yosys/tests/simple").iterdir() if p.suffix in (".v", ".sv")])
    meta["yosys_simple"]["total"] = len(ys_s)
    for p in ys_s:
        if p.name in YOSYS_SKIP:
            meta["yosys_simple"]["skip_nonsynth"] += 1
            continue
        clean = strip_comments(p.read_text(errors="ignore"))
        cands.append({
            "corpus": "yosys/simple",
            "path": str(p),
            "rel": f"tests/simple/{p.name}",
            "hint_top": None,
            "features": detect_sv_features(clean),
            "section": "yosys/simple",
        })
        meta["yosys_simple"]["kept"] += 1

    # 3. yosys/tests/memories
    ys_m = sorted([p for p in (EXT / "yosys/tests/memories").iterdir() if p.suffix in (".v", ".sv")])
    meta["yosys_memories"]["total"] = len(ys_m)
    for p in ys_m:
        clean = strip_comments(p.read_text(errors="ignore"))
        cands.append({
            "corpus": "yosys/memories",
            "path": str(p),
            "rel": f"tests/memories/{p.name}",
            "hint_top": None,
            "features": detect_sv_features(clean),
            "section": "yosys/memories",
        })
        meta["yosys_memories"]["kept"] += 1

    # 4. verilator/test_regress/t
    vl_all = sorted([p for p in (EXT / "verilator/test_regress/t").iterdir() if p.suffix in (".v", ".sv")])
    meta["verilator"]["total"] = len(vl_all)
    for p in vl_all:
        if VL_BAD_STEM.search(p.stem):
            meta["verilator"]["skip_name"] += 1
            continue
        clean = strip_comments(p.read_text(errors="ignore"))
        if "`include" in clean:
            meta["verilator"]["skip_inc"] += 1
            continue
        if SIM_PAT.search(clean):
            meta["verilator"]["skip_sim"] += 1
            continue
        if not re.search(r"\bmodule\s+[A-Za-z_]", clean):
            meta["verilator"]["skip_nomod"] += 1
            continue
        cands.append({
            "corpus": "verilator",
            "path": str(p),
            "rel": f"test_regress/t/{p.name}",
            "hint_top": None,
            "features": detect_sv_features(clean),
            "section": "verilator/t",
        })
        meta["verilator"]["kept"] += 1

    return cands, meta


def discover_top(path: str, hint_top: str | None) -> tuple[str | None, list[str], str]:
    """用 pyslang 发现顶层模块名；返回 (chosen_top, all_tops, err_msg)。"""
    import pyslang
    import pyslang.ast as ast
    import pyslang.syntax as syn

    try:
        st = syn.SyntaxTree.fromFile(path)
        comp = ast.Compilation()
        comp.addSyntaxTree(st)
        tops = [ti.name for ti in comp.getRoot().topInstances]
        err_diags = [d for d in comp.getAllDiagnostics() if d.isError()]
        err_msg = ""
        if err_diags:
            err_msg = pyslang.DiagnosticEngine.reportAll(comp.sourceManager, err_diags[:1]).strip()
        if not tops:
            return None, [], err_msg
        if hint_top and hint_top in tops:
            return hint_top, tops, err_msg
        for pref in ("top", "Top", "TOP", "uut", "dut"):
            if pref in tops:
                return pref, tops, err_msg
        return tops[0], tops, err_msg
    except Exception as exc:
        return None, [], f"{type(exc).__name__}: {exc}"


def normalize_error_sig(sub_status: str, stderr: str) -> str:
    """将报错文本归一化为便于聚类的签名。"""
    if not stderr:
        return sub_status
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    if sub_status == "TODO(CRASH)":
        last = lines[-1] if lines else "crash"
        # 找 v2fir_pyslang.py 中最后出现的行号和函数
        loc = ""
        for ln in reversed(lines):
            if "v2fir_pyslang.py" in ln:
                loc = ln.strip()
                break
        last = re.sub(r"'.*?'", "'<X>'", last)[:120]
        return f"{last} @ {loc}"
    first = lines[0] if lines else ""
    if sub_status == "REJECT":
        m = re.match(r"(\[[A-Z0-9_]+\])", first)
        tag = m.group(1) if m else "REJECT"
        if "initial block" in first:
            return "[INITIAL_BLOCK]"
        if "FOUR_STATE" in tag:
            if "casex/casez" in first:
                return "[FOUR_STATE_ERROR] casex/casez"
            if "operator" in first:
                return "[FOUR_STATE_ERROR] ===/!== operator"
            return "[FOUR_STATE_ERROR] x/z literal"
        if "MULTI_CLK" in tag:
            if "non-posedge" in first:
                return "[MULTI_CLK_ERROR] negedge/non-posedge clk"
            if "multiple clock" in first:
                return "[MULTI_CLK_ERROR] multiple clocks"
            if "without a single clock" in first:
                return "[MULTI_CLK_ERROR] memory without clock"
            if "2-event" in first:
                return "[MULTI_CLK_ERROR] 2-event always without async if"
            if "unsupported sensitivity" in first:
                return "[MULTI_CLK_ERROR] >=3 sensitivity events"
            if "invalid clock/reset" in first:
                return "[MULTI_CLK_ERROR] invalid clock/reset event list"
            if "non-signal clock" in first:
                return "[MULTI_CLK_ERROR] complex clock port expr"
            return f"{tag} other"
        if "COMB_LOOP" in tag:
            return "[COMB_LOOP_ERROR]"
        if "LATCH_ERROR" in tag:
            return "[LATCH_ERROR]"
        if "INOUT_ERROR" in tag:
            return "[INOUT_ERROR]"
        if "BLACKBOX_ERROR" in tag:
            if "no internal drivers" in first:
                return "[BLACKBOX_ERROR] empty module with outputs"
            if "undefined blackbox" in first:
                return "[BLACKBOX_ERROR] UninstantiatedDef"
            return "[BLACKBOX_ERROR] unknown module"
        return tag
    if sub_status == "TODO(UNSUPPORTED)":
        msg = re.sub(r"^\[[A-Z_]+\]\s*[^:]+:\s*", "", first)
        msg = re.sub(r"'[^']*'", "'<X>'", msg)
        msg = re.sub(r"\b\w+\[\d+:\d+\]", "<sig>[h:l]", msg)
        return msg[:140]
    if sub_status == "TODO(SLANG_DIAG)":
        msg = re.sub(r"^\[SLANG_ERROR\]\s*[^:]+:\s*", "", first)
        msg = re.sub(r"^.*?:\d+:\d+:\s*error:\s*", "slang: ", msg)
        msg = re.sub(r"'[^']*'", "'<X>'", msg)
        return msg[:140]
    if sub_status == "TODO(GSIM_IR)":
        for ln in lines:
            if any(k in ln for k in ("Assertion", "Error at line", "syntax error", "Panic", "Mysterious", "TODO", "error:")):
                s = re.sub(r"line \d+", "line <N>", ln)
                s = re.sub(r"unexpected token: '[^']*'", "unexpected token: '<T>'", s)
                s = re.sub(r"/tmp/[^\s:]+", "<tmp>", s)
                return s[:140]
        return lines[0][:140]
    return first[:140]


def run_one(item: dict) -> dict:
    res = {
        "corpus": item["corpus"],
        "section": item["section"],
        "rel": item["rel"],
        "path": item["path"],
        "features": item["features"],
    }
    top, all_tops, diag_err = discover_top(item["path"], item["hint_top"])
    res["top"] = top
    res["num_tops"] = len(all_tops)
    if top is None:
        if diag_err:
            if "unknown module" in diag_err.lower():
                res.update(status="REJECT", sub_status="REJECT", sig="[BLACKBOX_ERROR] unknown module", msg=diag_err[:240])
            else:
                res.update(status="TODO", sub_status="TODO(SLANG_DIAG)", sig=normalize_error_sig("TODO(SLANG_DIAG)", diag_err), msg=diag_err[:240])
        else:
            res.update(status="NO_TOP", sub_status="NO_TOP", sig="no_top_module", msg="no top module found")
        return res

    with tempfile.TemporaryDirectory(prefix="sv_audit_") as td:
        tdp = Path(td)
        fir = tdp / f"{top}.fir"
        gen = tdp / "gsim_cpp"

        # Stage 1: v2fir_pyslang.py
        t0 = time.perf_counter()
        try:
            r1 = subprocess.run(
                ["python3", str(V2FIR), "--input", item["path"], "--top", top, "--out", str(fir)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
            )
        except subprocess.TimeoutExpired:
            res.update(status="TODO", sub_status="TODO(TIMEOUT)", sig="frontend timeout (>15s)", msg="frontend timeout")
            return res
        res["fe_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        if r1.returncode != 0:
            err = (r1.stderr + "\n" + r1.stdout).strip()
            first = err.splitlines()[0] if err else ""
            if any(first.startswith(t) for t in REJECT_TAGS) or "initial block is unsupported" in first:
                sub = "REJECT"
                st = "REJECT"
            elif first.startswith("[UNSUPPORTED_ERROR]") or first.startswith("[MULTI_DRIVER_ERROR]"):
                sub = "TODO(UNSUPPORTED)"
                st = "TODO"
            elif first.startswith("[SLANG_ERROR]"):
                sub = "TODO(SLANG_DIAG)"
                st = "TODO"
            elif "Traceback (most recent call last):" in err:
                sub = "TODO(CRASH)"
                st = "TODO"
            else:
                sub = "TODO(UNSUPPORTED)"
                st = "TODO"
            res.update(status=st, sub_status=sub, sig=normalize_error_sig(sub, err), msg=err.splitlines()[-1][:240] if sub == "TODO(CRASH)" else first[:240], full_err=err[-600:])
            return res

        fir_text = fir.read_text(errors="ignore")
        res["fir_lines"] = len(fir_text.splitlines())

        # Stage 2: GSIM
        try:
            r2 = subprocess.run(
                [str(GSIM_BIN), "--dir", str(gen), str(fir)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
            )
        except subprocess.TimeoutExpired:
            res.update(status="TODO", sub_status="TODO(TIMEOUT)", sig="gsim timeout (>15s)", msg="gsim timeout")
            return res
        glog = r2.stdout + "\n" + r2.stderr
        cpps = sorted(gen.glob("*.cpp")) if gen.exists() else []
        if r2.returncode != 0 or glog.count("NO Loop!") < 2 or not cpps:
            res.update(
                status="TODO",
                sub_status="TODO(GSIM_IR)",
                sig=normalize_error_sig("TODO(GSIM_IR)", glog),
                msg=(glog.strip().splitlines()[-1] if glog.strip() else f"gsim rc={r2.returncode}")[:240],
                full_err=glog[-600:],
            )
            return res

        # Stage 3: clang++-19 syntax check on generated C++
        try:
            r3 = subprocess.run(
                ["clang++-19", "--std=c++20", "-fsyntax-only", f"-I{gen}", *[str(p) for p in cpps]],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
            )
        except subprocess.TimeoutExpired:
            res.update(status="TODO", sub_status="TODO(TIMEOUT)", sig="clang++ timeout (>15s)", msg="clang++ timeout")
            return res

        if r3.returncode != 0:
            cerr = (r3.stderr + "\n" + r3.stdout).strip()
            res.update(
                status="TODO",
                sub_status="TODO(GSIM_IR)",
                sig="clang++: " + normalize_error_sig("TODO(GSIM_IR)", cerr),
                msg=cerr.splitlines()[0][:240] if cerr else "clang++ error",
                full_err=cerr[-600:],
            )
            return res

        res.update(status="PASS", sub_status="PASS", sig="PASS", msg="OK")
        return res


def main() -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    cands, filter_meta = collect_candidates()
    print(f"筛选完成，待审计总数: {len(cands)}")
    print(json.dumps(filter_meta, indent=2, ensure_ascii=False))

    results = []
    t0 = time.perf_counter()
    with concurrent.futures.ProcessPoolExecutor(max_workers=4) as ex:
        for idx, res in enumerate(ex.map(run_one, cands), 1):
            results.append(res)
            if idx % 50 == 0 or idx == len(cands):
                print(f"  进度: {idx}/{len(cands)} ({time.perf_counter() - t0:.1f}s)", flush=True)

    # 聚合统计
    by_corpus = defaultdict(Counter)
    by_sub = Counter()
    todo_sigs = defaultdict(lambda: {"count": 0, "sub_status": "", "examples": []})
    reject_sigs = defaultdict(lambda: {"count": 0, "examples": []})
    feat_stats = defaultdict(lambda: {"PASS": 0, "REJECT": 0, "TODO": 0, "NO_TOP": 0, "examples_pass": [], "examples_todo": [], "examples_reject": []})

    for r in results:
        by_corpus[r["corpus"]][r["status"]] += 1
        by_sub[r["sub_status"]] += 1
        if r["status"] == "TODO":
            e = todo_sigs[r["sig"]]
            e["count"] += 1
            e["sub_status"] = r["sub_status"]
            if len(e["examples"]) < 4:
                e["examples"].append(f"{r['corpus']}:{r['rel']}")
        elif r["status"] == "REJECT":
            e = reject_sigs[r["sig"]]
            e["count"] += 1
            if len(e["examples"]) < 3:
                e["examples"].append(f"{r['corpus']}:{r['rel']}")
        for f in r["features"]:
            fs = feat_stats[f]
            fs[r["status"]] += 1
            if r["status"] == "PASS" and len(fs["examples_pass"]) < 2:
                fs["examples_pass"].append(f"{r['corpus']}:{r['rel']}")
            elif r["status"] == "TODO" and len(fs["examples_todo"]) < 2:
                fs["examples_todo"].append(f"{r['corpus']}:{r['rel']}")
            elif r["status"] == "REJECT" and len(fs["examples_reject"]) < 2:
                fs["examples_reject"].append(f"{r['corpus']}:{r['rel']}")

    # 保存完整 JSON
    summary = {
        "filter_meta": filter_meta,
        "by_corpus": {k: dict(v) for k, v in by_corpus.items()},
        "by_sub_status": dict(by_sub),
        "todo_sigs_ranked": sorted(
            [{"sig": k, **v} for k, v in todo_sigs.items()],
            key=lambda x: -x["count"],
        ),
        "reject_sigs_ranked": sorted(
            [{"sig": k, **v} for k, v in reject_sigs.items()],
            key=lambda x: -x["count"],
        ),
        "feature_stats": dict(sorted(feat_stats.items())),
        "results": results,
    }
    (OUT_DIR / "audit_results.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    print("\n=== 分语料库总览 ===")
    for k, v in by_corpus.items():
        tot = sum(v.values())
        print(f"  {k:16s} total={tot:3d} | PASS={v['PASS']:3d} REJECT={v['REJECT']:3d} TODO={v['TODO']:3d} NO_TOP={v['NO_TOP']:3d}")
    print("\n=== 细分状态 ===")
    for k, v in by_sub.most_common():
        print(f"  {k:20s}: {v}")
    print("\n=== Top 25 TODO 失败聚类 ===")
    for entry in summary["todo_sigs_ranked"][:25]:
        print(f"  [{entry['count']:3d}] {entry['sub_status']:18s} | {entry['sig']} | eg={entry['examples'][:2]}")
    print("\n=== REJECT 门禁聚类 ===")
    for entry in summary["reject_sigs_ranked"]:
        print(f"  [{entry['count']:3d}] {entry['sig']} | eg={entry['examples'][:2]}")


if __name__ == "__main__":
    main()
