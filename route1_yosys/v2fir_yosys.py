#!/usr/bin/env python3
"""Route 1 Verilog -> FIRRTL 3.3.0 frontend using sv2v + Yosys 0.33 + lightweight cleaner."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SV2V_BIN = Path("/home/antigravity/gsim-verilog/tools/sv2v-Linux/sv2v")

FF_TYPES = {"$dff", "$sdff", "$adff", "$dffe", "$sdffe", "$adffe", "$dffsr", "$dffsre"}
LATCH_TYPES = {"$dlatch", "$adlatch", "$dlatchsr"}
FIRRTL_KEYWORDS = {
    "circuit", "module", "extmodule", "intmodule", "input", "output", "wire",
    "reg", "regreset", "mem", "smem", "cmem", "mport", "node", "inst", "of",
    "when", "else", "skip", "stop", "printf", "assert", "connect", "invalidate",
    "define", "layer", "layerblock", "public", "flip", "Clock", "Reset",
    "AsyncReset", "UInt", "SInt", "Analog", "Fixed", "Probe", "probe", "read",
    "write", "rdwr", "infer", "old", "new", "undefined", "mux", "validif",
    "cat", "add", "sub", "mul", "div", "rem", "lt", "leq", "gt", "geq", "eq",
    "neq", "dshl", "dshr", "and", "or", "xor", "not", "neg", "andr", "orr",
    "xorr", "asUInt", "asSInt", "asClock", "asAsyncReset", "cvt", "pad", "shl",
    "shr", "head", "tail", "bits", "const", "attach", "intrinsic", "parameter",
    "defname", "version", "FIRRTL",
}


def fail(tag: str, msg: str) -> None:
    print(f"[{tag}] {msg}", file=sys.stderr)
    sys.exit(1)


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//.*", "", text)
    return text


def check_source_4state(src_text: str, filename: str) -> None:
    clean = strip_comments(src_text)
    # Detect explicit x/z/? in sized/unsized Verilog integer literals.
    m = re.search(r"\b\d*'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]*[xXzZ?][0-9a-fA-F_xXzZ?]*\b", clean)
    if m:
        fail("FOUR_STATE_ERROR", f"{filename}: 4-state/tri-state literal '{m.group(0)}' is forbidden")
    m2 = re.search(r"'[xXzZ]\b", clean)
    if m2:
        fail("FOUR_STATE_ERROR", f"{filename}: unbased 4-state literal '{m2.group(0)}' is forbidden")
    if re.search(r"\bcase[xz]\b", clean):
        fail("FOUR_STATE_ERROR", f"{filename}: casex/casez statement is forbidden")
    if re.search(r"===|!==", clean):
        fail("FOUR_STATE_ERROR", f"{filename}: case equality (===/!==) is forbidden")


def run_cmd(cmd: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def build_bit_to_name(mod_json: dict) -> dict[int, str]:
    """Map Yosys JSON integer net bit IDs to readable user-facing signal names."""
    bit_map: dict[int, str] = {}
    # Prefer non-hidden names first.
    netnames = mod_json.get("netnames", {})
    for hidden_want in (0, 1):
        for net_name, info in netnames.items():
            if info.get("hide_name", 0) != hidden_want:
                continue
            bits = info.get("bits", [])
            for idx, b in enumerate(bits):
                if isinstance(b, int) and b not in bit_map:
                    bit_map[b] = net_name if len(bits) == 1 else f"{net_name}[{idx}]"
    return bit_map


def net_name_from_bits(bits: list, bit_map: dict[int, str]) -> str:
    names = []
    for b in bits:
        if isinstance(b, int) and b in bit_map:
            base = bit_map[b].split("[")[0]
            if base not in names:
                names.append(base)
        elif isinstance(b, str):
            names.append(f"const({b})")
    return ",".join(names) if names else "<unknown>"


def parse_yosys_param_int(val) -> int:
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        if all(c in "01" for c in val) and len(val) > 0:
            return int(val, 2)
        return int(val, 0)
    return 0


def check_pre_opt_gates(mod_json: dict, top: str, scc_stdout: str) -> tuple[str | None, bool]:
    """Run Fail-Fast checks on Yosys pre-opt JSON and SCC log.

    Returns (single_clock_port_name_or_None, has_async_ff).
    """
    # 1. Check inout ports
    ports = mod_json.get("ports", {})
    for pname, pinfo in ports.items():
        if pinfo.get("direction") == "inout":
            fail("INOUT_ERROR", f"{top}: bidirectional inout port '{pname}' is forbidden")

    bit_map = build_bit_to_name(mod_json)
    cells = mod_json.get("cells", {})

    # 2. Check latches, tribuf, 4-state constants, and clocks
    clk_sigs: set[tuple] = set()
    clk_names: list[str] = []
    has_async_ff = False

    for cname, cinfo in cells.items():
        ctype = cinfo.get("type", "")
        conns = cinfo.get("connections", {})
        params = cinfo.get("parameters", {})

        if ctype in LATCH_TYPES:
            q_name = net_name_from_bits(conns.get("Q", []), bit_map)
            fail("LATCH_ERROR", f"{top}: inferred latch cell '{cname}' ({ctype}) on signal '{q_name}'")

        if ctype == "$tribuf":
            y_name = net_name_from_bits(conns.get("Y", []), bit_map)
            fail("FOUR_STATE_ERROR", f"{top}: tri-state buffer '{cname}' on signal '{y_name}' is forbidden")

        # Check x/z bits in cell connections (allow Yosys-internal unreachable 'x' on full_case $mux/$pmux port A).
        is_yosys_full_case_mux = (
            ctype in ("$mux", "$pmux")
            and cinfo.get("hide_name", 0) == 1
            and str(cinfo.get("attributes", {}).get("full_case", "")).endswith("1")
        )
        for port_n, bits in conns.items():
            for b in bits:
                if isinstance(b, str) and b.lower() in ("x", "z"):
                    if b.lower() == "x" and port_n == "A" and is_yosys_full_case_mux:
                        continue
                    fail("FOUR_STATE_ERROR", f"{top}: 4-state value '{b}' in cell '{cname}' port '{port_n}'")

        # Check x/z in cell parameters (skip *_VALUE/INIT when irrelevant? No, fail on any x/z)
        for pk, pv in params.items():
            if isinstance(pv, str) and re.fullmatch(r"[01xXzZ]+", pv) and ("x" in pv.lower() or "z" in pv.lower()):
                fail("FOUR_STATE_ERROR", f"{top}: 4-state parameter '{pk}={pv}' in cell '{cname}'")

        if ctype in FF_TYPES:
            if ctype in ("$adff", "$adffe", "$dffsr", "$dffsre"):
                has_async_ff = True
            clk_bits = conns.get("CLK", [])
            clk_pol = parse_yosys_param_int(params.get("CLK_POLARITY", 1))
            if clk_pol == 0:
                clk_n = net_name_from_bits(clk_bits, bit_map)
                fail("MULTI_CLK_ERROR", f"{top}: negedge clock '{clk_n}' in cell '{cname}' is forbidden in single-posedge mode")
            clk_key = tuple(clk_bits)
            if clk_key not in clk_sigs:
                clk_sigs.add(clk_key)
                clk_names.append(net_name_from_bits(clk_bits, bit_map))

    if len(clk_sigs) > 1:
        fail("MULTI_CLK_ERROR", f"{top}: multiple clock domains detected: {', '.join(clk_names)}")

    # 3. Check SCC combinational loops
    m = re.search(r"Found\s+(\d+)\s+SCCs", scc_stdout)
    if m and int(m.group(1)) > 0:
        details = [ln.strip() for ln in scc_stdout.splitlines() if "Found an SCC:" in ln or "SCC" in ln]
        fail("COMB_LOOP_ERROR", f"{top}: combinational loop detected ({m.group(1)} SCCs): {'; '.join(details[:3])}")
    if "Found an SCC:" in scc_stdout:
        fail("COMB_LOOP_ERROR", f"{top}: combinational loop detected")

    clk_port = clk_names[0] if clk_names else None
    if clk_port and clk_port not in ports:
        # Clock driven internally rather than top-level port
        clk_port = None
    return clk_port, has_async_ff


def split_top_args(s: str) -> list[str]:
    """Split comma-separated args at paren depth 0."""
    args = []
    depth = 0
    start = 0
    for i, ch in enumerate(s):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(s[start:i].strip())
            start = i + 1
    args.append(s[start:].strip())
    return args


def expr_width(expr: str, widths: dict[str, int]) -> int | None:
    expr = expr.strip()
    m = re.fullmatch(r"bits\((.+),\s*(\d+),\s*(\d+)\)", expr)
    if m and split_top_args(expr[5:-1]):
        args = split_top_args(expr[5:-1])
        if len(args) == 3 and args[1].isdigit() and args[2].isdigit():
            return int(args[1]) - int(args[2]) + 1
    m = re.fullmatch(r"(?:UInt|SInt)<(\d+)>\([^)]+\)", expr)
    if m:
        return int(m.group(1))
    if expr.startswith("cat(") and expr.endswith(")"):
        args = split_top_args(expr[4:-1])
        ws = [expr_width(a, widths) for a in args]
        if all(w is not None for w in ws):
            return sum(ws)  # type: ignore[arg-type]
        return None
    if expr in widths:
        return widths[expr]
    return None


def flatten_cat(expr: str, widths: dict[str, int]) -> list[tuple[int, int, str]] | None:
    """Flatten a nested cat(...) tree into [(hi, lo, sub_expr), ...] from MSB down to 0."""
    expr = expr.strip()
    if not (expr.startswith("cat(") and expr.endswith(")")):
        return None
    parts: list[str] = []

    def rec(e: str) -> bool:
        e = e.strip()
        if e.startswith("cat(") and e.endswith(")"):
            args = split_top_args(e[4:-1])
            if len(args) < 2:
                return False
            for a in args:
                if not rec(a):
                    return False
            return True
        parts.append(e)
        return True

    if not rec(expr):
        return None
    ws = [expr_width(p, widths) for p in parts]
    if any(w is None or w <= 0 for w in ws):
        return None
    total = sum(ws)  # type: ignore[arg-type]
    cur_hi = total - 1
    slices = []
    for p, w in zip(parts, ws):
        assert w is not None
        slices.append((cur_hi, cur_hi - w + 1, p))
        cur_hi -= w
    return slices


def extract_slice_from_cat(slices: list[tuple[int, int, str]], req_hi: int, req_lo: int) -> str | None:
    """Extract [req_hi:req_lo] from flattened cat slices (MSB-first)."""
    pieces: list[str] = []
    for hi, lo, sub in slices:
        ov_hi = min(hi, req_hi)
        ov_lo = max(lo, req_lo)
        if ov_hi < ov_lo:
            continue
        if ov_hi == hi and ov_lo == lo:
            pieces.append(sub)
        else:
            rel_hi = ov_hi - lo
            rel_lo = ov_lo - lo
            # Simplify nested bits(bits(x, a, b), rh, rl) -> bits(x, b+rh, b+rl)
            if sub.startswith("bits(") and sub.endswith(")"):
                args = split_top_args(sub[5:-1])
                if len(args) == 3 and args[1].isdigit() and args[2].isdigit():
                    base_lo = int(args[2])
                    pieces.append(f"bits({args[0]}, {base_lo + rel_hi}, {base_lo + rel_lo})")
                    continue
            pieces.append(f"bits({sub}, {rel_hi}, {rel_lo})")
    if not pieces:
        return None
    # Build nested binary cat (MSB first)
    acc = pieces[-1]
    for p in reversed(pieces[:-1]):
        acc = f"cat({p}, {acc})"
    return acc


def break_cat_pseudo_loops(connects: list[tuple[str, str]], widths: dict[str, int]) -> list[tuple[str, str]]:
    """Replace bits(w, hi, lo) on RHS when w is defined as a cat(...) tree.

    This breaks pseudo combinational loops like BusPack where Yosys packs slices
    into `bus <= cat(slice2, cat(slice1, slice0))` while `slice1` reads `bits(bus, 3, 0)`.
    """
    cat_maps: dict[str, list[tuple[int, int, str]]] = {}
    for lhs, rhs in connects:
        if rhs.startswith("cat(") and lhs in widths:
            fl = flatten_cat(rhs, widths)
            if fl is not None:
                cat_maps[lhs] = fl

    if not cat_maps:
        return connects

    # Detect which cat wires participate in a self-reference via bits(w, hi, lo).
    pat = re.compile(r"\bbits\(\s*([A-Za-z_][A-Za-z0-9_$]*)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)")

    def rewrite_expr(expr: str, lhs_name: str) -> str:
        def repl(m: re.Match) -> str:
            wname, hi_s, lo_s = m.group(1), m.group(2), m.group(3)
            if wname in cat_maps and wname != lhs_name:
                sub = extract_slice_from_cat(cat_maps[wname], int(hi_s), int(lo_s))
                if sub is not None:
                    return sub
            return m.group(0)

        return pat.sub(repl, expr)

    out = list(connects)
    for _ in range(16):
        changed = False
        new_out = []
        for lhs, rhs in out:
            nrhs = rewrite_expr(rhs, lhs)
            if nrhs != rhs:
                changed = True
            new_out.append((lhs, nrhs))
        out = new_out
        if not changed:
            break
    return out


def clean_firrtl(raw_fir: str, clk_port: str | None) -> str:
    """Upgrade Yosys 0.33 FIRRTL 1.x output to clean FIRRTL 3.3.0 accepted by GSIM."""
    lines = raw_fir.splitlines()

    # Track widths and zero-width wires to remove.
    widths: dict[str, int] = {}
    zero_wires: set[str] = set()
    decls_header: list[str] = []
    ports: list[tuple[str, str, str]] = []  # (dir, name, type)
    body_decls: list[str] = []
    connects: list[tuple[str, str]] = []
    other_stmts: list[str] = []

    circuit_name = None
    module_name = None

    def convert_literals(expr: str) -> str:
        # UInt<W>("h...") / SInt<W>("h...") -> UInt<W>(0h...)
        def repl_hex(m: re.Match) -> str:
            kind, w, val = m.group(1), m.group(2), m.group(3)
            # Strip leading zeros except keep one zero
            val = val.lstrip("0") or "0"
            return f"{kind}<{w}>(0h{val})"

        expr = re.sub(r'\b(UInt|SInt)<(\d+)>\("h([0-9a-fA-F]+)"\)', repl_hex, expr)

        # Bare UInt(N) or SInt(N) without <W> -> UInt<W>(N)
        def repl_bare(m: re.Match) -> str:
            kind, num_s = m.group(1), m.group(2)
            n = int(num_s)
            if kind == "UInt":
                w = max(1, n.bit_length())
            else:
                w = max(1, (n if n >= 0 else -n - 1).bit_length() + 1)
            return f"{kind}<{w}>({n})"

        expr = re.sub(r"\b(UInt|SInt)\((-?\d+)\)", repl_bare, expr)
        return expr

    for raw_line in lines:
        # Strip @[...] info annotation
        line = re.sub(r"\s*@\[[^\]]*\]", "", raw_line).rstrip()
        if not line.strip():
            continue
        stripped = line.strip()

        m = re.match(r"^circuit\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:$", stripped)
        if m:
            circuit_name = m.group(1)
            continue
        m = re.match(r"^module\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:$", stripped)
        if m:
            module_name = m.group(1)
            continue

        # Port declaration
        m = re.match(r"^(input|output)\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:\s*(.+)$", stripped)
        if m:
            pdir, pname, ptype = m.group(1), m.group(2), m.group(3).strip()
            if pdir == "input" and clk_port and pname == clk_port:
                ptype = "Clock"
            wm = re.fullmatch(r"(?:UInt|SInt)<(\d+)>", ptype)
            if wm:
                widths[pname] = int(wm.group(1))
            ports.append((pdir, pname, ptype))
            continue

        # Wire declaration
        m = re.match(r"^wire\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:\s*(.+)$", stripped)
        if m:
            wname, wtype = m.group(1), m.group(2).strip()
            wm = re.fullmatch(r"(?:UInt|SInt)<(\d+)>", wtype)
            if wm:
                w = int(wm.group(1))
                if w == 0:
                    zero_wires.add(wname)
                    continue
                widths[wname] = w
            body_decls.append(f"    wire {wname} : {wtype}")
            continue

        # Legacy reg ... with : (reset => (rst, val))
        m = re.match(
            r"^reg\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:\s*([^,]+),\s*([^ ]+)\s+with\s*:\s*\(\s*reset\s*=>\s*\(([^,]+),\s*([^)]+)\)\s*\)$",
            stripped,
        )
        if m:
            rname, rtype, rclk, rrst, rval = [g.strip() for g in m.groups()]
            if clk_port:
                rclk = re.sub(rf"^asClock\(\s*{re.escape(clk_port)}\s*\)$", clk_port, rclk)
            rval = convert_literals(rval)
            wm = re.fullmatch(r"(?:UInt|SInt)<(\d+)>", rtype)
            if wm:
                widths[rname] = int(wm.group(1))
            body_decls.append(f"    regreset {rname} : {rtype}, {rclk}, {rrst}, {rval}")
            continue

        # Plain reg
        m = re.match(r"^reg\s+([A-Za-z_][A-Za-z0-9_$]*)\s*:\s*([^,]+),\s*(.+)$", stripped)
        if m:
            rname, rtype, rclk = m.group(1), m.group(2).strip(), m.group(3).strip()
            if clk_port:
                rclk = re.sub(rf"^asClock\(\s*{re.escape(clk_port)}\s*\)$", clk_port, rclk)
            wm = re.fullmatch(r"(?:UInt|SInt)<(\d+)>", rtype)
            if wm:
                widths[rname] = int(wm.group(1))
            body_decls.append(f"    reg {rname} : {rtype}, {rclk}")
            continue

        # Connection: lhs <= rhs
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)\s*<=\s*(.*)$", stripped)
        if m:
            lhs, rhs = m.group(1).strip(), m.group(2).strip()
            if lhs in zero_wires or not rhs:
                continue
            rhs = convert_literals(rhs)
            # If clock port is used as UInt<1> on RHS, convert back via asUInt (rare)
            if clk_port and re.fullmatch(re.escape(clk_port), rhs):
                rhs = f"asUInt({clk_port})"
            connects.append((lhs, rhs))
            continue

        # Invalid statement
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_$]*)\s+is\s+invalid$", stripped)
        if m:
            other_stmts.append(f"    invalidate {m.group(1)}")
            continue

        if stripped == "skip":
            continue

        other_stmts.append(f"    {convert_literals(stripped)}")

    if not circuit_name or not module_name:
        fail("CLEANER_ERROR", "Missing circuit/module header in Yosys FIRRTL output")

    # Break pseudo combinational loops via cat-slice rewriting.
    connects = break_cat_pseudo_loops(connects, widths)

    out_lines = [
        "FIRRTL version 3.3.0",
        f"circuit {circuit_name} :",
        f"  module {module_name} :",
    ]
    for pdir, pname, ptype in ports:
        out_lines.append(f"    {pdir} {pname} : {ptype}")
    out_lines.append("")
    out_lines.extend(body_decls)
    out_lines.append("")
    for lhs, rhs in connects:
        out_lines.append(f"    connect {lhs}, {rhs}")
    out_lines.extend(other_stmts)
    out_lines.append("")
    return "\n".join(out_lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    in_path = Path(args.input).resolve()
    out_path = Path(args.out).resolve()
    if not in_path.is_file():
        fail("IO_ERROR", f"Input file not found: {in_path}")

    raw_src = in_path.read_text(encoding="utf-8")
    check_source_4state(raw_src, str(in_path))

    with tempfile.TemporaryDirectory(prefix="gsim_r1_") as td:
        td_path = Path(td)
        sv2v_out = td_path / f"{args.top}.sv2v.v"
        # Stage 1a: sv2v lowering
        r_sv2v = run_cmd([str(SV2V_BIN), str(in_path)])
        if r_sv2v.returncode != 0:
            err = (r_sv2v.stderr + r_sv2v.stdout).strip()
            if "unknown" in err.lower() or "undefined" in err.lower():
                fail("BLACKBOX_ERROR", f"{args.top}: sv2v failed: {err}")
            fail("SV2V_ERROR", f"{args.top}: sv2v failed: {err}")
        sv2v_out.write_text(r_sv2v.stdout, encoding="utf-8")

        # Stage 1b: Yosys pre-opt JSON + SCC (before opt_expr collapses self-loops!)
        pre_json = td_path / "pre_opt.json"
        ys1 = (
            f"read_verilog -sv {sv2v_out}; "
            f"hierarchy -check -top {args.top}; "
            f"proc_clean; proc_rmdead; proc_prune; proc_init; proc_arst; "
            f"proc_rom; proc_mux; proc_dlatch; proc_dff; proc_memwr; proc_clean; "
            f"write_json {pre_json}; "
            f"scc"
        )
        r_ys1 = run_cmd(["yosys", "-p", ys1])
        combined1 = r_ys1.stdout + "\n" + r_ys1.stderr
        if r_ys1.returncode != 0:
            if re.search(r"not part of the design|is not found|unknown module|blackbox", combined1, re.I):
                fail("BLACKBOX_ERROR", f"{args.top}: Yosys hierarchy check failed:\n{combined1[-600:]}")
            fail("YOSYS_ERROR", f"{args.top}: Yosys pass 1 failed:\n{combined1[-600:]}")

        design = json.loads(pre_json.read_text(encoding="utf-8"))
        mods = design.get("modules", {})
        if args.top not in mods:
            fail("YOSYS_ERROR", f"Top module '{args.top}' not found in Yosys JSON")
        mod_json = mods[args.top]

        clk_port, has_async_ff = check_pre_opt_gates(mod_json, args.top, r_ys1.stdout)

        # Stage 1c: Yosys word-level emit (NO techmap/abc/synth bit-blasting!)
        raw_fir = td_path / "raw.fir"
        async_pass = "async2sync; dffunmap; " if has_async_ff else "dffunmap; "
        ys2 = (
            f"read_verilog -sv {sv2v_out}; "
            f"hierarchy -check -top {args.top}; "
            f"proc_clean; proc_rmdead; proc_prune; proc_init; proc_arst; "
            f"proc_rom; proc_mux; proc_dlatch; proc_dff; proc_memwr; proc_clean; "
            f"{async_pass}"
            f"opt_expr; opt_clean; "
            f"write_firrtl {raw_fir}"
        )
        r_ys2 = run_cmd(["yosys", "-q", "-p", ys2])
        if r_ys2.returncode != 0 or not raw_fir.is_file():
            combined2 = r_ys2.stdout + "\n" + r_ys2.stderr
            fail("YOSYS_ERROR", f"{args.top}: Yosys write_firrtl failed:\n{combined2[-600:]}")

        cleaned = clean_firrtl(raw_fir.read_text(encoding="utf-8"), clk_port)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(cleaned, encoding="utf-8")


if __name__ == "__main__":
    main()
