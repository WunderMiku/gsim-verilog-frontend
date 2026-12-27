#!/usr/bin/env python3
"""Route 2 Verilog/SV -> FIRRTL 3.3.0 frontend using pyslang 12.3 AST.

Supports L0-L3:
- L0: Single-clock synchronous logic & registers
- L1: Word-level arithmetic, shifts (clamped dshl), comparisons, cat/rep/bits
- L2: Combinational always/case/if, sync active-high/low & async reset, pseudo-loop bit-slice decomposition
- L3: Hierarchical multi-module instantiation with parameter specialization, identifier sanitization,
      1D unpacked memory arrays mapped to CHIRRTL cmem + read/write mport (read-first)
- L-Neg: Fail-Fast gates (latch, comb loop, inout, 4-state x/z, blackbox, multi-clk/negedge)
"""

import argparse
import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

T_START = time.perf_counter()
import pyslang
import pyslang.ast as ast
import pyslang.parsing as parsing
import pyslang.syntax as syn
T_AFTER_IMPORT = time.perf_counter()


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


def sanitize_ident(name: str, used: set[str] | None = None) -> str:
    """Sanitize a non-top-port identifier against FIRRTL keywords and invalid chars."""
    clean = re.sub(r"[^A-Za-z0-9_$]", "_", name)
    if not clean or clean[0].isdigit():
        clean = "v_" + clean
    if clean in FIRRTL_KEYWORDS or clean.startswith("__gsim_"):
        clean = "v_" + clean
    if used is None:
        return clean
    cand = clean
    idx = 1
    while cand in used:
        cand = f"{clean}_{idx}"
        idx += 1
    used.add(cand)
    return cand


def _canon_type(t):
    return t.canonicalType if (t is not None and hasattr(t, "canonicalType")) else t


def _type_range(t) -> tuple[int, int]:
    ct = _canon_type(t)
    if ct is not None and hasattr(ct, "fixedRange"):
        fr = ct.fixedRange
        return int(fr.left), int(fr.right)
    w = int(ct.bitWidth) if (ct is not None and getattr(ct, "isIntegral", False)) else 1
    return max(0, w - 1), 0


def _packed_elem_width(t) -> int:
    ct = _canon_type(t)
    if ct is not None and getattr(ct, "isPackedArray", False):
        return int(_canon_type(ct.elementType).bitWidth)
    return 1


def _unwrap_unpacked_dims(t) -> tuple[list[tuple[int, int]], object]:
    dims: list[tuple[int, int]] = []
    cur = _canon_type(t)
    while cur is not None and getattr(cur, "isUnpackedArray", False):
        fr = cur.fixedRange
        dims.append((int(fr.left), int(fr.right)))
        cur = _canon_type(cur.elementType)
    return dims, cur


def _sarr_dim_size(d: tuple[int, int]) -> int:
    return abs(d[0] - d[1]) + 1


def _sarr_total_elems(dims: list[tuple[int, int]]) -> int:
    n = 1
    for d in dims:
        n *= _sarr_dim_size(d)
    return n


def _sarr_pos(d: tuple[int, int], idx: int) -> int | None:
    l, r = d
    pos = (idx - l) if l <= r else (l - idx)
    sz = abs(l - r) + 1
    return pos if 0 <= pos < sz else None


def _sarr_static_lin(dims: list[tuple[int, int]], idxs: list[int]) -> int | None:
    lin = 0
    for d, ix in zip(dims, idxs):
        pos = _sarr_pos(d, ix)
        if pos is None:
            return None
        lin = lin * _sarr_dim_size(d) + pos
    return lin


def _sarr_unravel(dims: list[tuple[int, int]], lin: int) -> list[int]:
    coords = [0] * len(dims)
    rem = lin
    for i in range(len(dims) - 1, -1, -1):
        sz = _sarr_dim_size(dims[i])
        coords[i] = rem % sz
        rem //= sz
    return coords


@dataclass
class SigInfo:
    name: str
    fir_name: str
    width: int
    signed: bool
    left: int
    right: int
    is_port: bool = False
    port_dir: str = ""  # "input" / "output"
    is_reg: bool = False
    is_clock: bool = False
    sv_type: object = None

    @property
    def lo_idx(self) -> int:
        return min(self.left, self.right)

    @property
    def hi_idx(self) -> int:
        return max(self.left, self.right)


@dataclass
class MemInfo:
    name: str
    fir_name: str
    elem_width: int
    elem_signed: bool
    depth: int
    lo_idx: int
    elem_lo_idx: int = 0

    @property
    def addr_width(self) -> int:
        return max(1, (self.depth - 1).bit_length())


@dataclass
class ScalarArrayInfo:
    name: str
    dims: list[tuple[int, int]]
    elem_width: int
    elem_signed: bool
    elem_sv_type: object
    elem_keys: list[str]
    is_port: bool = False
    port_dir: str = ""


@dataclass
class Val:
    expr: str
    width: int
    signed: bool = False


@dataclass
class MemWriteTxn:
    en: Val
    addr_val: Val
    addr_key: str
    mask: Val
    data: Val
    static_mask_int: int | None
    full_when_en: bool


MAX_FOR_UNROLL = 1024
MAX_FUNC_DEPTH = 32
MAX_SCALAR_ARRAY = 256
MAX_CONST_ARRAY_MUX = 1024


@dataclass
class LhsTarget:
    kind: str  # "sig_slice" | "sig_dyn" | "local_slice" | "local_dyn" | "sarr_dyn"
    key: str
    sym: object
    hi: int = 0
    lo: int = 0
    width: int = 1
    sel_kind: object = None  # None (single bit/elem) | RangeSelectionKind
    idx_expr: object = None
    slice_width: int = 1  # slice width in elements for dyn targets
    elem_stride: int = 1
    dyn_left: int = 0
    dyn_right: int = 0
    dyn_base_lo: int = 0
    dyn_span: int = 0
    sub_lo: int = 0
    sarr_idx_exprs: list = field(default_factory=list)
    sarr_sub_info: dict | None = None


@dataclass
class SliceAssign:
    sig: str
    hi: int  # normalized 0-based inclusive
    lo: int  # normalized 0-based inclusive
    rhs_ast: object
    lowered_val: Val | None = None
    deps: set[tuple[str, int, int]] = field(default_factory=set)
    # List of ("node" | "mport", name, text)
    aux_stmts: list[tuple[str, str, str]] = field(default_factory=list)
    rhs_slice: tuple[int, int] | None = None  # (rhi, rlo) when splitting concat LHS
    sarr_rhs_dims: list[tuple[int, int]] | None = None
    sarr_rhs_idx: int | None = None


@dataclass
class RegResetSpec:
    kind: str  # "none" | "sync_high" | "sync_low" | "async"
    rst_sig: str | None = None
    rst_active_high: bool = True
    cond_val: Val | None = None
    rst_stmts: list = field(default_factory=list)
    norm_stmts: list = field(default_factory=list)
    init_vals: dict[str, Val] = field(default_factory=dict)
    slice_inits: dict[tuple[str, int, int], Val] = field(default_factory=dict)


@dataclass
class ChildInstRecord:
    inst_sym: ast.InstanceSymbol
    fir_inst: str
    fir_mod: str
    child_emitter: "ModuleEmitter"
    port_conns: list[tuple[str, ast.ArgumentDirection, object]]  # (orig_port, dir, expr)


class DesignEmitter:
    """Manages hierarchical module elaboration, parameter specialization deduplication, and emission."""

    def __init__(self, top_inst: ast.InstanceSymbol, x_assign: str = "error"):
        self.top_inst = top_inst
        self.x_assign = x_assign
        self.mod_cache: dict[tuple, ModuleEmitter] = {}
        self.used_mod_names: set[str] = set()
        self.emitted_order: list[ModuleEmitter] = []

    @staticmethod
    def _param_signature(inst: ast.InstanceSymbol) -> tuple:
        params = []
        for m in inst.body:
            if m.kind == ast.SymbolKind.Parameter:
                params.append((m.name, str(m.value)))
        return (inst.definition.name, tuple(params))

    def _choose_mod_name(self, inst: ast.InstanceSymbol, is_top: bool) -> str:
        if is_top:
            self.used_mod_names.add(inst.name)
            return inst.name
        base = inst.definition.name
        params = [(m.name, str(m.value)) for m in inst.body if m.kind == ast.SymbolKind.Parameter]
        if params:
            suffix = "__" + "_".join(f"{k}{re.sub(r'[^A-Za-z0-9]', '', v)}" for k, v in params)
            cand = base + suffix
        else:
            cand = base
        return sanitize_ident(cand, self.used_mod_names)

    def build_module(self, inst: ast.InstanceSymbol, is_top: bool = False) -> "ModuleEmitter":
        sig = self._param_signature(inst)
        if not is_top and sig in self.mod_cache:
            return self.mod_cache[sig]

        fir_mod_name = self._choose_mod_name(inst, is_top)
        em = ModuleEmitter(self, inst, fir_mod_name, is_top=is_top)
        if not is_top:
            self.mod_cache[sig] = em
        em.analyze_and_generate()
        self.emitted_order.append(em)
        return em

    def emit_circuit(self) -> str:
        top_em = self.build_module(self.top_inst, is_top=True)
        lines = [
            "FIRRTL version 3.3.0",
            f"circuit {top_em.fir_mod_name} :",
        ]
        for em in self.emitted_order:
            lines.extend(em.module_lines)
            lines.append("")
        return "\n".join(lines)


class ModuleEmitter:
    def __init__(self, design: DesignEmitter, inst: ast.InstanceSymbol, fir_mod_name: str, is_top: bool):
        self.design = design
        self.x_assign = design.x_assign
        self.inst = inst
        self.orig_mod_name = inst.definition.name if not is_top else inst.name
        self.fir_mod_name = fir_mod_name
        self.is_top = is_top
        self.body = inst.body

        self.used_names: set[str] = set()
        self.sigs: dict[str, SigInfo] = {}
        self.mems: dict[str, MemInfo] = {}
        self.scalar_arrays: dict[str, ScalarArrayInfo] = {}
        self.sym_to_sarr: dict[object, str] = {}
        self.port_fir_map: dict[str, str] = {}  # orig_port_name -> fir_port_name
        self.tmp_idx = 0

        self.decls: list[str] = []
        self.nodes: list[str] = []
        self.stmts: list[str] = []
        self.module_lines: list[str] = []

        self.reg_names: set[str] = set()
        self.reg_effective: dict[str, str] = {}
        self.comb_assigns: list[SliceAssign] = []
        self.seq_blocks: list[tuple[ast.ProceduralBlockSymbol, str, RegResetSpec]] = []
        self.comb_blocks: list[ast.ProceduralBlockSymbol] = []
        self.child_insts: list[ChildInstRecord] = []
        self.has_drivers = False

        self.clock_name: str | None = None
        self.emitted_rst_wires: dict[str, str] = {}
        self.full_comb_node: dict[str, str] = {}
        self.comb_slice_intervals: dict[str, list[tuple[int, int]]] = {}
        self.comb_emitted_slice: dict[tuple[str, int, int], str] = {}

        # Optional deferred capture lists for comb/seq blocks emitting mports
        self._capture_aux: list[str] | None = None
        self._seq_mport_lines: list[str] = []
        self.written_mems: set[str] = set()
        self.sym_to_key: dict[object, str] = {}
        self.subroutines: dict[object, ast.SubroutineSymbol] = {}
        self._gen_anon_idx = 0
        self._comb_dag_done = False
        self._const_sigs: dict[str, int] = {}
        self.split_reg_slices: dict[str, list[tuple[int, int, str, int]]] = {}
        self.split_reg_blk_keys: dict[tuple[int, str], list[str]] = {}

    def alloc_name(self, orig: str, preserve: bool = False) -> str:
        if preserve:
            self.used_names.add(orig)
            return orig
        return sanitize_ident(orig, self.used_names)

    def fresh(self, prefix: str = "_t") -> str:
        while True:
            self.tmp_idx += 1
            cand = f"{prefix}_{self.tmp_idx}"
            if cand not in self.used_names:
                self.used_names.add(cand)
                return cand

    def _push_aux_line(self, line: str) -> None:
        if self._capture_aux is not None:
            self._capture_aux.append(line)
        else:
            self.nodes.append(line)

    def emit_node(self, name: str, val: Val) -> Val:
        self._push_aux_line(f"    node {name} = {val.expr}")
        return Val(name, val.width, val.signed)

    def fir_ref(self, sig_name: str) -> str:
        if sig_name in self.reg_effective:
            return self.reg_effective[sig_name]
        if sig_name in self.full_comb_node:
            return self.full_comb_node[sig_name]
        si = self.sigs[sig_name]
        if self._comb_dag_done and not (si.is_port and si.port_dir == "input"):
            fail("UNDRIVEN_SIGNAL_ERROR", f"{self.fir_mod_name}: signal '{sig_name}' is read without any driver")
        return si.fir_name

    def _register_clock(self, clk_sig: str) -> None:
        if clk_sig not in self.sigs:
            fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: unknown clock signal '{clk_sig}'")
        si = self.sigs[clk_sig]
        if not (si.is_port and si.port_dir == "input"):
            fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: clock '{clk_sig}' must be a module input port")
        if self.clock_name is None:
            self.clock_name = clk_sig
            si.is_clock = True
        elif self.clock_name != clk_sig:
            fail(
                "MULTI_CLK_ERROR",
                f"{self.fir_mod_name}: multiple clock domains detected: {self.clock_name}, {clk_sig}",
            )

    # ---------- 4-state & AST Gatekeeper ----------

    def check_expr_4state(self, expr, strict_x: bool = False) -> None:
        if expr is None:
            return
        allow_x = (self.x_assign == "0") and (not strict_x)
        stack = [(expr, allow_x)]
        while stack:
            cur, cur_allow_x = stack.pop()
            if cur is None:
                continue
            k = cur.kind
            if k == ast.ExpressionKind.IntegerLiteral:
                if cur.value.hasUnknown:
                    s = str(cur.value).lower()
                    if not (cur_allow_x and cur.value.countZs() == 0 and "?" not in s):
                        fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: 4-state literal '{cur.value}' is forbidden")
            elif k == ast.ExpressionKind.UnbasedUnsizedIntegerLiteral:
                if cur.value.hasUnknown:
                    s = str(cur.value).lower()
                    if not (cur_allow_x and cur.value.countZs() == 0 and "?" not in s):
                        fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: unbased 4-state literal '{cur.value}' is forbidden")
            elif k == ast.ExpressionKind.BinaryOp:
                if cur.op in (
                    ast.BinaryOperator.CaseEquality,
                    ast.BinaryOperator.CaseInequality,
                    ast.BinaryOperator.WildcardEquality,
                    ast.BinaryOperator.WildcardInequality,
                ):
                    fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: 4-state operator '{cur.op}' is forbidden")
                stack.append((cur.right, cur_allow_x))
                stack.append((cur.left, cur_allow_x))
            elif k == ast.ExpressionKind.UnaryOp:
                stack.append((cur.operand, cur_allow_x))
            elif k == ast.ExpressionKind.ConditionalOp:
                stack.append((cur.right, cur_allow_x))
                stack.append((cur.left, cur_allow_x))
                for c in cur.conditions:
                    stack.append((c.expr, cur_allow_x))
            elif k == ast.ExpressionKind.Conversion:
                stack.append((cur.operand, cur_allow_x))
            elif k == ast.ExpressionKind.Concatenation:
                for op in cur.operands:
                    stack.append((op, cur_allow_x))
            elif k == ast.ExpressionKind.Replication:
                stack.append((cur.concat, cur_allow_x))
                stack.append((cur.count, cur_allow_x))
            elif k == ast.ExpressionKind.RangeSelect:
                stack.append((cur.right, cur_allow_x))
                stack.append((cur.left, cur_allow_x))
                stack.append((cur.value, cur_allow_x))
            elif k == ast.ExpressionKind.ElementSelect:
                stack.append((cur.selector, cur_allow_x))
                stack.append((cur.value, cur_allow_x))
            elif k == ast.ExpressionKind.Assignment:
                stack.append((cur.right, cur_allow_x))
                stack.append((cur.left, cur_allow_x))
            elif k == ast.ExpressionKind.Call:
                for a in cur.arguments:
                    stack.append((a, cur_allow_x))
            elif k == ast.ExpressionKind.MemberAccess:
                stack.append((cur.value, cur_allow_x))
            elif k == ast.ExpressionKind.Inside:
                # Wildcard x/z/? in inside set changes match semantics, always forbid
                for item in cur.rangeList:
                    stack.append((item, False))
                stack.append((cur.left, cur_allow_x))
            elif k == ast.ExpressionKind.ValueRange:
                stack.append((cur.right, cur_allow_x))
                stack.append((cur.left, cur_allow_x))
            elif k in (
                ast.ExpressionKind.StructuredAssignmentPattern,
                ast.ExpressionKind.SimpleAssignmentPattern,
                ast.ExpressionKind.ReplicatedAssignmentPattern,
            ):
                for e in cur.elements:
                    stack.append((e, cur_allow_x))
                if k == ast.ExpressionKind.ReplicatedAssignmentPattern and getattr(cur, "count", None) is not None:
                    stack.append((cur.count, cur_allow_x))

    def check_stmt_4state(self, stmt) -> None:
        if stmt is None:
            return
        stack = [stmt]
        while stack:
            cur = stack.pop()
            if cur is None:
                continue
            k = cur.kind
            if k == ast.StatementKind.List:
                for s in reversed(cur.list):
                    stack.append(s)
            elif k == ast.StatementKind.Block:
                stack.append(cur.body)
            elif k == ast.StatementKind.Timed:
                stack.append(cur.stmt)
            elif k == ast.StatementKind.ExpressionStatement:
                self.check_expr_4state(cur.expr)
            elif k == ast.StatementKind.VariableDeclaration:
                init = cur.symbol.initializer
                if init is not None and init.kind != ast.ExpressionKind.Invalid:
                    self.check_expr_4state(init)
            elif k == ast.StatementKind.Return:
                if cur.expr is not None:
                    self.check_expr_4state(cur.expr)
            elif k == ast.StatementKind.ForLoop:
                for v in cur.loopVars:
                    if v.initializer is not None and v.initializer.kind != ast.ExpressionKind.Invalid:
                        self.check_expr_4state(v.initializer)
                for e in cur.initializers:
                    self.check_expr_4state(e)
                if cur.stopExpr is not None:
                    self.check_expr_4state(cur.stopExpr)
                for e in cur.steps:
                    self.check_expr_4state(e)
                stack.append(cur.body)
            elif k == ast.StatementKind.ForeachLoop:
                stack.append(cur.body)
            elif k == ast.StatementKind.Conditional:
                for c in cur.conditions:
                    self.check_expr_4state(c.expr)
                cc = self.try_eval_const_int(cur.conditions[0].expr, None) if len(cur.conditions) == 1 else None
                if cc is not None:
                    br = cur.ifTrue if cc != 0 else cur.ifFalse
                    if br is not None:
                        stack.append(br)
                else:
                    if cur.ifFalse is not None:
                        stack.append(cur.ifFalse)
                    if cur.ifTrue is not None:
                        stack.append(cur.ifTrue)
            elif k == ast.StatementKind.Case:
                if cur.condition in (
                    ast.CaseStatementCondition.WildcardXOrZ,
                    ast.CaseStatementCondition.WildcardJustZ,
                ):
                    fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: casex/casez statement is forbidden")
                strict_items = (cur.condition == ast.CaseStatementCondition.Inside)
                self.check_expr_4state(cur.expr)
                if cur.defaultCase is not None:
                    stack.append(cur.defaultCase)
                for it in reversed(cur.items):
                    stack.append(it.stmt)
                    for e in it.expressions:
                        self.check_expr_4state(e, strict_x=strict_items)

    # ---------- Collect symbols, child instances & gates ----------

    @staticmethod
    def _str_to_int(s: str) -> tuple[int, int]:
        if not s:
            return 0, 8
        val = 0
        for ch in s:
            val = (val << 8) | (ord(ch) & 0xFF)
        return val, max(8, len(s) * 8)

    def _resolve_sig_key_opt(self, expr) -> str | None:
        if expr.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            return None
        sym = expr.symbol
        if sym in self.sym_to_key:
            return self.sym_to_key[sym]
        if expr.kind == ast.ExpressionKind.HierarchicalValue:
            return None
        if sym.name in self.sigs or sym.name in self.mems:
            return sym.name
        return None

    def _resolve_sig_key(self, expr) -> str:
        if expr.kind == ast.ExpressionKind.HierarchicalValue:
            sym = expr.symbol
            if sym in self.sym_to_key:
                return self.sym_to_key[sym]
            hp = getattr(sym, "hierarchicalPath", sym.name)
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: cross-module hierarchical reference '{hp}' unsupported")
        if expr.kind == ast.ExpressionKind.NamedValue:
            sym = expr.symbol
            if sym in self.sym_to_key:
                return self.sym_to_key[sym]
            if sym.name in self.sigs or sym.name in self.mems:
                return sym.name
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unresolved signal symbol '{sym.name}'")
        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: expected signal reference, got {expr.kind}")

    def _is_statically_dead_stmt(self, stmt) -> bool:
        if stmt is None or stmt.kind == ast.StatementKind.Empty:
            return True
        k = stmt.kind
        if k == ast.StatementKind.Block:
            return self._is_statically_dead_stmt(stmt.body)
        if k == ast.StatementKind.List:
            return all(self._is_statically_dead_stmt(s) for s in stmt.list)
        if k == ast.StatementKind.Conditional:
            if len(stmt.conditions) == 1:
                ce = stmt.conditions[0].expr
                self.check_expr_4state(ce)
                cc = self.try_eval_const_int(ce, None)
                if cc is not None:
                    if cc != 0:
                        return self._is_statically_dead_stmt(stmt.ifTrue)
                    return self._is_statically_dead_stmt(stmt.ifFalse)
        return False

    def _next_gen_prefix(self, prefix: str, block_name: str) -> str:
        if block_name:
            return f"{prefix}__{block_name}" if prefix else block_name
        self._gen_anon_idx += 1
        anon = f"gen_{self._gen_anon_idx}"
        return f"{prefix}__{anon}" if prefix else anon

    def collect_symbols(self) -> None:
        # Pass 1: ports, nets, variables, memories, parameters, generate blocks, subroutines, blackboxes
        pending_cont_assigns = []
        pending_proc_blocks = []
        pending_instances: list[tuple[str, ast.InstanceSymbol]] = []
        pending_var_inits: list[tuple] = []
        pending_unpacked: list[tuple[str, object, object, object]] = []

        def visit_scope(scope, prefix: str) -> None:
            for m in scope:
                mk = m.kind
                if mk == ast.SymbolKind.UninstantiatedDef:
                    fail("BLACKBOX_ERROR", f"{self.fir_mod_name}: undefined blackbox instance '{m.name}'")
                elif mk == ast.SymbolKind.GenerateBlock:
                    if m.isUninstantiated:
                        continue
                    sub_prefix = self._next_gen_prefix(prefix, m.name)
                    visit_scope(m, sub_prefix)
                elif mk == ast.SymbolKind.GenerateBlockArray:
                    for idx, entry in enumerate(m.entries):
                        if entry.isUninstantiated:
                            continue
                        base = m.name if m.name else "genarr"
                        sub_prefix = f"{prefix}__{base}_{idx}" if prefix else f"{base}_{idx}"
                        visit_scope(entry, sub_prefix)
                elif mk == ast.SymbolKind.Subroutine:
                    self.subroutines[m] = m
                elif mk == ast.SymbolKind.Instance:
                    inst_key = f"{prefix}.{m.name}" if prefix else m.name
                    pending_instances.append((inst_key, m))
                elif mk == ast.SymbolKind.Port:
                    if prefix:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: port '{m.name}' inside generate scope unsupported")
                    if m.direction in (ast.ArgumentDirection.InOut, ast.ArgumentDirection.Ref):
                        fail("INOUT_ERROR", f"{self.fir_mod_name}: bidirectional port '{m.name}' ({m.direction}) is forbidden")
                    ct = _canon_type(m.type)
                    pdir = "input" if m.direction == ast.ArgumentDirection.In else "output"
                    if ct.isUnpackedArray:
                        dims, elem_ct = _unwrap_unpacked_dims(ct)
                        self._alloc_scalar_array(m.name, dims, elem_ct, is_port=True, port_dir=pdir, sym=m)
                        if m.internalSymbol is not None:
                            self.sym_to_sarr[m.internalSymbol] = m.name
                        continue
                    w = int(ct.bitWidth)
                    sgn = bool(ct.isSigned)
                    l_idx, r_idx = _type_range(ct)
                    fir_p = self.alloc_name(m.name, preserve=self.is_top)
                    self.port_fir_map[m.name] = fir_p
                    self.sigs[m.name] = SigInfo(m.name, fir_p, w, sgn, l_idx, r_idx, True, pdir, sv_type=ct)
                    self.sym_to_key[m] = m.name
                    if m.internalSymbol is not None:
                        self.sym_to_key[m.internalSymbol] = m.name
                elif mk in (ast.SymbolKind.Net, ast.SymbolKind.Variable):
                    key = f"{prefix}.{m.name}" if prefix else m.name
                    ct = _canon_type(m.type)
                    if ct.isUnpackedArray:
                        if not prefix and m.name in self.scalar_arrays and self.scalar_arrays[m.name].is_port:
                            self.sym_to_sarr[m] = m.name
                            continue
                        pending_unpacked.append((key, m, ct, mk))
                        continue

                    if not getattr(ct, "isIntegral", False):
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-integral signal '{key}' ({type(ct).__name__}) unsupported")
                    w = int(ct.bitWidth)
                    sgn = bool(ct.isSigned)
                    l_idx, r_idx = _type_range(ct)
                    if not prefix and m.name in self.sigs:
                        si = self.sigs[m.name]
                        si.width = w
                        si.signed = sgn
                        si.left = l_idx
                        si.right = r_idx
                        si.sv_type = ct
                    else:
                        fir_s = self.alloc_name(key, preserve=False)
                        self.sigs[key] = SigInfo(key, fir_s, w, sgn, l_idx, r_idx, sv_type=ct)
                    self.sym_to_key[m] = key
                    if m.initializer is not None:
                        self.check_expr_4state(m.initializer)
                        if mk == ast.SymbolKind.Net:
                            self.has_drivers = True
                            self.comb_assigns.append(SliceAssign(key, w - 1, 0, m.initializer))
                        else:
                            pending_var_inits.append((key, w, m.initializer, None))
                elif mk in (ast.SymbolKind.Parameter, ast.SymbolKind.Genvar, ast.SymbolKind.StatementBlock, ast.SymbolKind.TypeAlias):
                    pass
                elif mk == ast.SymbolKind.ContinuousAssign:
                    pending_cont_assigns.append(m)
                elif mk == ast.SymbolKind.ProceduralBlock:
                    pending_proc_blocks.append(m)

        visit_scope(self.body, "")

        # Pass 1.5 (M3): stratify non-port unpacked arrays between cmem (MemInfo) and scalarized arrays (ScalarArrayInfo)
        if pending_unpacked:
            ineligible = self._collect_ineligible_mems(
                [(k, m, ct) for k, m, ct, _mk in pending_unpacked],
                pending_cont_assigns,
                pending_proc_blocks,
                pending_instances,
            )
            for key, m, ct, mk in pending_unpacked:
                dims, elem_ct = _unwrap_unpacked_dims(ct)
                if m not in ineligible:
                    fr = ct.fixedRange
                    depth = abs(int(fr.left) - int(fr.right)) + 1
                    lo_idx = min(int(fr.left), int(fr.right))
                    el_l, el_r = _type_range(elem_ct)
                    elem_lo_idx = min(el_l, el_r)
                    fir_m = self.alloc_name(key, preserve=False)
                    self.mems[key] = MemInfo(
                        name=key,
                        fir_name=fir_m,
                        elem_width=int(elem_ct.bitWidth),
                        elem_signed=bool(elem_ct.isSigned),
                        depth=depth,
                        lo_idx=lo_idx,
                        elem_lo_idx=elem_lo_idx,
                    )
                    self.sym_to_key[m] = key
                else:
                    sa = self._alloc_scalar_array(key, dims, elem_ct, is_port=False, sym=m)
                    if m.initializer is not None:
                        self.check_expr_4state(m.initializer)
                        if mk == ast.SymbolKind.Net:
                            self.has_drivers = True
                            for i, ek in enumerate(sa.elem_keys):
                                self.comb_assigns.append(
                                    SliceAssign(ek, sa.elem_width - 1, 0, m.initializer, sarr_rhs_dims=sa.dims, sarr_rhs_idx=i)
                                )
                        else:
                            for i, ek in enumerate(sa.elem_keys):
                                pending_var_inits.append((ek, sa.elem_width, m.initializer, (sa.dims, i, elem_ct)))

        # Pass 2: build child instances recursively so we know child clock ports & output ports
        for inst_key, inst_sym in pending_instances:
            self.has_drivers = True
            child_em = self.design.build_module(inst_sym, is_top=False)
            fir_inst = self.alloc_name(inst_key, preserve=False)
            conns = []
            for pc in inst_sym.portConnections:
                p_orig = pc.port.name
                p_dir = pc.port.direction
                if p_dir in (ast.ArgumentDirection.InOut, ast.ArgumentDirection.Ref):
                    fail("INOUT_ERROR", f"{self.fir_mod_name}: inout port '{p_orig}' on instance '{inst_key}'")
                expr = pc.expression
                if expr is None:
                    continue
                self.check_expr_4state(expr)
                conns.append((p_orig, p_dir, expr))

                # Propagate child Clock requirement to parent clock check
                if p_dir == ast.ArgumentDirection.In and child_em.clock_name == p_orig:
                    ce = expr
                    while ce.kind == ast.ExpressionKind.Conversion:
                        ce = ce.operand
                    if ce.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                        fail(
                            "MULTI_CLK_ERROR",
                            f"{self.fir_mod_name}: non-signal clock connection on '{inst_key}.{p_orig}'",
                        )
                    self._register_clock(self._resolve_sig_key(ce))

            self.child_insts.append(ChildInstRecord(inst_sym, fir_inst, child_em.fir_mod_name, child_em, conns))

        # Pass 3: continuous assigns & procedural blocks
        for m in pending_cont_assigns:
            self.has_drivers = True
            a = m.assignment
            self.check_expr_4state(a)
            lhs_sl = self._resolve_sarr_slice(a.left)
            if lhs_sl is not None:
                sa_lhs, tgt_keys, tgt_dims = lhs_sl
                for i, ek in enumerate(tgt_keys):
                    self.comb_assigns.append(
                        SliceAssign(ek, sa_lhs.elem_width - 1, 0, a.right, sarr_rhs_dims=tgt_dims, sarr_rhs_idx=i)
                    )
                continue
            targets = self.parse_lhs_targets(a.left)
            if not targets:
                continue
            if len(targets) == 1:
                t = targets[0]
                if t.kind != "sig_slice":
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic LHS in continuous assign unsupported")
                self.comb_assigns.append(SliceAssign(t.key, t.hi, t.lo, a.right))
            else:
                total_w = sum(t.width for t in targets)
                pos = total_w
                for t in targets:
                    if t.kind != "sig_slice":
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic LHS in concat continuous assign unsupported")
                    rhi = pos - 1
                    rlo = pos - t.width
                    pos -= t.width
                    self.comb_assigns.append(SliceAssign(t.key, t.hi, t.lo, a.right, rhs_slice=(rhi, rlo)))

        for m in pending_proc_blocks:
            if m.procedureKind == ast.ProceduralBlockKind.Initial and self._is_statically_dead_stmt(m.body):
                continue
            self.has_drivers = True
            self.classify_proc_block(m)

        # Pass 4 (P0-7): resolve deferred Variable initializers after all drivers are known
        if pending_var_inits:
            driven_keys: set[str] = {sa.sig for sa in self.comb_assigns} | set(self.reg_names)
            for blk in self.comb_blocks:
                inner = blk.body.stmt if blk.body.kind == ast.StatementKind.Timed else blk.body
                driven_keys |= self.collect_assigned_vars(inner, include_mem=False)
            for ch in self.child_insts:
                for p_orig, p_dir, expr in ch.port_conns:
                    if p_dir != ast.ArgumentDirection.Out:
                        continue
                    target_expr = expr.left if expr.kind == ast.ExpressionKind.Assignment else expr
                    if target_expr.kind == ast.ExpressionKind.EmptyArgument:
                        continue
                    if p_orig in ch.child_emitter.scalar_arrays:
                        lhs_sl = self._resolve_sarr_slice(target_expr)
                        if lhs_sl is not None:
                            driven_keys.update(lhs_sl[1])
                        continue
                    for t in self.parse_lhs_targets(target_expr):
                        if t.kind == "sig_slice":
                            driven_keys.add(t.key)
            for key, w, init_expr, sarr_meta in pending_var_inits:
                if key not in driven_keys:
                    self.has_drivers = True
                    if sarr_meta is None:
                        self.comb_assigns.append(SliceAssign(key, w - 1, 0, init_expr))
                    else:
                        s_dims, s_idx, _s_ct = sarr_meta
                        self.comb_assigns.append(
                            SliceAssign(key, w - 1, 0, init_expr, sarr_rhs_dims=s_dims, sarr_rhs_idx=s_idx)
                        )
                else:
                    if sarr_meta is None:
                        iv = self.try_eval_const_int(init_expr, None)
                    else:
                        s_dims, s_idx, s_ct = sarr_meta
                        dummy_v = self._lower_sarr_elem_rhs(init_expr, s_dims, s_idx, s_ct, lambda *a: Val("UInt<1>(0)", 1, False), set(), False, None, None)
                        iv = 0 if re.fullmatch(r"(?:asSInt\()?UInt<\d+>\(0\)\)?", dummy_v.expr) else None
                    if iv == 0:
                        continue
                    fail(
                        "UNSUPPORTED_ERROR",
                        f"{self.fir_mod_name}: non-zero or non-constant variable initializer on driven variable '{key}' unsupported",
                    )

        # Blackbox check: non-empty output interface with zero internal drivers
        has_outputs = any(si.is_port and si.port_dir == "output" for si in self.sigs.values())
        if has_outputs and not self.has_drivers:
            fail("BLACKBOX_ERROR", f"{self.fir_mod_name}: module has output ports but no internal drivers (empty blackbox)")

        # Check memories have a module clock
        if self.mems and self.clock_name is None:
            fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: memory array exists without a single clock domain")

    # ---------- Bit-Order Normalization, Const Eval & For Unrolling ----------

    @staticmethod
    def _norm_bit(left: int, right: int, idx: int) -> int:
        return (idx - right) if left >= right else (right - idx)

    @staticmethod
    def _norm_range(left: int, right: int, sel_kind, lv: int, rv: int) -> tuple[int, int]:
        if left >= right:
            if sel_kind == ast.RangeSelectionKind.Simple:
                return max(lv, rv) - right, min(lv, rv) - right
            if sel_kind == ast.RangeSelectionKind.IndexedUp:
                lo = lv - right
                return lo + rv - 1, lo
            hi = lv - right
            return hi, hi - rv + 1
        # Ascending vector, e.g. [0:7] (0 is MSB, 7 is LSB)
        if sel_kind == ast.RangeSelectionKind.Simple:
            return right - min(lv, rv), right - max(lv, rv)
        if sel_kind == ast.RangeSelectionKind.IndexedUp:
            hi = right - lv
            return hi, hi - rv + 1
        lo = right - lv
        return lo + rv - 1, lo

    def _expr_uses_syms(self, expr, syms: set[object]) -> bool:
        if not syms or expr is None:
            return False
        stack = [expr]
        while stack:
            cur = stack.pop()
            if cur is None:
                continue
            k = cur.kind
            if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                if cur.symbol in syms:
                    return True
            elif k == ast.ExpressionKind.BinaryOp:
                stack.append(cur.right)
                stack.append(cur.left)
            elif k == ast.ExpressionKind.UnaryOp:
                stack.append(cur.operand)
            elif k == ast.ExpressionKind.ConditionalOp:
                stack.append(cur.right)
                stack.append(cur.left)
                for c in cur.conditions:
                    stack.append(c.expr)
            elif k == ast.ExpressionKind.Conversion:
                stack.append(cur.operand)
            elif k == ast.ExpressionKind.Concatenation:
                stack.extend(cur.operands)
            elif k == ast.ExpressionKind.Replication:
                stack.append(cur.concat)
                stack.append(cur.count)
            elif k == ast.ExpressionKind.RangeSelect:
                stack.append(cur.right)
                stack.append(cur.left)
                stack.append(cur.value)
            elif k == ast.ExpressionKind.ElementSelect:
                stack.append(cur.selector)
                stack.append(cur.value)
            elif k == ast.ExpressionKind.Call:
                stack.extend(cur.arguments)
        return False

    def try_eval_const_int(self, expr, loop_env: dict[object, int] | None = None, lval_int: int | None = None) -> int | None:
        if expr is None or expr.kind == ast.ExpressionKind.Invalid:
            return None
        k = expr.kind
        tw = int(expr.type.bitWidth) if getattr(expr.type, "isIntegral", False) else 0
        ts = bool(expr.type.isSigned) if getattr(expr.type, "isIntegral", False) else False

        if k == ast.ExpressionKind.IntegerLiteral:
            return self._svint_int(expr.value, ts)
        if k == ast.ExpressionKind.UnbasedUnsizedIntegerLiteral:
            if self._unbased_lit_is_ones(expr.value):
                return -1 if ts else ((1 << tw) - 1 if tw > 0 else 1)
            return 0
        if k == ast.ExpressionKind.StringLiteral:
            iv, _ = self._str_to_int(expr.value)
            return iv
        if k == ast.ExpressionKind.LValueReference:
            return lval_int
        if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            sym = expr.symbol
            if loop_env is not None and sym in loop_env:
                return loop_env[sym]
            if sym.kind in (ast.SymbolKind.Parameter, ast.SymbolKind.EnumValue):
                cv = sym.value
                if cv is not None and hasattr(cv.value, "hasUnknown"):
                    if not cv.value.hasUnknown or (self.x_assign == "0" and cv.value.countZs() == 0 and "?" not in str(cv.value)):
                        return self._svint_int(cv.value, ts)
                return None
            if self._const_sigs:
                skey = self._resolve_sig_key_opt(expr)
                if skey is not None and skey in self._const_sigs:
                    return self._const_sigs[skey]
            return None

        # Fast path: pyslang constant value when expression doesn't depend on loop_env overrides
        if not (loop_env and self._expr_uses_syms(expr, set(loop_env.keys()))) and lval_int is None:
            cv = expr.constant
            if cv is not None and hasattr(cv.value, "hasUnknown"):
                if cv.value.hasUnknown and not (self.x_assign == "0" and cv.value.countZs() == 0 and "?" not in str(cv.value)):
                    fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: 4-state constant '{cv.value}' is forbidden")
                if k == ast.ExpressionKind.Call and not expr.isSystemCall:
                    # Wait to verify function side-effects before folding at call site
                    return None
                return self._svint_int(cv.value, ts)

        if k == ast.ExpressionKind.Conversion:
            ov = self.try_eval_const_int(expr.operand, loop_env, lval_int)
            if ov is None:
                return None
            if tw > 0:
                u = ov & ((1 << tw) - 1)
                return (u - (1 << tw)) if (ts and (u & (1 << (tw - 1)))) else u
            return ov

        if k == ast.ExpressionKind.UnaryOp:
            ov = self.try_eval_const_int(expr.operand, loop_env, lval_int)
            if ov is None:
                return None
            op = expr.op
            if op == ast.UnaryOperator.Plus:
                return ov
            if op == ast.UnaryOperator.Minus:
                return -ov
            if op == ast.UnaryOperator.BitwiseNot:
                mask = (1 << tw) - 1 if tw > 0 else 0
                return (~ov) & mask
            if op == ast.UnaryOperator.LogicalNot:
                return 0 if ov != 0 else 1
            if op == ast.UnaryOperator.BitwiseAnd:
                opw = int(expr.operand.type.bitWidth)
                return 1 if ((ov & ((1 << opw) - 1)) == ((1 << opw) - 1)) else 0
            if op == ast.UnaryOperator.BitwiseOr:
                opw = int(expr.operand.type.bitWidth)
                return 1 if (ov & ((1 << opw) - 1)) != 0 else 0
            if op == ast.UnaryOperator.BitwiseXor:
                opw = int(expr.operand.type.bitWidth)
                return (ov & ((1 << opw) - 1)).bit_count() & 1
            if op == ast.UnaryOperator.BitwiseNand:
                opw = int(expr.operand.type.bitWidth)
                return 0 if ((ov & ((1 << opw) - 1)) == ((1 << opw) - 1)) else 1
            if op == ast.UnaryOperator.BitwiseNor:
                opw = int(expr.operand.type.bitWidth)
                return 0 if (ov & ((1 << opw) - 1)) != 0 else 1
            if op == ast.UnaryOperator.BitwiseXnor:
                opw = int(expr.operand.type.bitWidth)
                return ((ov & ((1 << opw) - 1)).bit_count() & 1) ^ 1
            return None

        if k == ast.ExpressionKind.BinaryOp:
            lv = self.try_eval_const_int(expr.left, loop_env, lval_int)
            rv = self.try_eval_const_int(expr.right, loop_env, lval_int)
            if lv is None or rv is None:
                return None
            op = expr.op
            if op == ast.BinaryOperator.Add:
                res = lv + rv
            elif op == ast.BinaryOperator.Subtract:
                res = lv - rv
            elif op == ast.BinaryOperator.Multiply:
                res = lv * rv
            elif op == ast.BinaryOperator.Divide:
                if rv == 0:
                    return 0
                res = int(abs(lv) // abs(rv)) * (-1 if (lv < 0) ^ (rv < 0) else 1)
            elif op == ast.BinaryOperator.Mod:
                if rv == 0:
                    return 0
                res = (abs(lv) % abs(rv)) * (-1 if lv < 0 else 1)
            elif op == ast.BinaryOperator.Power:
                if rv < 0:
                    return 0
                res = lv ** rv
            elif op in (ast.BinaryOperator.LogicalShiftLeft, ast.BinaryOperator.ArithmeticShiftLeft):
                res = lv << max(0, rv)
            elif op == ast.BinaryOperator.LogicalShiftRight:
                opw = int(expr.left.type.bitWidth)
                lu = lv & ((1 << opw) - 1) if opw > 0 else max(0, lv)
                res = lu >> max(0, rv)
            elif op == ast.BinaryOperator.ArithmeticShiftRight:
                res = lv >> max(0, rv)
            elif op == ast.BinaryOperator.BinaryAnd:
                res = lv & rv
            elif op == ast.BinaryOperator.BinaryOr:
                res = lv | rv
            elif op == ast.BinaryOperator.BinaryXor:
                res = lv ^ rv
            elif op == ast.BinaryOperator.BinaryXnor:
                res = ~(lv ^ rv)
            elif op == ast.BinaryOperator.LogicalAnd:
                return 1 if (lv != 0 and rv != 0) else 0
            elif op == ast.BinaryOperator.LogicalOr:
                return 1 if (lv != 0 or rv != 0) else 0
            elif op == ast.BinaryOperator.Equality:
                return 1 if lv == rv else 0
            elif op == ast.BinaryOperator.Inequality:
                return 1 if lv != rv else 0
            elif op == ast.BinaryOperator.LessThan:
                return 1 if lv < rv else 0
            elif op == ast.BinaryOperator.LessThanEqual:
                return 1 if lv <= rv else 0
            elif op == ast.BinaryOperator.GreaterThan:
                return 1 if lv > rv else 0
            elif op == ast.BinaryOperator.GreaterThanEqual:
                return 1 if lv >= rv else 0
            else:
                return None
            if tw > 0 and op not in (
                ast.BinaryOperator.LessThan, ast.BinaryOperator.LessThanEqual,
                ast.BinaryOperator.GreaterThan, ast.BinaryOperator.GreaterThanEqual,
                ast.BinaryOperator.Equality, ast.BinaryOperator.Inequality,
                ast.BinaryOperator.LogicalAnd, ast.BinaryOperator.LogicalOr,
            ):
                u = res & ((1 << tw) - 1)
                return (u - (1 << tw)) if (ts and (u & (1 << (tw - 1)))) else u
            return res

        if k == ast.ExpressionKind.ConditionalOp:
            c = self.try_eval_const_int(expr.conditions[0].expr, loop_env, lval_int)
            if c is None:
                return None
            return self.try_eval_const_int(expr.left if c != 0 else expr.right, loop_env, lval_int)

        if k == ast.ExpressionKind.MemberAccess and getattr(_canon_type(expr.value.type), "isIntegral", False):
            bv = self.try_eval_const_int(expr.value, loop_env, lval_int)
            if bv is None:
                return None
            off = int(expr.member.bitOffset)
            fw = int(_canon_type(expr.member.type).bitWidth)
            u = (bv >> off) & ((1 << fw) - 1)
            return (u - (1 << fw)) if (ts and fw > 0 and (u & (1 << (fw - 1)))) else u

        if k == ast.ExpressionKind.ElementSelect:
            carr = self._resolve_const_array_access(expr)
            if carr is not None:
                sym, dims, elem_ct, idx_exprs = carr
                idx_cs = [self.try_eval_const_int(ie, loop_env, lval_int) for ie in idx_exprs]
                if any(c is None for c in idx_cs):
                    return None
                flat = self._const_arr_flatten(sym.value.value)
                lin = _sarr_static_lin(dims, idx_cs)
                ew = int(elem_ct.bitWidth)
                if lin is None or lin >= len(flat):
                    return 0
                u = flat[lin] & ((1 << ew) - 1)
                return (u - (1 << ew)) if (ts and ew > 0 and (u & (1 << (ew - 1)))) else u

        if k == ast.ExpressionKind.ElementSelect and getattr(_canon_type(expr.value.type), "isIntegral", False):
            bv = self.try_eval_const_int(expr.value, loop_env, lval_int)
            sv = self.try_eval_const_int(expr.selector, loop_env, lval_int)
            if bv is None or sv is None:
                return None
            bct = _canon_type(expr.value.type)
            ew = _packed_elem_width(bct)
            bl, br = _type_range(bct)
            nb = self._norm_bit(bl, br, sv)
            if nb < 0 or (nb + 1) * ew > int(bct.bitWidth):
                return 0
            u = (bv >> (nb * ew)) & ((1 << ew) - 1)
            return (u - (1 << ew)) if (ts and ew > 0 and (u & (1 << (ew - 1)))) else u

        if k == ast.ExpressionKind.RangeSelect and getattr(_canon_type(expr.value.type), "isIntegral", False):
            bv = self.try_eval_const_int(expr.value, loop_env, lval_int)
            lv = self.try_eval_const_int(expr.left, loop_env, lval_int)
            rv = self.try_eval_const_int(expr.right, loop_env, lval_int)
            if bv is None or lv is None or rv is None:
                return None
            bct = _canon_type(expr.value.type)
            ew = _packed_elem_width(bct)
            bl, br = _type_range(bct)
            hi_e, lo_e = self._norm_range(bl, br, expr.selectionKind, lv, rv)
            lo = lo_e * ew
            hi = (hi_e + 1) * ew - 1
            w = hi - lo + 1
            return ((bv >> lo) & ((1 << w) - 1)) if lo >= 0 else (((bv << (-lo)) & ((1 << w) - 1)))

        if k in (
            ast.ExpressionKind.StructuredAssignmentPattern,
            ast.ExpressionKind.SimpleAssignmentPattern,
            ast.ExpressionKind.ReplicatedAssignmentPattern,
        ) and getattr(_canon_type(expr.type), "isIntegral", False):
            vals = []
            for e in expr.elements:
                ev = self.try_eval_const_int(e, loop_env, lval_int)
                if ev is None:
                    return None
                ew = int(_canon_type(e.type).bitWidth)
                vals.append((ev & ((1 << ew) - 1), ew))
            if k == ast.ExpressionKind.ReplicatedAssignmentPattern:
                cnt = self.try_eval_const_int(expr.count, loop_env, lval_int)
                if cnt is None:
                    return None
                vals = vals * cnt
            acc = 0
            for v_i, ew in vals:
                acc = (acc << ew) | v_i
            return acc

        return None

    def unroll_for_loop(self, stmt, outer_loop_env: dict[object, int] | None) -> tuple[list[dict[object, int]], dict[object, int], set[object]]:
        cur_env = dict(outer_loop_env) if outer_loop_env else {}
        ind_syms: set[object] = set()
        for lv in stmt.loopVars:
            ind_syms.add(lv)
            init_e = lv.initializer
            if init_e is not None and init_e.kind != ast.ExpressionKind.Invalid:
                iv = self.try_eval_const_int(init_e, cur_env)
                if iv is None:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-constant for-loop init for '{lv.name}'")
                cur_env[lv] = iv
            else:
                cur_env[lv] = 0
        for init_e in stmt.initializers:
            if init_e.kind == ast.ExpressionKind.Assignment and init_e.left.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                sym = init_e.left.symbol
                ind_syms.add(sym)
                old_v = cur_env.get(sym, 0)
                iv = self.try_eval_const_int(init_e.right, cur_env, lval_int=old_v)
                if iv is None:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-constant for-loop initializer")
                cur_env[sym] = iv
            else:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported for-loop initializer {init_e.kind}")

        iter_envs: list[dict[object, int]] = []
        while True:
            cond = self.try_eval_const_int(stmt.stopExpr, cur_env)
            if cond is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-constant for-loop bound")
            if cond == 0:
                break
            if len(iter_envs) >= MAX_FOR_UNROLL:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: for loop exceeds static unroll limit {MAX_FOR_UNROLL}")
            iter_envs.append(dict(cur_env))
            for st in stmt.steps:
                if st.kind == ast.ExpressionKind.Assignment and st.left.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                    sym = st.left.symbol
                    ind_syms.add(sym)
                    old_v = cur_env.get(sym, 0)
                    nv = self.try_eval_const_int(st.right, cur_env, lval_int=old_v)
                    if nv is None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-constant for-loop step")
                    cur_env[sym] = nv
                elif st.kind == ast.ExpressionKind.UnaryOp and st.op in (
                    ast.UnaryOperator.Preincrement, ast.UnaryOperator.Postincrement,
                    ast.UnaryOperator.Predecrement, ast.UnaryOperator.Postdecrement,
                ) and st.operand.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                    sym = st.operand.symbol
                    ind_syms.add(sym)
                    delta = 1 if st.op in (ast.UnaryOperator.Preincrement, ast.UnaryOperator.Postincrement) else -1
                    cur_env[sym] = cur_env.get(sym, 0) + delta
                else:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported for-loop step {st.kind}")
        return iter_envs, cur_env, ind_syms

    def _splice_bits(self, cur: Val, hi: int, lo: int, rhs: Val) -> Val:
        w = cur.width
        if hi < lo or lo < 0 or hi >= w:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: out-of-range slice [{hi}:{lo}] for width {w}")
        sw = hi - lo + 1
        rhs_u = self.as_uint(self.resize(rhs, sw, False))
        if hi == w - 1 and lo == 0:
            return self.resize(rhs_u, w, cur.signed)
        cur_u = self.as_uint(cur)
        parts = []
        if hi < w - 1:
            parts.append(f"bits({cur_u.expr}, {w - 1}, {hi + 1})")
        parts.append(rhs_u.expr)
        if lo > 0:
            parts.append(f"bits({cur_u.expr}, {lo - 1}, 0)")
        acc = parts[-1]
        for p in reversed(parts[:-1]):
            acc = f"cat({p}, {acc})"
        return Val(f"asSInt({acc})" if cur.signed else acc, w, cur.signed)

    def _dyn_shift_pad_coord(self, left: int, right: int, sel_kind, width_w: int, idx_v: Val) -> tuple[Val, bool]:
        """Compute signed shift offset in padded coords where original bit 0 sits at index (width_w - 1)."""
        desc = left >= right
        bias = (width_w - 1) if (
            (desc and sel_kind == ast.RangeSelectionKind.IndexedUp)
            or (not desc and sel_kind == ast.RangeSelectionKind.IndexedDown)
        ) else 0
        # Formula: desc -> idx - right + bias; asc -> right - idx + bias
        c_off = (bias - right) if desc else (right + bias)
        sw = max(idx_v.width + 2, abs(c_off).bit_length() + 2, (abs(left - right) + width_w + 2).bit_length() + 2)
        idx_s = self.resize(idx_v, sw, True)
        if c_off == 0:
            sh = idx_s if desc else Val(f"tail(neg({idx_s.expr}), 1)", sw, True)
        elif desc:
            if c_off > 0:
                sh = Val(f"asSInt(tail(add({idx_s.expr}, asSInt(UInt<{sw}>({c_off}))), 1))", sw, True)
            else:
                sh = Val(f"asSInt(tail(sub({idx_s.expr}, asSInt(UInt<{sw}>({-c_off}))), 1))", sw, True)
        else:
            sh = Val(f"asSInt(tail(sub(asSInt(UInt<{sw}>({c_off})), {idx_s.expr}), 1))", sw, True)
        # Note: result can be negative if signed index or non-zero offset
        can_neg = idx_v.signed or (c_off < 0) or (not desc)
        return sh, can_neg

    def _scale_shift_bits(self, sh_node: Val, elem_stride: int, emit_mports: bool) -> Val:
        if elem_stride <= 1:
            return sh_node
        if (elem_stride & (elem_stride - 1)) == 0:
            k = elem_stride.bit_length() - 1
            res = Val(f"shl({sh_node.expr}, {k})", sh_node.width + k, True)
        else:
            cw = elem_stride.bit_length() + 1
            res = Val(f"mul({sh_node.expr}, asSInt(UInt<{cw}>({elem_stride})))", sh_node.width + cw, True)
        return self.emit_node(self.fresh("_shb"), res) if emit_mports else res

    def _dyn_extract(
        self,
        bv: Val,
        left: int,
        right: int,
        sel_kind,
        width_w: int,
        idx_v: Val,
        emit_mports: bool,
        elem_stride: int = 1,
        sub_lo: int = 0,
        out_w: int | None = None,
        base_lo: int = 0,
        span_bits: int = 0,
    ) -> Val:
        if width_w <= 0:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-positive slice width {width_w}")
        bu = self.as_uint(bv)
        if span_bits > 0 and (base_lo > 0 or span_bits < bu.width):
            bu = Val(f"bits({bu.expr}, {base_lo + span_bits - 1}, {base_lo})", span_bits, False)
        n = bu.width
        w_bits = width_w * elem_stride
        res_w = out_w if out_w is not None else w_bits
        pad_tail = (width_w - 1) * elem_stride
        pad_bv = Val(f"cat({bu.expr}, UInt<{pad_tail}>(0))", n + pad_tail, False) if pad_tail > 0 else bu
        pad_w = n + pad_tail
        sh_e, can_neg = self._dyn_shift_pad_coord(left, right, sel_kind, width_w, idx_v)
        sh_e_node = self.emit_node(self.fresh("_dsh"), sh_e) if emit_mports else sh_e
        sh_b_node = self._scale_shift_bits(sh_e_node, elem_stride, emit_mports)
        sh_u = Val(f"asUInt({sh_b_node.expr})", sh_b_node.width, False)
        raw = f"dshr({pad_bv.expr}, {sh_u.expr})"
        need_hi = sub_lo + res_w - 1
        raw_padded = f"pad({raw}, {need_hi + 1})" if pad_w <= need_hi else raw
        extracted = f"bits({raw_padded}, {need_hi}, {sub_lo})"
        if can_neg:
            neg_cond = f"lt({sh_e_node.expr}, asSInt(UInt<{sh_e_node.width}>(0)))"
            return Val(f"mux({neg_cond}, UInt<{res_w}>(0), {extracted})", res_w, False)
        return Val(extracted, res_w, False)

    def _splice_dynamic(
        self,
        cur: Val,
        left: int,
        right: int,
        sel_kind,
        width_w: int,
        idx_v: Val,
        rhs: Val,
        elem_stride: int = 1,
        sub_lo: int = 0,
        out_w: int | None = None,
        base_lo: int = 0,
        span_bits: int = 0,
    ) -> Val:
        reg_lo = base_lo
        reg_w = span_bits if span_bits > 0 else cur.width
        region = cur if (reg_lo == 0 and reg_w == cur.width) else Val(f"bits({self.as_uint(cur).expr}, {reg_lo + reg_w - 1}, {reg_lo})", reg_w, False)
        n = region.width
        w_bits = width_w * elem_stride
        eff_w = out_w if out_w is not None else w_bits
        pad_tail = (width_w - 1) * elem_stride
        pad_w = n + pad_tail
        n_elems = abs(left - right) + 1
        pad_elems = n_elems + width_w - 1
        reg_u = self.as_uint(region)
        rhs_u = self.as_uint(self.resize(rhs, eff_w, False))
        sh_e, can_neg = self._dyn_shift_pad_coord(left, right, sel_kind, width_w, idx_v)
        sh_e_node = self.emit_node(self.fresh("_lsh"), sh_e)
        sh_b_node = self._scale_shift_bits(sh_e_node, elem_stride, True)
        sh_bits = max(1, (pad_w - 1).bit_length())
        sh_u_full = Val(f"asUInt({sh_b_node.expr})", sh_b_node.width, False)
        sh_clamped = f"bits({sh_u_full.expr}, {sh_bits - 1}, 0)" if sh_b_node.width > sh_bits else sh_u_full.expr
        sh_cnode = self.emit_node(self.fresh("_lsh_c"), Val(sh_clamped, sh_bits, False))
        base_mask_int = ((1 << eff_w) - 1) << sub_lo
        rhs_sub = f"cat({rhs_u.expr}, UInt<{sub_lo}>(0))" if sub_lo > 0 else rhs_u.expr
        rhs_sub_w = eff_w + sub_lo
        rhs_pad = f"pad({rhs_sub}, {pad_w})" if rhs_sub_w < pad_w else f"bits({rhs_sub}, {pad_w - 1}, 0)"
        mask_pad = f"bits(dshl(UInt<{pad_w}>({base_mask_int}), {sh_cnode.expr}), {pad_w - 1}, 0)"
        data_pad = f"bits(dshl({rhs_pad}, {sh_cnode.expr}), {pad_w - 1}, 0)"
        mask_raw = f"bits({mask_pad}, {pad_w - 1}, {pad_tail})" if pad_tail > 0 else mask_pad
        data_raw = f"bits({data_pad}, {pad_w - 1}, {pad_tail})" if pad_tail > 0 else data_pad
        in_hi = f"lt({sh_e_node.expr}, asSInt(UInt<{max(sh_e_node.width, pad_elems.bit_length() + 1)}>({pad_elems})))"
        if can_neg:
            in_lo = f"geq({sh_e_node.expr}, asSInt(UInt<{sh_e_node.width}>(0)))"
            in_range = f"and({in_lo}, {in_hi})"
        else:
            in_range = in_hi
        mask_node = self.emit_node(self.fresh("_lmask"), Val(f"mux({in_range}, {mask_raw}, UInt<{n}>(0))", n, False))
        data_node = self.emit_node(self.fresh("_ldata"), Val(data_raw, n, False))
        merged = f"or(and({reg_u.expr}, not({mask_node.expr})), and({data_node.expr}, {mask_node.expr}))"
        new_region = Val(merged, n, False)
        if reg_lo == 0 and reg_w == cur.width:
            return Val(f"asSInt({merged})" if cur.signed else merged, n, cur.signed)
        return self._splice_bits(cur, reg_lo + reg_w - 1, reg_lo, new_region)

    def _resolve_packed_path(
        self,
        expr,
        loop_env: dict[object, int] | None = None,
        stop_expr=None,
    ) -> tuple[object, dict | None]:
        """Walk nested MemberAccess/ElementSelect/RangeSelect on integral types.
        Returns (root_expr, info_dict) or (expr, None) if >1 dynamic dim or unsupported.
        info_dict:
          - static: {"dyn": False, "lo": int, "hi": int, "width": int}
          - dynamic: {"dyn": True, "dyn_left", "dyn_right", "sel_kind", "elem_stride",
                      "slice_elems", "idx_expr", "dyn_base_lo", "dyn_span", "sub_lo", "width"}
        """
        steps = []
        cur = expr
        while cur.kind in (ast.ExpressionKind.MemberAccess, ast.ExpressionKind.ElementSelect, ast.ExpressionKind.RangeSelect):
            if stop_expr is not None and cur is stop_expr:
                break
            if cur.kind != ast.ExpressionKind.MemberAccess and self._is_mem_select(cur) is not None:
                break
            bct = _canon_type(cur.value.type)
            if not getattr(bct, "isIntegral", False):
                break
            if cur.kind == ast.ExpressionKind.MemberAccess:
                off = int(cur.member.bitOffset)
                fw = int(_canon_type(cur.member.type).bitWidth)
                steps.append(("static", off, fw))
            elif cur.kind == ast.ExpressionKind.ElementSelect:
                ew = _packed_elem_width(bct)
                bl, br = _type_range(bct)
                idx_c = self.try_eval_const_int(cur.selector, loop_env)
                if idx_c is not None:
                    nb = self._norm_bit(bl, br, idx_c)
                    steps.append(("elem_c", nb, ew, bl, br, int(bct.bitWidth)))
                else:
                    steps.append(("dyn", bl, br, ast.RangeSelectionKind.IndexedUp, ew, 1, cur.selector, int(bct.bitWidth)))
            else:
                ew = _packed_elem_width(bct)
                bl, br = _type_range(bct)
                lv = self.try_eval_const_int(cur.left, loop_env)
                rv = self.try_eval_const_int(cur.right, loop_env)
                if lv is not None and rv is not None:
                    hi_e, lo_e = self._norm_range(bl, br, cur.selectionKind, lv, rv)
                    steps.append(("static", lo_e * ew, (hi_e - lo_e + 1) * ew))
                elif lv is None and cur.selectionKind in (ast.RangeSelectionKind.IndexedUp, ast.RangeSelectionKind.IndexedDown) and rv is not None:
                    steps.append(("dyn", bl, br, cur.selectionKind, ew, rv, cur.left, int(bct.bitWidth)))
                else:
                    return expr, None
            cur = cur.value

        steps.reverse()
        root_ct = _canon_type(cur.type)
        cur_w = int(root_ct.bitWidth) if getattr(root_ct, "isIntegral", False) else 0
        if not steps:
            return cur, {"dyn": False, "lo": 0, "hi": cur_w - 1, "width": cur_w}

        base_lo = 0
        dyn_info = None
        sub_lo = 0
        out_w = cur_w
        for st in steps:
            if st[0] == "static":
                _, off, fw = st
                if dyn_info is None:
                    base_lo += off
                    cur_w = fw
                else:
                    sub_lo += off
                    out_w = fw
            elif st[0] == "elem_c":
                _, nb, ew, bl, br, parent_w = st
                if nb < 0 or (nb + 1) * ew > parent_w:
                    return expr, None
                off = nb * ew
                if dyn_info is None:
                    base_lo += off
                    cur_w = ew
                else:
                    sub_lo += off
                    out_w = ew
            else:
                if dyn_info is not None:
                    return expr, None
                _, bl, br, sk, ew, slice_elems, idx_expr, span_bits = st
                dyn_info = {
                    "dyn": True,
                    "dyn_left": bl,
                    "dyn_right": br,
                    "sel_kind": sk,
                    "elem_stride": ew,
                    "slice_elems": slice_elems,
                    "idx_expr": idx_expr,
                    "dyn_base_lo": base_lo,
                    "dyn_span": span_bits,
                }
                sub_lo = 0
                out_w = slice_elems * ew

        if dyn_info is None:
            return cur, {"dyn": False, "lo": base_lo, "hi": base_lo + cur_w - 1, "width": cur_w}
        dyn_info["sub_lo"] = sub_lo
        dyn_info["width"] = out_w
        return cur, dyn_info

    # ---------- M3 Unpacked Scalar Arrays & Constant Array Helpers ----------

    def _alloc_scalar_array(
        self,
        key: str,
        dims: list[tuple[int, int]],
        elem_ct,
        is_port: bool = False,
        port_dir: str = "",
        sym=None,
    ) -> ScalarArrayInfo:
        if not getattr(elem_ct, "isIntegral", False):
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-integral unpacked array element '{key}' ({type(elem_ct).__name__}) unsupported")
        total = _sarr_total_elems(dims)
        if total > MAX_SCALAR_ARRAY:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unpacked array '{key}' ({total} elems) exceeds MAX_SCALAR_ARRAY ({MAX_SCALAR_ARRAY})")
        ew = int(elem_ct.bitWidth)
        esgn = bool(elem_ct.isSigned)
        el_l, el_r = _type_range(elem_ct)
        elem_keys: list[str] = []
        for i in range(total):
            ek = f"{key}__e{i}"
            fir_e = self.alloc_name(ek, preserve=(self.is_top and is_port))
            self.sigs[ek] = SigInfo(ek, fir_e, ew, esgn, el_l, el_r, is_port=is_port, port_dir=port_dir, sv_type=elem_ct)
            elem_keys.append(ek)
        sa = ScalarArrayInfo(
            name=key,
            dims=dims,
            elem_width=ew,
            elem_signed=esgn,
            elem_sv_type=elem_ct,
            elem_keys=elem_keys,
            is_port=is_port,
            port_dir=port_dir,
        )
        self.scalar_arrays[key] = sa
        if sym is not None:
            self.sym_to_sarr[sym] = key
        return sa

    def _collect_ineligible_mems(
        self,
        pending_unpacked: list[tuple[str, object, object]],
        pending_cont_assigns: list,
        pending_proc_blocks: list,
        pending_instances: list[tuple[str, ast.InstanceSymbol]],
    ) -> set[object]:
        arr_syms = {sym: ct for _k, sym, ct in pending_unpacked}
        ineligible: set[object] = set()
        sync_written: set[object] = set()
        for _k, sym, ct in pending_unpacked:
            dims, elem_ct = _unwrap_unpacked_dims(ct)
            if len(dims) != 1 or not getattr(elem_ct, "isIntegral", False) or sym.initializer is not None:
                ineligible.add(sym)

        def scan_expr(expr, in_lhs: bool, in_comb_or_rst: bool, elem_val_ok: bool) -> None:
            if expr is None:
                return
            stack = [(expr, in_lhs, in_comb_or_rst, elem_val_ok)]
            while stack:
                cur, lhs_f, cr_f, ev_ok = stack.pop()
                if cur is None:
                    continue
                k = cur.kind
                if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                    if cur.symbol in arr_syms:
                        if (not ev_ok) or (lhs_f and cr_f):
                            ineligible.add(cur.symbol)
                        elif lhs_f:
                            sync_written.add(cur.symbol)
                elif k == ast.ExpressionKind.ElementSelect:
                    stack.append((cur.value, lhs_f, cr_f, True))
                    stack.append((cur.selector, False, cr_f, False))
                elif k == ast.ExpressionKind.RangeSelect:
                    stack.append((cur.value, lhs_f, cr_f, False))
                    stack.append((cur.left, False, cr_f, False))
                    stack.append((cur.right, False, cr_f, False))
                elif k == ast.ExpressionKind.MemberAccess:
                    stack.append((cur.value, lhs_f, cr_f, False))
                elif k == ast.ExpressionKind.Assignment:
                    stack.append((cur.left, True, cr_f, False))
                    stack.append((cur.right, False, cr_f, False))
                elif k == ast.ExpressionKind.Conversion:
                    stack.append((cur.operand, lhs_f, cr_f, False))
                elif k == ast.ExpressionKind.Concatenation:
                    for o in cur.operands:
                        stack.append((o, lhs_f, cr_f, False))
                elif k == ast.ExpressionKind.Replication:
                    stack.append((cur.concat, False, cr_f, False))
                    stack.append((cur.count, False, cr_f, False))
                elif k == ast.ExpressionKind.UnaryOp:
                    stack.append((cur.operand, False, cr_f, False))
                elif k == ast.ExpressionKind.BinaryOp:
                    stack.append((cur.left, False, cr_f, False))
                    stack.append((cur.right, False, cr_f, False))
                elif k == ast.ExpressionKind.ConditionalOp:
                    stack.append((cur.left, False, cr_f, False))
                    stack.append((cur.right, False, cr_f, False))
                    for c in cur.conditions:
                        stack.append((c.expr, False, cr_f, False))
                elif k == ast.ExpressionKind.Call:
                    for a in cur.arguments:
                        stack.append((a, False, cr_f, False))
                elif k == ast.ExpressionKind.Inside:
                    stack.append((cur.left, False, cr_f, False))
                    for r in cur.rangeList:
                        stack.append((r, False, cr_f, False))
                elif k == ast.ExpressionKind.ValueRange:
                    stack.append((cur.left, False, cr_f, False))
                    stack.append((cur.right, False, cr_f, False))
                elif k in (
                    ast.ExpressionKind.StructuredAssignmentPattern,
                    ast.ExpressionKind.SimpleAssignmentPattern,
                    ast.ExpressionKind.ReplicatedAssignmentPattern,
                ):
                    for e in cur.elements:
                        stack.append((e, False, cr_f, False))
                    if k == ast.ExpressionKind.ReplicatedAssignmentPattern and getattr(cur, "count", None) is not None:
                        stack.append((cur.count, False, cr_f, False))

        def scan_stmt(stmt, in_comb_or_rst: bool) -> None:
            if stmt is None:
                return
            stack = [stmt]
            while stack:
                cur = stack.pop()
                if cur is None:
                    continue
                k = cur.kind
                if k == ast.StatementKind.List:
                    stack.extend(cur.list)
                elif k == ast.StatementKind.Block:
                    stack.append(cur.body)
                elif k == ast.StatementKind.Timed:
                    stack.append(cur.stmt)
                elif k == ast.StatementKind.VariableDeclaration:
                    if cur.symbol.initializer is not None and cur.symbol.initializer.kind != ast.ExpressionKind.Invalid:
                        scan_expr(cur.symbol.initializer, False, in_comb_or_rst, False)
                elif k == ast.StatementKind.ExpressionStatement:
                    scan_expr(cur.expr, False, in_comb_or_rst, False)
                elif k == ast.StatementKind.Return:
                    scan_expr(cur.expr, False, in_comb_or_rst, False)
                elif k == ast.StatementKind.ForLoop:
                    for v in cur.loopVars:
                        if v.initializer is not None and v.initializer.kind != ast.ExpressionKind.Invalid:
                            scan_expr(v.initializer, False, in_comb_or_rst, False)
                    for e in cur.initializers:
                        scan_expr(e, False, in_comb_or_rst, False)
                    scan_expr(cur.stopExpr, False, in_comb_or_rst, False)
                    for e in cur.steps:
                        scan_expr(e, False, in_comb_or_rst, False)
                    stack.append(cur.body)
                elif k == ast.StatementKind.ForeachLoop:
                    stack.append(cur.body)
                elif k == ast.StatementKind.Conditional:
                    for c in cur.conditions:
                        scan_expr(c.expr, False, in_comb_or_rst, False)
                    stack.append(cur.ifTrue)
                    stack.append(cur.ifFalse)
                elif k == ast.StatementKind.Case:
                    scan_expr(cur.expr, False, in_comb_or_rst, False)
                    for it in cur.items:
                        for e in it.expressions:
                            scan_expr(e, False, in_comb_or_rst, False)
                        stack.append(it.stmt)
                    stack.append(cur.defaultCase)

        for m in pending_cont_assigns:
            scan_expr(m.assignment, False, True, False)
        for _ik, inst_sym in pending_instances:
            for pc in inst_sym.portConnections:
                if pc.expression is not None and pc.expression.kind != ast.ExpressionKind.EmptyArgument:
                    ex = pc.expression
                    scan_expr(ex.left if ex.kind == ast.ExpressionKind.Assignment else ex, False, False, False)
        for subr in self.subroutines.values():
            scan_stmt(subr.body, True)
        for blk in pending_proc_blocks:
            is_comb = (
                blk.procedureKind == ast.ProceduralBlockKind.AlwaysComb
                or (blk.body.kind == ast.StatementKind.Timed and blk.body.timing.kind == ast.TimingControlKind.ImplicitEvent)
            )
            if is_comb or blk.body.kind != ast.StatementKind.Timed:
                scan_stmt(blk.body, True)
            else:
                inner = blk.body.stmt
                top = self.unwrap_single_block(inner)
                if top is not None and top.kind == ast.StatementKind.Conditional:
                    def has_loop(st) -> bool:
                        stk = [st]
                        while stk:
                            c = stk.pop()
                            if c is None:
                                continue
                            ck = c.kind
                            if ck in (ast.StatementKind.ForLoop, ast.StatementKind.ForeachLoop):
                                return True
                            if ck == ast.StatementKind.List:
                                stk.extend(c.list)
                            elif ck == ast.StatementKind.Block:
                                stk.append(c.body)
                            elif ck == ast.StatementKind.Conditional:
                                stk.append(c.ifTrue)
                                stk.append(c.ifFalse)
                        return False
                    is_rst_if = (
                        blk.body.timing.kind == ast.TimingControlKind.EventList
                        or (top.ifFalse is not None and has_loop(top.ifTrue))
                    )
                    if is_rst_if:
                        for c in top.conditions:
                            scan_expr(c.expr, False, False, False)
                        scan_stmt(top.ifTrue, True)
                        scan_stmt(top.ifFalse, False)
                        continue
                scan_stmt(inner, False)
        for _k, sym, ct in pending_unpacked:
            if sym not in sync_written and _sarr_total_elems(_unwrap_unpacked_dims(ct)[0]) <= MAX_SCALAR_ARRAY:
                ineligible.add(sym)
        return ineligible

    def _lookup_sarr_key(self, expr) -> str | None:
        if expr.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            return None
        sym = expr.symbol
        if sym in self.sym_to_sarr:
            return self.sym_to_sarr[sym]
        if expr.kind == ast.ExpressionKind.NamedValue and sym.name in self.scalar_arrays:
            return sym.name
        return None

    def _peel_sarr_access(self, expr) -> tuple[ScalarArrayInfo, list, object, object] | None:
        """Peel outer packed selects and unpacked ElementSelects down to a ScalarArrayInfo root.
        Returns (sa, idx_exprs_decl_order, leaf_elem_expr, root_expr) if all dims are indexed, else None.
        """
        chain = []
        cur = expr
        while cur.kind in (ast.ExpressionKind.MemberAccess, ast.ExpressionKind.ElementSelect, ast.ExpressionKind.RangeSelect):
            chain.append(cur)
            cur = cur.value
        key = self._lookup_sarr_key(cur)
        if key is None:
            return None
        sa = self.scalar_arrays[key]
        chain.reverse()
        nd = len(sa.dims)
        if len(chain) < nd:
            return None
        for i in range(nd):
            if chain[i].kind != ast.ExpressionKind.ElementSelect:
                return None
        idx_exprs = [chain[i].selector for i in range(nd)]
        leaf_expr = chain[nd - 1]
        return sa, idx_exprs, leaf_expr, cur

    def _resolve_sarr_slice(self, expr, loop_env: dict[object, int] | None = None) -> tuple[ScalarArrayInfo, list[str], list[tuple[int, int]]] | None:
        """Resolve a whole ScalarArrayInfo or statically-indexed sub-array slice."""
        idx_exprs = []
        cur = expr
        while cur.kind == ast.ExpressionKind.ElementSelect:
            idx_exprs.append(cur.selector)
            cur = cur.value
        key = self._lookup_sarr_key(cur)
        if key is None:
            return None
        sa = self.scalar_arrays[key]
        idx_exprs.reverse()
        if len(idx_exprs) >= len(sa.dims):
            return None
        if not idx_exprs:
            return sa, list(sa.elem_keys), list(sa.dims)
        base_lin = 0
        for d, ie in zip(sa.dims[:len(idx_exprs)], idx_exprs):
            iv = self.try_eval_const_int(ie, loop_env)
            if iv is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic sub-array slice on '{sa.name}' unsupported")
            pos = _sarr_pos(d, iv)
            if pos is None:
                return sa, [], list(sa.dims[len(idx_exprs):])
            base_lin = base_lin * _sarr_dim_size(d) + pos
        rem_dims = list(sa.dims[len(idx_exprs):])
        sub_sz = _sarr_total_elems(rem_dims)
        offset = base_lin * sub_sz
        return sa, sa.elem_keys[offset : offset + sub_sz], rem_dims

    def _signed_const_expr(self, val: int, sw: int) -> str:
        if val >= 0:
            return f"asSInt(UInt<{sw}>({val}))"
        return f"sub(asSInt(UInt<{sw}>(0)), asSInt(UInt<{sw}>({-val})))"

    def _sarr_dyn_lin_val(self, dims: list[tuple[int, int]], idx_vals: list[Val], emit_mports: bool) -> tuple[Val, Val]:
        total = _sarr_total_elems(dims)
        lin_w = max(1, (total - 1).bit_length())
        in_b: Val | None = None
        lin_v: Val | None = None
        for d, iv in zip(dims, idx_vals):
            l, r = d
            lo_b, hi_b = min(l, r), max(l, r)
            sz = hi_b - lo_b + 1
            sw = max(iv.width + (0 if iv.signed else 1), abs(lo_b).bit_length() + 2, abs(hi_b).bit_length() + 2, 2)
            is_v = self.resize(iv, sw, True)
            if emit_mports:
                is_v = self.emit_node(self.fresh("_sidx"), is_v)
            lo_s = self._signed_const_expr(lo_b, sw)
            hi_s = self._signed_const_expr(hi_b, sw)
            in_d_expr = f"and(geq({is_v.expr}, {lo_s}), leq({is_v.expr}, {hi_s}))"
            in_d = Val(in_d_expr, 1, False)
            if in_b is None:
                in_b = in_d
            else:
                in_b = Val(f"and({in_b.expr}, {in_d.expr})", 1, False)
            pos_s = f"sub({is_v.expr}, {lo_s})" if l <= r else f"sub({hi_s}, {is_v.expr})"
            pos_w = max(1, (sz - 1).bit_length())
            pos_u = Val(f"bits(asUInt({pos_s}), {pos_w - 1}, 0)", pos_w, False)
            pos_u = self.resize(pos_u, lin_w, False)
            if lin_v is None:
                lin_v = pos_u
            else:
                lin_expr = f"bits(add(mul({lin_v.expr}, UInt<{max(1, sz.bit_length())}>({sz})), {pos_u.expr}), {lin_w - 1}, 0)"
                lin_v = Val(lin_expr, lin_w, False)
            if emit_mports:
                lin_v = self.emit_node(self.fresh("_slin"), lin_v)
        assert lin_v is not None and in_b is not None
        if emit_mports:
            in_b = self.emit_node(self.fresh("_sinb"), in_b)
        return lin_v, in_b

    def _sarr_mux_read(
        self,
        name: str,
        elem_keys: list[str],
        dims: list[tuple[int, int]],
        elem_w: int,
        elem_sgn: bool,
        idx_exprs: list,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        loop_env: dict[object, int] | None,
        local_env: dict[object, Val] | None,
        fn_depth: int = 0,
    ) -> Val:
        idx_vals = [
            self.lower_expr(ie, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth)
            for ie in idx_exprs
        ]
        elem_vals = [read_fn(ek, elem_w - 1, 0, deps) for ek in elem_keys]
        if not emit_mports:
            return Val(f"@@sarr:{name}@@", elem_w, elem_sgn)
        lin_v, in_b = self._sarr_dyn_lin_val(dims, idx_vals, True)
        zlit = f"UInt<{elem_w}>(0)"
        acc = Val(f"asSInt({zlit})" if elem_sgn else zlit, elem_w, elem_sgn)
        for i, ev in enumerate(elem_vals):
            ev_r = self.resize(ev, elem_w, elem_sgn)
            cond_i = f"and({in_b.expr}, eq({lin_v.expr}, UInt<{lin_v.width}>({i})))"
            acc = self.emit_node(self.fresh("_srm"), Val(f"mux({cond_i}, {ev_r.expr}, {acc.expr})", elem_w, elem_sgn))
        return acc

    def _const_arr_flatten(self, cv_val, strict_x: bool = False) -> list[int]:
        out: list[int] = []
        stack = [cv_val]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                for item in reversed(cur):
                    stack.append(item)
            elif hasattr(cur, "value"):
                stack.append(cur.value)
            elif hasattr(cur, "hasUnknown"):
                out.append(self._svint_int(cur, False, strict_x=strict_x))
                if len(out) > MAX_CONST_ARRAY_MUX:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: constant array exceeds {MAX_CONST_ARRAY_MUX} elements")
            else:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported constant array element '{type(cur).__name__}'")
        return out

    def _resolve_const_array_access(self, expr) -> tuple[object, list[tuple[int, int]], object, list] | None:
        idx_exprs = []
        cur = expr
        while cur.kind == ast.ExpressionKind.ElementSelect:
            idx_exprs.append(cur.selector)
            cur = cur.value
        if cur.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            return None
        sym = cur.symbol
        if sym.kind != ast.SymbolKind.Parameter or sym.value is None:
            return None
        if not (getattr(sym.value, "isContainer", False) or isinstance(sym.value.value, list)):
            return None
        dims, elem_ct = _unwrap_unpacked_dims(sym.type)
        idx_exprs.reverse()
        if not dims or len(idx_exprs) != len(dims) or not getattr(elem_ct, "isIntegral", False):
            return None
        return sym, dims, elem_ct, idx_exprs

    def _lower_sarr_elem_rhs(
        self,
        rhs_expr,
        target_dims: list[tuple[int, int]],
        elem_idx: int,
        elem_ct,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        loop_env: dict[object, int] | None,
        local_env: dict[object, Val] | None,
        fn_depth: int = 0,
    ) -> Val:
        ew = int(elem_ct.bitWidth)
        esgn = bool(elem_ct.isSigned)
        k = rhs_expr.kind
        if k == ast.ExpressionKind.Conversion:
            return self._lower_sarr_elem_rhs(rhs_expr.operand, target_dims, elem_idx, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
        if k == ast.ExpressionKind.UnbasedUnsizedIntegerLiteral:
            fill = (1 << ew) - 1 if self._unbased_lit_is_ones(rhs_expr.value) else 0
            lit = f"UInt<{ew}>({fill})"
            return Val(f"asSInt({lit})" if esgn else lit, ew, esgn)
        if k == ast.ExpressionKind.ConditionalOp:
            cc = self.try_eval_const_int(rhs_expr.conditions[0].expr, loop_env)
            if cc is not None:
                br = rhs_expr.left if cc != 0 else rhs_expr.right
                return self._lower_sarr_elem_rhs(br, target_dims, elem_idx, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
            cval = self.to_bool(self.lower_expr(rhs_expr.conditions[0].expr, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth))
            lv = self._lower_sarr_elem_rhs(rhs_expr.left, target_dims, elem_idx, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
            rv = self._lower_sarr_elem_rhs(rhs_expr.right, target_dims, elem_idx, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
            return Val(f"mux({cval.expr}, {lv.expr}, {rv.expr})", ew, esgn)
        if k in (
            ast.ExpressionKind.StructuredAssignmentPattern,
            ast.ExpressionKind.SimpleAssignmentPattern,
        ):
            rem_dims = target_dims[1:]
            sub_sz = _sarr_total_elems(rem_dims) if rem_dims else 1
            pos = elem_idx // sub_sz
            if pos >= len(rhs_expr.elements):
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: assignment pattern size mismatch")
            el_e = rhs_expr.elements[pos]
            if not rem_dims:
                return self.resize(self.lower_expr(el_e, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth), ew, esgn)
            return self._lower_sarr_elem_rhs(el_e, rem_dims, elem_idx % sub_sz, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
        if k == ast.ExpressionKind.ReplicatedAssignmentPattern:
            cnt = self.try_eval_const_int(rhs_expr.count, loop_env)
            if cnt is None or cnt < 1:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: invalid replication count in array assignment pattern")
            rem_dims = target_dims[1:]
            sub_sz = _sarr_total_elems(rem_dims) if rem_dims else 1
            pat_span = len(rhs_expr.elements) * sub_sz
            local_i = elem_idx % pat_span
            el_e = rhs_expr.elements[local_i // sub_sz]
            if not rem_dims:
                return self.resize(self.lower_expr(el_e, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth), ew, esgn)
            return self._lower_sarr_elem_rhs(el_e, rem_dims, local_i % sub_sz, elem_ct, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
        if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            sym = rhs_expr.symbol
            if sym.kind == ast.SymbolKind.Parameter and sym.value is not None and (getattr(sym.value, "isContainer", False) or isinstance(sym.value.value, list)):
                flat = self._const_arr_flatten(sym.value.value)
                iv = flat[elem_idx] & ((1 << ew) - 1)
                lit = f"UInt<{ew}>({iv})"
                return Val(f"asSInt({lit})" if esgn else lit, ew, esgn)
        sl = self._resolve_sarr_slice(rhs_expr, loop_env)
        if sl is not None:
            _sa, src_keys, _rd = sl
            if elem_idx >= len(src_keys):
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: array slice copy size mismatch")
            return self.resize(read_fn(src_keys[elem_idx], ew - 1, 0, deps), ew, esgn)
        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported unpacked array RHS {k}")

    def _apply_sarr_dyn_write(
        self,
        t: LhsTarget,
        env_map: dict[str, Val],
        part_v: Val,
        read_fn,
        deps: set[tuple[str, int, int]],
        loop_env: dict[object, int] | None,
        local_env: dict[object, Val] | None,
        node_tag: str,
        default_val_fn,
    ) -> dict[str, Val]:
        sa = self.scalar_arrays[t.key]
        idx_vals = [self.lower_expr(ie, read_fn, deps, True, loop_env, local_env) for ie in t.sarr_idx_exprs]
        lin_v, in_b = self._sarr_dyn_lin_val(sa.dims, idx_vals, True)
        pv_node = self.emit_node(self.fresh("_swp"), part_v)
        sub = t.sarr_sub_info
        sub_idx_v = None
        if sub is not None and sub["dyn"]:
            sub_idx_v = self.emit_node(self.fresh("_swsi"), self.lower_expr(sub["idx_expr"], read_fn, deps, True, loop_env, local_env))
        out = dict(env_map)
        for i, ek in enumerate(sa.elem_keys):
            cur_v = out.get(ek, default_val_fn(ek))
            if sub is None or (not sub["dyn"] and sub["hi"] == sa.elem_width - 1 and sub["lo"] == 0):
                upd_v = self.resize(pv_node, sa.elem_width, sa.elem_signed)
            elif not sub["dyn"]:
                upd_v = self._splice_bits(cur_v, sub["hi"], sub["lo"], pv_node)
            else:
                upd_v = self._splice_dynamic(
                    cur_v, sub["dyn_left"], sub["dyn_right"], sub["sel_kind"], sub["slice_elems"], sub_idx_v, pv_node,
                    elem_stride=sub["elem_stride"], sub_lo=sub["sub_lo"], out_w=sub["width"],
                    base_lo=sub["dyn_base_lo"], span_bits=sub["dyn_span"],
                )
            cond_i = f"and({in_b.expr}, eq({lin_v.expr}, UInt<{lin_v.width}>({i})))"
            out[ek] = self.emit_node(self.fresh(f"_{self.sigs[ek].fir_name}_{node_tag}"), Val(f"mux({cond_i}, {upd_v.expr}, {cur_v.expr})", sa.elem_width, sa.elem_signed))
        return out

    def _extract_target_lval(
        self,
        t: LhsTarget,
        cur_v: Val | None,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        loop_env: dict[object, int] | None,
        local_env: dict[object, Val] | None,
        sarr_env: dict[str, Val] | None = None,
    ) -> Val | None:
        if t.kind == "sarr_dyn":
            sa = self.scalar_arrays[t.key]
            def eff_rf(ek: str, rhi: int, rlo: int, d: set[tuple[str, int, int]]) -> Val:
                if sarr_env is not None and ek in sarr_env:
                    ev = sarr_env[ek]
                    if rhi == sa.elem_width - 1 and rlo == 0:
                        return ev
                    return Val(f"bits({self.as_uint(ev).expr}, {rhi}, {rlo})", rhi - rlo + 1, False)
                return read_fn(ek, rhi, rlo, d)
            elem_v = self._sarr_mux_read(
                sa.name, sa.elem_keys, sa.dims, sa.elem_width, sa.elem_signed,
                t.sarr_idx_exprs, eff_rf, deps, emit_mports, loop_env, local_env,
            )
            sub = t.sarr_sub_info
            if sub is None:
                return elem_v
            if not sub["dyn"]:
                if sub["hi"] == elem_v.width - 1 and sub["lo"] == 0:
                    return elem_v
                return Val(f"bits({self.as_uint(elem_v).expr}, {sub['hi']}, {sub['lo']})", sub["width"], False)
            sub_idx_v = self.lower_expr(sub["idx_expr"], eff_rf, deps, emit_mports, loop_env, local_env)
            return self._dyn_extract(
                elem_v, sub["dyn_left"], sub["dyn_right"], sub["sel_kind"], sub["slice_elems"],
                sub_idx_v, emit_mports, elem_stride=sub["elem_stride"], sub_lo=sub["sub_lo"],
                out_w=sub["width"], base_lo=sub["dyn_base_lo"], span_bits=sub["dyn_span"],
            )
        if cur_v is None:
            return None
        if t.kind in ("sig_slice", "local_slice"):
            if t.hi == cur_v.width - 1 and t.lo == 0:
                return cur_v
            return Val(f"bits({self.as_uint(cur_v).expr}, {t.hi}, {t.lo})", t.width, False)
        idx_v = self.lower_expr(t.idx_expr, read_fn, deps, emit_mports, loop_env, local_env)
        sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
        return self._dyn_extract(
            cur_v, t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, emit_mports,
            elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
            base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
        )

    # ---------- Procedural Block Classification & Latch Check ----------

    def parse_lhs_targets(
        self,
        expr,
        loop_env: dict[object, int] | None = None,
        local_syms: set[object] | None = None,
    ) -> list[LhsTarget]:
        k = expr.kind
        if k == ast.ExpressionKind.Concatenation:
            res: list[LhsTarget] = []
            for op in expr.operands:
                res.extend(self.parse_lhs_targets(op, loop_env, local_syms))
            return res
        if k in (
            ast.ExpressionKind.NamedValue,
            ast.ExpressionKind.HierarchicalValue,
            ast.ExpressionKind.MemberAccess,
            ast.ExpressionKind.ElementSelect,
            ast.ExpressionKind.RangeSelect,
        ):
            sarr_acc = self._peel_sarr_access(expr)
            if sarr_acc is not None:
                sa, idx_exprs, leaf_expr, root_expr = sarr_acc
                idx_cs = [self.try_eval_const_int(ie, loop_env) for ie in idx_exprs]
                if all(c is not None for c in idx_cs):
                    lin = _sarr_static_lin(sa.dims, idx_cs)
                    if lin is None:
                        return []
                    ek = sa.elem_keys[lin]
                    if expr is leaf_expr:
                        return [LhsTarget("sig_slice", ek, root_expr.symbol, sa.elem_width - 1, 0, sa.elem_width)]
                    _r, sinfo = self._resolve_packed_path(expr, loop_env, stop_expr=leaf_expr)
                    if sinfo is None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported LHS packed suffix on '{sa.name}'")
                    if not sinfo["dyn"]:
                        return [LhsTarget("sig_slice", ek, root_expr.symbol, sinfo["hi"], sinfo["lo"], sinfo["width"])]
                    return [LhsTarget(
                        "sig_dyn", ek, root_expr.symbol,
                        width=sinfo["width"], sel_kind=sinfo["sel_kind"], idx_expr=sinfo["idx_expr"],
                        slice_width=sinfo["slice_elems"], elem_stride=sinfo["elem_stride"],
                        dyn_left=sinfo["dyn_left"], dyn_right=sinfo["dyn_right"],
                        dyn_base_lo=sinfo["dyn_base_lo"], dyn_span=sinfo["dyn_span"], sub_lo=sinfo["sub_lo"],
                    )]
                sub_info = None
                if expr is not leaf_expr:
                    _r, sub_info = self._resolve_packed_path(expr, loop_env, stop_expr=leaf_expr)
                    if sub_info is None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported LHS packed suffix on dynamic '{sa.name}'")
                return [LhsTarget(
                    "sarr_dyn", sa.name, root_expr.symbol,
                    width=(sa.elem_width if sub_info is None else sub_info["width"]),
                    sarr_idx_exprs=idx_exprs, sarr_sub_info=sub_info,
                )]
            root, info = self._resolve_packed_path(expr, loop_env)
            if info is None:
                # Fallback: check single-level out-of-bounds static select on NamedValue
                if k == ast.ExpressionKind.ElementSelect and expr.value.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                    base = expr.value
                    sym = base.symbol
                    is_local = (local_syms is not None and sym in local_syms)
                    nm = sym.name if is_local else self._resolve_sig_key(base)
                    l_idx, r_idx = _type_range(sym.type) if is_local else (self.sigs[nm].left, self.sigs[nm].right)
                    idx_c = self.try_eval_const_int(expr.selector, loop_env)
                    if idx_c is not None and _packed_elem_width(base.type) == 1:
                        norm = self._norm_bit(l_idx, r_idx, idx_c)
                        return [LhsTarget("local_slice" if is_local else "sig_slice", nm, sym, norm, norm, 1)]
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported LHS expression {k}")
            if root.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported LHS base {type(root).__name__}")
            sym = root.symbol
            is_local = (local_syms is not None and sym in local_syms)
            nm = sym.name if is_local else self._resolve_sig_key(root)
            if not info["dyn"]:
                return [LhsTarget("local_slice" if is_local else "sig_slice", nm, sym, info["hi"], info["lo"], info["width"])]
            return [LhsTarget(
                "local_dyn" if is_local else "sig_dyn",
                nm, sym,
                width=info["width"],
                sel_kind=info["sel_kind"],
                idx_expr=info["idx_expr"],
                slice_width=info["slice_elems"],
                elem_stride=info["elem_stride"],
                dyn_left=info["dyn_left"],
                dyn_right=info["dyn_right"],
                dyn_base_lo=info["dyn_base_lo"],
                dyn_span=info["dyn_span"],
                sub_lo=info["sub_lo"],
            )]
        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported LHS expression {k}")

    def parse_lhs_target(self, expr, loop_env: dict[object, int] | None = None) -> tuple[str, int, int]:
        targets = self.parse_lhs_targets(expr, loop_env)
        if len(targets) != 1 or targets[0].kind != "sig_slice":
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: expected single static LHS target, got {expr.kind}")
        t = targets[0]
        return t.key, t.hi, t.lo

    def extract_cond_sig_polarity(self, expr) -> tuple[str | None, bool]:
        while expr.kind == ast.ExpressionKind.Conversion:
            expr = expr.operand
        if expr.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            return self._resolve_sig_key_opt(expr), True
        if expr.kind == ast.ExpressionKind.UnaryOp and expr.op in (
            ast.UnaryOperator.LogicalNot,
            ast.UnaryOperator.BitwiseNot,
        ):
            inner = expr.operand
            while inner.kind == ast.ExpressionKind.Conversion:
                inner = inner.operand
            if inner.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                return self._resolve_sig_key_opt(inner), False
        if expr.kind == ast.ExpressionKind.BinaryOp and expr.op == ast.BinaryOperator.Equality:
            l, r = expr.left, expr.right
            while l.kind == ast.ExpressionKind.Conversion:
                l = l.operand
            while r.kind == ast.ExpressionKind.Conversion:
                r = r.operand
            if l.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue) and r.constant is not None:
                return self._resolve_sig_key_opt(l), self.svint_to_int(r.constant.value, False) != 0
        return None, True

    def unwrap_single_block(self, stmt):
        while stmt is not None and stmt.kind == ast.StatementKind.Block:
            stmt = stmt.body
        if stmt is not None and stmt.kind == ast.StatementKind.List and len(stmt.list) == 1:
            return self.unwrap_single_block(stmt.list[0])
        return stmt

    def flatten_stmts(self, stmt) -> list:
        if stmt is None:
            return []
        if stmt.kind == ast.StatementKind.Empty:
            return []
        if stmt.kind == ast.StatementKind.Block:
            return self.flatten_stmts(stmt.body)
        if stmt.kind == ast.StatementKind.List:
            res = []
            for s in stmt.list:
                res.extend(self.flatten_stmts(s))
            return res
        return [stmt]

    def _is_mem_select(self, expr) -> str | None:
        if expr.kind == ast.ExpressionKind.ElementSelect:
            nm = self._resolve_sig_key_opt(expr.value)
            if nm is not None and nm in self.mems:
                return nm
        return None

    def _parse_mem_lhs(self, expr, loop_env: dict[object, int] | None = None) -> tuple[str, object, int, int] | None:
        mem_nm = self._is_mem_select(expr)
        if mem_nm is not None:
            mi = self.mems[mem_nm]
            return mem_nm, expr.selector, mi.elem_width - 1, 0
        if expr.kind in (ast.ExpressionKind.RangeSelect, ast.ExpressionKind.ElementSelect, ast.ExpressionKind.MemberAccess):
            root, info = self._resolve_packed_path(expr, loop_env)
            mem_nm = self._is_mem_select(root)
            if mem_nm is not None:
                if info is None or info["dyn"]:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic slice write on memory '{mem_nm}' unsupported")
                return mem_nm, root.selector, info["hi"], info["lo"]
            if expr.kind == ast.ExpressionKind.RangeSelect:
                mem_nm = self._is_mem_select(expr.value)
                if mem_nm is not None:
                    lv = self.try_eval_const_int(expr.left, loop_env)
                    rv = self.try_eval_const_int(expr.right, loop_env)
                    if lv is None or rv is None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic slice write on memory '{mem_nm}' unsupported")
                    ew = _packed_elem_width(expr.value.type)
                    el, er = _type_range(expr.value.type)
                    hi_e, lo_e = self._norm_range(el, er, expr.selectionKind, lv, rv)
                    return mem_nm, expr.value.selector, (hi_e + 1) * ew - 1, lo_e * ew
            if expr.kind == ast.ExpressionKind.ElementSelect:
                mem_nm = self._is_mem_select(expr.value)
                if mem_nm is not None:
                    idx = self.try_eval_const_int(expr.selector, loop_env)
                    if idx is None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic bit-select write on memory '{mem_nm}' unsupported")
                    ew = _packed_elem_width(expr.value.type)
                    el, er = _type_range(expr.value.type)
                    nb = self._norm_bit(el, er, idx)
                    return mem_nm, expr.value.selector, (nb + 1) * ew - 1, nb * ew
        return None

    def _expr_addr_key(self, expr, loop_env: dict[object, int] | None = None) -> str:
        while expr.kind == ast.ExpressionKind.Conversion:
            expr = expr.operand
        cv = self.try_eval_const_int(expr, loop_env)
        if cv is not None:
            w = int(expr.type.bitWidth) if getattr(expr.type, "isIntegral", False) else 32
            return f"const:{w}:{cv & ((1 << max(1, w)) - 1)}"
        k = expr.kind
        if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            return f"sig:{self._resolve_sig_key(expr)}"
        if k == ast.ExpressionKind.UnaryOp:
            return f"u({expr.op},{self._expr_addr_key(expr.operand, loop_env)})"
        if k == ast.ExpressionKind.BinaryOp:
            return f"b({expr.op},{self._expr_addr_key(expr.left, loop_env)},{self._expr_addr_key(expr.right, loop_env)})"
        if k == ast.ExpressionKind.ElementSelect:
            return f"el({self._expr_addr_key(expr.value, loop_env)},{self._expr_addr_key(expr.selector, loop_env)})"
        if k == ast.ExpressionKind.RangeSelect:
            return f"rs({expr.selectionKind},{self._expr_addr_key(expr.value, loop_env)},{self._expr_addr_key(expr.left, loop_env)},{self._expr_addr_key(expr.right, loop_env)})"
        if k == ast.ExpressionKind.Concatenation:
            return f"cat({','.join(self._expr_addr_key(o, loop_env) for o in expr.operands)})"
        return f"opaque:{self.fresh('__ak')}"

    def classify_proc_block(self, blk: ast.ProceduralBlockSymbol) -> None:
        if blk.procedureKind == ast.ProceduralBlockKind.AlwaysLatch:
            fail("LATCH_ERROR", f"{self.fir_mod_name}: always_latch block is forbidden")
        if blk.procedureKind == ast.ProceduralBlockKind.Initial:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: initial block is unsupported")

        self.check_stmt_4state(blk.body)

        if blk.procedureKind == ast.ProceduralBlockKind.AlwaysComb:
            self.check_comb_latches(blk.body)
            self.comb_blocks.append(blk)
            return

        if blk.body.kind != ast.StatementKind.Timed:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: procedural block without timing control")

        timing = blk.body.timing
        inner_stmt = blk.body.stmt
        if timing.kind == ast.TimingControlKind.ImplicitEvent:
            self.check_comb_latches(inner_stmt)
            self.comb_blocks.append(blk)
            return

        events = []
        if timing.kind == ast.TimingControlKind.SignalEvent:
            events = [(timing.edge, timing.expr)]
        elif timing.kind == ast.TimingControlKind.EventList:
            events = [(e.edge, e.expr) for e in timing.events]
        else:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported timing control {timing.kind}")

        ev_info = []
        for edge, ev_expr in events:
            if ev_expr.kind not in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: complex sensitivity expression unsupported")
            ev_info.append((edge, self._resolve_sig_key(ev_expr)))

        top_stmt = self.unwrap_single_block(inner_stmt)
        clk_sig = None
        spec = RegResetSpec(kind="none")

        if len(ev_info) == 1:
            clk_edge, clk_sig = ev_info[0]
            if clk_edge != ast.EdgeKind.PosEdge:
                fail(
                    "MULTI_CLK_ERROR",
                    f"{self.fir_mod_name}: non-posedge clock '{clk_sig}' ({clk_edge}) is forbidden",
                )
            if top_stmt is not None and top_stmt.kind == ast.StatementKind.Conditional:
                rst_sig, active_high = self.extract_cond_sig_polarity(top_stmt.conditions[0].expr)
                if rst_sig is not None and rst_sig in self.sigs and self.sigs[rst_sig].is_port:
                    res_init = self._extract_const_assigns_ex(top_stmt.ifTrue)
                    if res_init is not None:
                        rst_inits, rst_slice_inits = res_init
                        spec = RegResetSpec(
                            kind="sync_high" if active_high else "sync_low",
                            rst_sig=rst_sig,
                            rst_active_high=active_high,
                            rst_stmts=self.flatten_stmts(top_stmt.ifTrue),
                            norm_stmts=self.flatten_stmts(top_stmt.ifFalse),
                            init_vals=rst_inits,
                            slice_inits=rst_slice_inits,
                        )
        elif len(ev_info) == 2:
            if top_stmt is None or top_stmt.kind != ast.StatementKind.Conditional:
                fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: 2-event always block without top-level async reset if")
            rst_sig, active_high = self.extract_cond_sig_polarity(top_stmt.conditions[0].expr)
            want_rst_edge = ast.EdgeKind.PosEdge if active_high else ast.EdgeKind.NegEdge
            matched = [(e, s) for (e, s) in ev_info if s == rst_sig and e == want_rst_edge]
            others = [(e, s) for (e, s) in ev_info if not (s == rst_sig and e == want_rst_edge)]
            if len(matched) != 1 or len(others) != 1:
                fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: invalid clock/reset event list {ev_info}")
            clk_edge, clk_sig = others[0]
            if clk_edge != ast.EdgeKind.PosEdge:
                fail(
                    "MULTI_CLK_ERROR",
                    f"{self.fir_mod_name}: non-posedge clock '{clk_sig}' ({clk_edge}) is forbidden",
                )
            res_init = self._extract_const_assigns_ex(top_stmt.ifTrue)
            if res_init is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: async reset branch must assign constants")
            rst_inits, rst_slice_inits = res_init
            spec = RegResetSpec(
                kind="async",
                rst_sig=rst_sig,
                rst_active_high=active_high,
                rst_stmts=self.flatten_stmts(top_stmt.ifTrue),
                norm_stmts=self.flatten_stmts(top_stmt.ifFalse),
                init_vals=rst_inits,
                slice_inits=rst_slice_inits,
            )
        else:
            fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: unsupported sensitivity event count {len(ev_info)}")

        self._register_clock(clk_sig)

        assigned = self.collect_assigned_vars(inner_stmt, include_mem=False)
        for v in assigned:
            self.sigs[v].is_reg = True
            self.reg_names.add(v)

        self.seq_blocks.append((blk, clk_sig, spec))

    def collect_assigned_vars(
        self,
        stmt,
        include_mem: bool = False,
        loop_env: dict[object, int] | None = None,
        local_syms: set[object] | None = None,
    ) -> set[str]:
        res: set[str] = set()
        if stmt is None:
            return res
        # Explicit stack frames: ("stmt", s, env, locals) or ("list", items, idx, env, locals)
        # Keep sequential env propagation for Block/List containing ForLoop.
        base_env = dict(loop_env) if loop_env else {}
        base_locals = set(local_syms) if local_syms else set()
        ind_seen: set[object] = set()
        stack: list[tuple] = [("stmt", stmt, base_env, base_locals)]
        while stack:
            frame = stack.pop()
            tag = frame[0]
            if tag == "list":
                _, items, idx, env, locs = frame
                if idx >= len(items):
                    continue
                cur = items[idx]
                if cur is None or cur.kind == ast.StatementKind.Empty:
                    stack.append(("list", items, idx + 1, env, locs))
                    continue
                if cur.kind == ast.StatementKind.VariableDeclaration:
                    locs2 = set(locs)
                    locs2.add(cur.symbol)
                    stack.append(("list", items, idx + 1, env, locs2))
                    continue
                if cur.kind == ast.StatementKind.ForLoop:
                    iter_envs, final_env, inds = self.unroll_for_loop(cur, env)
                    ind_seen |= inds
                    stack.append(("list", items, idx + 1, final_env, locs))
                    for ie in reversed(iter_envs):
                        stack.append(("stmt", cur.body, ie, locs))
                    continue
                if cur.kind == ast.StatementKind.ForeachLoop:
                    iter_envs, inds = self._unroll_foreach_loop(cur, env)
                    ind_seen |= inds
                    stack.append(("list", items, idx + 1, env, locs))
                    for ie in reversed(iter_envs):
                        stack.append(("stmt", cur.body, ie, locs))
                    continue
                stack.append(("list", items, idx + 1, env, locs))
                stack.append(("stmt", cur, env, locs))
                continue

            _, cur, env, locs = frame
            if cur is None or cur.kind == ast.StatementKind.Empty:
                continue
            k = cur.kind
            if k == ast.StatementKind.List:
                stack.append(("list", list(cur.list), 0, env, locs))
            elif k == ast.StatementKind.Block:
                stack.append(("stmt", cur.body, env, set(locs)))
            elif k == ast.StatementKind.Timed:
                stack.append(("stmt", cur.stmt, env, locs))
            elif k == ast.StatementKind.VariableDeclaration:
                pass
            elif k == ast.StatementKind.ForLoop:
                iter_envs, _, inds = self.unroll_for_loop(cur, env)
                ind_seen |= inds
                for ie in reversed(iter_envs):
                    stack.append(("stmt", cur.body, ie, locs))
            elif k == ast.StatementKind.ForeachLoop:
                iter_envs, inds = self._unroll_foreach_loop(cur, env)
                ind_seen |= inds
                for ie in reversed(iter_envs):
                    stack.append(("stmt", cur.body, ie, locs))
            elif k == ast.StatementKind.ExpressionStatement:
                if cur.expr.kind == ast.ExpressionKind.Assignment:
                    mem_lhs = self._parse_mem_lhs(cur.expr.left, env)
                    if mem_lhs is not None:
                        if include_mem:
                            res.add(mem_lhs[0])
                    else:
                        lhs_sl = self._resolve_sarr_slice(cur.expr.left, env)
                        if lhs_sl is not None:
                            res.update(lhs_sl[1])
                        else:
                            for t in self.parse_lhs_targets(cur.expr.left, env, locs):
                                if t.kind == "sarr_dyn":
                                    res.update(self.scalar_arrays[t.key].elem_keys)
                                elif t.kind in ("sig_slice", "sig_dyn") and t.sym not in ind_seen:
                                    res.add(t.key)
            elif k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(cur.conditions[0].expr, env) if len(cur.conditions) == 1 else None
                if cc is not None:
                    br = cur.ifTrue if cc != 0 else cur.ifFalse
                    if br is not None:
                        stack.append(("stmt", br, env, locs))
                else:
                    if cur.ifFalse is not None:
                        stack.append(("stmt", cur.ifFalse, env, locs))
                    if cur.ifTrue is not None:
                        stack.append(("stmt", cur.ifTrue, env, locs))
            elif k == ast.StatementKind.Case:
                if cur.defaultCase is not None:
                    stack.append(("stmt", cur.defaultCase, env, locs))
                for it in reversed(cur.items):
                    stack.append(("stmt", it.stmt, env, locs))
        return res

    def _extract_const_assigns_ex(
        self, stmt
    ) -> tuple[dict[str, Val], dict[tuple[str, int, int], Val]] | None:
        inits: dict[str, Val] = {}
        slice_inits: dict[tuple[str, int, int], Val] = {}
        for s in self.flatten_stmts(stmt):
            if s.kind != ast.StatementKind.ExpressionStatement or s.expr.kind != ast.ExpressionKind.Assignment:
                return None
            if self._parse_mem_lhs(s.expr.left) is not None:
                return None
            lhs_sl = self._resolve_sarr_slice(s.expr.left)
            if lhs_sl is not None:
                sa_l, tgt_keys, tgt_dims = lhs_sl
                for i, ek in enumerate(tgt_keys):
                    ev = self._lower_sarr_elem_rhs(
                        s.expr.right, tgt_dims, i, sa_l.elem_sv_type,
                        lambda *a: Val("@@nonconst@@", 1, False), set(), False, None, None,
                    )
                    m = re.fullmatch(r"(?:asSInt\()?UInt<\d+>\((\d+)\)\)?", ev.expr)
                    if not m:
                        return None
                    inits[ek] = Val(f"UInt<{sa_l.elem_width}>({int(m.group(1))})", sa_l.elem_width, False)
                continue
            targets = self.parse_lhs_targets(s.expr.left)
            if not targets:
                continue
            cv = self.try_eval_const_int(s.expr.right, None)
            if cv is None:
                return None
            total_w = sum(t.width for t in targets)
            pos = total_w
            for t in targets:
                if t.kind != "sig_slice":
                    return None
                si = self.sigs[t.key]
                pos -= t.width
                part_v = (cv >> pos) & ((1 << t.width) - 1)
                if t.hi != si.width - 1 or t.lo != 0:
                    slice_inits[(t.key, t.hi, t.lo)] = Val(f"UInt<{t.width}>({part_v})", t.width, False)
                else:
                    inits[t.key] = Val(f"UInt<{si.width}>({part_v})", si.width, False)
        return inits, slice_inits

    def extract_const_assigns(self, stmt) -> dict[str, Val] | None:
        res = self._extract_const_assigns_ex(stmt)
        if res is None:
            return None
        inits, slice_inits = res
        return None if slice_inits else inits

    def check_comb_latches(self, stmt) -> None:
        def analyze(s, env: dict[object, int], locs: set[object]) -> tuple[dict[str, int], dict[str, int], dict[object, int]]:
            if s is None or s.kind == ast.StatementKind.Empty:
                return {}, {}, env
            k = s.kind
            if k == ast.StatementKind.Block:
                m, y, _ = analyze(s.body, dict(env), set(locs))
                return m, y, env
            if k == ast.StatementKind.List:
                must: dict[str, int] = {}
                may: dict[str, int] = {}
                cur_env = dict(env)
                cur_locs = set(locs)
                for item in s.list:
                    if item is not None and item.kind == ast.StatementKind.VariableDeclaration:
                        cur_locs.add(item.symbol)
                        continue
                    im, iy, cur_env = analyze(item, cur_env, cur_locs)
                    for sig, mask in im.items():
                        must[sig] = must.get(sig, 0) | mask
                    for sig, mask in iy.items():
                        may[sig] = may.get(sig, 0) | mask
                return must, may, cur_env
            if k == ast.StatementKind.VariableDeclaration:
                return {}, {}, env
            if k == ast.StatementKind.ForLoop:
                iter_envs, final_env, _ = self.unroll_for_loop(s, env)
                must: dict[str, int] = {}
                may: dict[str, int] = {}
                for ie in iter_envs:
                    im, iy, _ = analyze(s.body, ie, locs)
                    for sig, mask in im.items():
                        must[sig] = must.get(sig, 0) | mask
                    for sig, mask in iy.items():
                        may[sig] = may.get(sig, 0) | mask
                return must, may, final_env
            if k == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(s, env)
                must: dict[str, int] = {}
                may: dict[str, int] = {}
                for ie in iter_envs:
                    im, iy, _ = analyze(s.body, ie, locs)
                    for sig, mask in im.items():
                        must[sig] = must.get(sig, 0) | mask
                    for sig, mask in iy.items():
                        may[sig] = may.get(sig, 0) | mask
                return must, may, env
            if k == ast.StatementKind.ExpressionStatement:
                if s.expr.kind == ast.ExpressionKind.Assignment:
                    mem_lhs = self._parse_mem_lhs(s.expr.left, env)
                    if mem_lhs is not None:
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: combinational write to memory '{mem_lhs[0]}' is forbidden")
                    lhs_sl = self._resolve_sarr_slice(s.expr.left, env)
                    if lhs_sl is not None:
                        sa_l, tgt_keys, _td = lhs_sl
                        full_m = (1 << sa_l.elem_width) - 1
                        must = {ek: full_m for ek in tgt_keys}
                        may = {ek: full_m for ek in tgt_keys}
                        return must, may, env
                    must = {}
                    may = {}
                    for t in self.parse_lhs_targets(s.expr.left, env, locs):
                        if t.kind == "sig_slice":
                            mask = ((1 << (t.hi - t.lo + 1)) - 1) << t.lo
                            must[t.key] = must.get(t.key, 0) | mask
                            may[t.key] = may.get(t.key, 0) | mask
                        elif t.kind == "sig_dyn":
                            si = self.sigs[t.key]
                            full_m = (1 << si.width) - 1
                            may[t.key] = may.get(t.key, 0) | full_m
                        elif t.kind == "sarr_dyn":
                            sa_d = self.scalar_arrays[t.key]
                            full_m = (1 << sa_d.elem_width) - 1
                            for ek in sa_d.elem_keys:
                                may[ek] = may.get(ek, 0) | full_m
                    return must, may, env
                return {}, {}, env
            if k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(s.conditions[0].expr, env) if len(s.conditions) == 1 else None
                if cc is not None:
                    br = s.ifTrue if cc != 0 else s.ifFalse
                    m, y, _ = analyze(br, dict(env), locs)
                    return m, y, env
                tm, ty, _ = analyze(s.ifTrue, dict(env), locs)
                fm, fy, _ = analyze(s.ifFalse, dict(env), locs)
                all_may = set(ty) | set(fy)
                must = {sig: (tm.get(sig, 0) & fm.get(sig, 0)) for sig in (set(tm) & set(fm))}
                may = {sig: (ty.get(sig, 0) | fy.get(sig, 0)) for sig in all_may}
                return must, may, env
            if k == ast.StatementKind.Case:
                may_all: dict[str, int] = {}
                branch_musts: list[dict[str, int]] = []
                covered_vals: set[int] = set()
                for it in s.items:
                    bm, by, _ = analyze(it.stmt, dict(env), locs)
                    branch_musts.append(bm)
                    for sig, mask in by.items():
                        may_all[sig] = may_all.get(sig, 0) | mask
                    for ce in it.expressions:
                        cv = self.try_eval_const_int(ce, env)
                        if cv is not None:
                            covered_vals.add(cv & ((1 << int(ce.type.bitWidth)) - 1))
                has_default = s.defaultCase is not None
                ew = int(s.expr.type.bitWidth)
                exhaustive = has_default or (ew <= 12 and len(covered_vals) == (1 << ew))
                if has_default:
                    dm, dy, _ = analyze(s.defaultCase, dict(env), locs)
                    branch_musts.append(dm)
                    for sig, mask in dy.items():
                        may_all[sig] = may_all.get(sig, 0) | mask
                must_all: dict[str, int] = {}
                if exhaustive and branch_musts:
                    for sig in may_all:
                        acc = branch_musts[0].get(sig, 0)
                        for bm in branch_musts[1:]:
                            acc &= bm.get(sig, 0)
                        if acc:
                            must_all[sig] = acc
                return must_all, may_all, env
            return {}, {}, env

        must, may, _ = analyze(stmt, {}, set())
        unassigned = []
        for sig in sorted(may):
            full_m = (1 << self.sigs[sig].width) - 1
            if (must.get(sig, 0) & full_m) != full_m:
                unassigned.append(sig)
        if unassigned:
            fail(
                "LATCH_ERROR",
                f"{self.fir_mod_name}: inferred latch on signal(s): {', '.join(unassigned)} (incomplete assignment path)",
            )

    # ---------- Numeric Helpers & Expression Lowering ----------

    @staticmethod
    def svint_to_int(svint: pyslang.SVInt, signed: bool, allow_x: bool = False) -> int:
        if svint.hasUnknown:
            s_chk = str(svint).lower()
            if not (allow_x and svint.countZs() == 0 and "?" not in s_chk):
                fail("FOUR_STATE_ERROR", f"Unexpected 4-state constant '{svint}'")
            s_clean = s_chk.replace("_", "").replace("x", "0")
            if "'" in s_clean:
                base_part = s_clean.split("'", 1)[1].lstrip("sS")
                base = base_part[0].lower()
                digits = base_part[1:]
                radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base]
                u = int(digits, radix) if digits else 0
            else:
                u = int(s_clean, 10)
            w = int(svint.bitWidth)
            u &= (1 << w) - 1
            if signed and w > 0 and (u & (1 << (w - 1))):
                return u - (1 << w)
            return u
        w = int(svint.bitWidth)
        try:
            u = int(svint)
        except Exception:
            s = str(svint).replace("_", "")
            if "'" in s:
                base_part = s.split("'", 1)[1].lstrip("sS")
                base = base_part[0].lower()
                digits = base_part[1:]
                radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base]
                u = int(digits, radix)
            else:
                u = int(s, 10)
        mask = (1 << w) - 1
        u &= mask
        if signed and w > 0 and (u & (1 << (w - 1))):
            return u - (1 << w)
        return u

    def _svint_int(self, svint: pyslang.SVInt, signed: bool, strict_x: bool = False) -> int:
        return self.svint_to_int(svint, signed, allow_x=(self.x_assign == "0" and not strict_x))

    def _unbased_lit_is_ones(self, svint: pyslang.SVInt, strict_x: bool = False) -> bool:
        if svint.hasUnknown:
            s = str(svint).lower()
            allow_x = (self.x_assign == "0") and not strict_x
            if not (allow_x and svint.countZs() == 0 and "?" not in s):
                fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: unbased 4-state literal '{svint}' is forbidden")
            return False
        return svint.countOnes() > 0

    def _unroll_foreach_loop(
        self,
        stmt,
        outer_loop_env: dict[object, int] | None,
    ) -> tuple[list[dict[object, int]], set[object]]:
        base_env = dict(outer_loop_env) if outer_loop_env else {}
        ind_syms: set[object] = set()
        dims: list[tuple[object, list[int]]] = []
        total = 1
        for d in stmt.loopDims:
            if d.loopVar is None:
                continue
            if d.range is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: foreach dimension '{d.loopVar.name}' has no static range")
            l_i = int(d.range.left)
            r_i = int(d.range.right)
            vals = list(range(l_i, r_i + 1)) if l_i <= r_i else list(range(l_i, r_i - 1, -1))
            total *= len(vals)
            if total > MAX_FOR_UNROLL:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: foreach unroll exceeds MAX_FOR_UNROLL ({MAX_FOR_UNROLL})")
            ind_syms.add(d.loopVar)
            dims.append((d.loopVar, vals))
        iter_envs = [base_env]
        for sym, vals in dims:
            nxt = []
            for e in iter_envs:
                for v in vals:
                    ne = dict(e)
                    ne[sym] = v
                    nxt.append(ne)
            iter_envs = nxt
        return iter_envs, ind_syms

    def _match_expr_cond(
        self,
        sel_val: Val,
        item_expr,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        loop_env: dict[object, int] | None,
        local_env: dict[object, Val] | None,
        fn_depth: int = 0,
    ) -> str:
        if item_expr.kind == ast.ExpressionKind.ValueRange:
            lo_v = self.lower_expr(item_expr.left, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth)
            hi_v = self.lower_expr(item_expr.right, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth)
            cmp_s = sel_val.signed and lo_v.signed and hi_v.signed
            cw = max(sel_val.width, lo_v.width, hi_v.width)
            s = self.resize(sel_val, cw, cmp_s)
            lo = self.resize(lo_v, cw, cmp_s)
            hi = self.resize(hi_v, cw, cmp_s)
            return f"and(geq({s.expr}, {lo.expr}), leq({s.expr}, {hi.expr}))"
        cv = self.lower_expr(item_expr, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth)
        cw = max(sel_val.width, cv.width)
        s1 = self.resize(sel_val, cw, False)
        s2 = self.resize(cv, cw, False)
        return f"eq({s1.expr}, {s2.expr})"

    def const_eval_int(self, expr) -> int:
        cv = expr.constant
        if cv is None:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: expected constant expression")
        return self._svint_int(cv.value, bool(expr.type.isSigned))

    def resize(self, v: Val, target_w: int, target_signed: bool) -> Val:
        expr = v.expr
        cur_w = v.width
        cur_s = v.signed
        if cur_w < target_w:
            expr = f"pad({expr}, {target_w})"
            cur_w = target_w
        elif cur_w > target_w:
            expr = f"bits({expr}, {target_w - 1}, 0)"
            cur_w = target_w
            cur_s = False
        if cur_s != target_signed:
            expr = f"asSInt({expr})" if target_signed else f"asUInt({expr})"
            cur_s = target_signed
        return Val(expr, target_w, target_signed)

    def as_uint(self, v: Val) -> Val:
        return v if not v.signed else Val(f"asUInt({v.expr})", v.width, False)

    def as_sint(self, v: Val) -> Val:
        return v if v.signed else Val(f"asSInt({v.expr})", v.width, True)

    def to_bool(self, v: Val) -> Val:
        u = self.as_uint(v)
        return u if u.width == 1 else Val(f"orr({u.expr})", 1, False)

    def _lower_mem_addr_val(self, mi: MemInfo, idx_val: Val) -> Val:
        addr_v = self.as_uint(idx_val)
        if mi.lo_idx != 0:
            aw = max(addr_v.width, mi.lo_idx.bit_length())
            a_pad = self.resize(addr_v, aw, False)
            addr_v = Val(f"tail(sub({a_pad.expr}, UInt<{aw}>({mi.lo_idx})), 1)", aw, False)
        return self.resize(addr_v, mi.addr_width, False)

    def _emit_mem_addr(self, mi: MemInfo, idx_val: Val, prefix: str) -> str:
        addr_v = self._lower_mem_addr_val(mi, idx_val)
        addr_node = self.fresh(prefix)
        self._push_aux_line(f"    node {addr_node} = {addr_v.expr}")
        return addr_node

    def _emit_mem_read(
        self,
        mem_nm: str,
        selector_expr,
        read_fn,
        deps: set[tuple[str, int, int]],
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
    ) -> Val:
        mi = self.mems[mem_nm]
        if self.clock_name is None:
            fail("MULTI_CLK_ERROR", f"{self.fir_mod_name}: memory read on '{mem_nm}' without module clock")
        idx_v = self.lower_expr(selector_expr, read_fn, deps, True, loop_env, local_env)
        addr_node = self._emit_mem_addr(mi, idx_v, "__raddr")
        mp_name = self.fresh("__rmp")
        clk_fir = self.sigs[self.clock_name].fir_name
        self._push_aux_line(f"    read mport {mp_name} = {mi.fir_name}[{addr_node}], {clk_fir}")
        if mi.elem_signed:
            return Val(f"asSInt({mp_name})", mi.elem_width, True)
        return Val(mp_name, mi.elem_width, False)

    def _collect_assoc_chain(self, expr, op, tw: int, ts: bool) -> list:
        is_logical = op in (ast.BinaryOperator.LogicalOr, ast.BinaryOperator.LogicalAnd)
        leaves = []
        stack = [expr]
        while stack:
            cur = stack.pop()
            if (
                cur.kind == ast.ExpressionKind.BinaryOp
                and cur.op == op
                and (is_logical or (int(cur.type.bitWidth) == tw and bool(cur.type.isSigned) == ts))
            ):
                stack.append(cur.right)
                stack.append(cur.left)
            else:
                leaves.append(cur)
        return leaves

    def _lower_assoc_chain(
        self,
        op,
        leaves: list,
        tw: int,
        ts: bool,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
        lval_val: Val | None = None,
        fn_depth: int = 0,
    ) -> Val:
        is_logical = op in (ast.BinaryOperator.LogicalOr, ast.BinaryOperator.LogicalAnd)
        vals = []
        for leaf in leaves:
            lv = self.lower_expr(leaf, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            if is_logical:
                vals.append(self.to_bool(lv))
            else:
                vals.append(self.resize(lv, tw, ts))
        if not emit_mports:
            lit = f"UInt<{tw}>(0)"
            return Val(f"asSInt({lit})" if ts else lit, tw, ts)

        def combine(a: Val, b: Val) -> Val:
            if op == ast.BinaryOperator.LogicalOr:
                return Val(f"or({a.expr}, {b.expr})", 1, False)
            if op == ast.BinaryOperator.LogicalAnd:
                return Val(f"and({a.expr}, {b.expr})", 1, False)
            if op == ast.BinaryOperator.BinaryOr:
                return self.resize(Val(f"or({self.as_uint(a).expr}, {self.as_uint(b).expr})", tw, False), tw, ts)
            if op == ast.BinaryOperator.BinaryAnd:
                return self.resize(Val(f"and({self.as_uint(a).expr}, {self.as_uint(b).expr})", tw, False), tw, ts)
            if op == ast.BinaryOperator.BinaryXor:
                return self.resize(Val(f"xor({self.as_uint(a).expr}, {self.as_uint(b).expr})", tw, False), tw, ts)
            return self.resize(Val(f"tail(add({a.expr}, {b.expr}), 1)", tw, False), tw, ts)

        cur_level = vals
        while len(cur_level) > 1:
            next_level = []
            for i in range(0, len(cur_level), 2):
                if i + 1 < len(cur_level):
                    c = combine(cur_level[i], cur_level[i + 1])
                    if len(cur_level) > 2:
                        c = self.emit_node(self.fresh("_chain"), c)
                    next_level.append(c)
                else:
                    next_level.append(cur_level[i])
            cur_level = next_level
        return cur_level[0] if is_logical else self.resize(cur_level[0], tw, ts)

    def _collect_subr_locals(self, subr) -> set[object]:
        locs: set[object] = set()
        for a in subr.arguments:
            locs.add(a)
        if subr.returnValVar is not None:
            locs.add(subr.returnValVar)
        for m in subr:
            if m.kind in (ast.SymbolKind.Variable, ast.SymbolKind.FormalArgument):
                locs.add(m)
        # Also include inner block VariableDeclarations
        stack = [subr.body]
        while stack:
            cur = stack.pop()
            if cur is None:
                continue
            k = cur.kind
            if k == ast.StatementKind.VariableDeclaration:
                locs.add(cur.symbol)
            elif k == ast.StatementKind.Block:
                stack.append(cur.body)
            elif k == ast.StatementKind.List:
                stack.extend(cur.list)
            elif k == ast.StatementKind.ForLoop:
                for lv in cur.loopVars:
                    locs.add(lv)
                stack.append(cur.body)
            elif k == ast.StatementKind.ForeachLoop:
                for d in cur.loopDims:
                    if d.loopVar is not None:
                        locs.add(d.loopVar)
                stack.append(cur.body)
            elif k == ast.StatementKind.Conditional:
                stack.append(cur.ifTrue)
                stack.append(cur.ifFalse)
            elif k == ast.StatementKind.Case:
                for it in cur.items:
                    stack.append(it.stmt)
                stack.append(cur.defaultCase)
        return locs

    def _check_subr_pure(self, subr) -> set[object]:
        if subr.subroutineKind != ast.SubroutineKind.Function:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: task call '{subr.name}' unsupported")
        for a in subr.arguments:
            if a.direction != ast.ArgumentDirection.In:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: function '{subr.name}' has non-input arg '{a.name}'")
        self.check_stmt_4state(subr.body)
        locs = self._collect_subr_locals(subr)
        stack = [subr.body]
        while stack:
            cur = stack.pop()
            if cur is None:
                continue
            k = cur.kind
            if k == ast.StatementKind.List:
                stack.extend(cur.list)
            elif k == ast.StatementKind.Block:
                stack.append(cur.body)
            elif k in (ast.StatementKind.ForLoop, ast.StatementKind.ForeachLoop):
                stack.append(cur.body)
            elif k == ast.StatementKind.Conditional:
                stack.append(cur.ifTrue)
                stack.append(cur.ifFalse)
            elif k == ast.StatementKind.Case:
                for it in cur.items:
                    stack.append(it.stmt)
                stack.append(cur.defaultCase)
            elif k == ast.StatementKind.ExpressionStatement and cur.expr.kind == ast.ExpressionKind.Assignment:
                if self._parse_mem_lhs(cur.expr.left) is not None:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: function '{subr.name}' writes memory (side effect forbidden)")
                # Check targets without failing on unknown locals
                ast_stack = [cur.expr.left]
                while ast_stack:
                    ae = ast_stack.pop()
                    if ae.kind == ast.ExpressionKind.Concatenation:
                        ast_stack.extend(ae.operands)
                    elif ae.kind in (ast.ExpressionKind.ElementSelect, ast.ExpressionKind.RangeSelect, ast.ExpressionKind.MemberAccess):
                        ast_stack.append(ae.value)
                    elif ae.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                        if ae.symbol not in locs:
                            fail(
                                "UNSUPPORTED_ERROR",
                                f"{self.fir_mod_name}: function '{subr.name}' writes non-local signal '{ae.symbol.name}'",
                            )
        return locs

    def _inline_function(
        self,
        subr,
        arg_vals: list[Val],
        arg_consts: list[int | None],
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool,
        depth: int,
    ) -> Val:
        if depth >= MAX_FUNC_DEPTH:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: function '{subr.name}' exceeded inline depth limit {MAX_FUNC_DEPTH}")
        locs = self._check_subr_pure(subr)
        fn_env: dict[object, Val] = {}
        const_env: dict[object, int] = {}
        for sym in locs:
            if getattr(sym.type, "isIntegral", False):
                w = int(sym.type.bitWidth)
                sgn = bool(sym.type.isSigned)
                lit = f"UInt<{w}>(0)"
                fn_env[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
        for arg, av, ac in zip(subr.arguments, arg_vals, arg_consts):
            w = int(arg.type.bitWidth)
            sgn = bool(arg.type.isSigned)
            rv = self.resize(av, w, sgn)
            if emit_mports:
                rv = self.emit_node(self.fresh(f"_fa_{sanitize_ident(arg.name)}"), rv)
            fn_env[arg] = rv
            if ac is not None:
                const_env[arg] = ac

        def maybe_node(prefix: str, v: Val) -> Val:
            if emit_mports:
                return self.emit_node(self.fresh(prefix), v)
            return Val("@@fn_probe@@", v.width, v.signed)

        def exec_fn_stmt(
            stmt,
            env: dict[object, Val],
            cenv: dict[object, int],
        ) -> tuple[dict[object, Val], dict[object, int], Val | None, Val | None]:
            # Returns (new_env, new_cenv, ret_cond, ret_val)
            if stmt is None or stmt.kind == ast.StatementKind.Empty:
                return env, cenv, None, None
            k = stmt.kind
            if k == ast.StatementKind.Block:
                ne, _, rc, rv = exec_fn_stmt(stmt.body, dict(env), dict(cenv))
                return ne, cenv, rc, rv
            if k == ast.StatementKind.List:
                cur_e = dict(env)
                cur_c = dict(cenv)
                ret_c: Val | None = None
                ret_v: Val | None = None
                for s in stmt.list:
                    if ret_c is not None and ret_c.expr == "UInt<1>(1)":
                        break
                    ne, nc, sc, sv = exec_fn_stmt(s, cur_e, cur_c)
                    if ret_c is None:
                        cur_e, cur_c = ne, nc
                        ret_c, ret_v = sc, sv
                    else:
                        merged_e = dict(cur_e)
                        for sym in set(cur_e) | set(ne):
                            if sym in cur_e and sym in ne and cur_e[sym].expr != ne[sym].expr:
                                merged_e[sym] = maybe_node("_fgr", Val(f"mux({ret_c.expr}, {cur_e[sym].expr}, {ne[sym].expr})", cur_e[sym].width, cur_e[sym].signed))
                        cur_e = merged_e
                        cur_c = nc
                        if sc is not None and sv is not None:
                            ret_v = maybe_node("_fret", Val(f"mux({ret_c.expr}, {ret_v.expr}, {sv.expr})", ret_v.width, ret_v.signed))
                            if sc.expr == "UInt<1>(1)":
                                ret_c = Val("UInt<1>(1)", 1, False)
                            else:
                                ret_c = maybe_node("_frc", Val(f"or({ret_c.expr}, {sc.expr})", 1, False))
                return cur_e, cur_c, ret_c, ret_v
            if k == ast.StatementKind.VariableDeclaration:
                sym = stmt.symbol
                init = sym.initializer
                ne = dict(env)
                nc = dict(cenv)
                if getattr(sym.type, "isIntegral", False):
                    w = int(sym.type.bitWidth)
                    sgn = bool(sym.type.isSigned)
                    if init is not None and init.kind != ast.ExpressionKind.Invalid:
                        iv = self.resize(self.lower_expr(init, read_fn, deps, emit_mports, nc, ne, None, depth + 1), w, sgn)
                        ne[sym] = maybe_node(f"_fl_{sanitize_ident(sym.name)}", iv)
                        ic = self.try_eval_const_int(init, nc)
                        if ic is not None:
                            nc[sym] = ic
                        else:
                            nc.pop(sym, None)
                    else:
                        lit = f"UInt<{w}>(0)"
                        ne[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                return ne, nc, None, None
            if k == ast.StatementKind.Return:
                rt = subr.returnType
                rw, rs = int(rt.bitWidth), bool(rt.isSigned)
                if stmt.expr is None:
                    return env, cenv, Val("UInt<1>(1)", 1, False), env[subr.returnValVar]
                rv = self.resize(self.lower_expr(stmt.expr, read_fn, deps, emit_mports, cenv, env, None, depth + 1), rw, rs)
                return env, cenv, Val("UInt<1>(1)", 1, False), maybe_node("_fret", rv)
            if k == ast.StatementKind.ForLoop:
                iter_envs, final_env, ind_syms = self.unroll_for_loop(stmt, cenv)
                cur_e = dict(env)
                ret_c: Val | None = None
                ret_v: Val | None = None
                for ie in iter_envs:
                    if ret_c is not None and ret_c.expr == "UInt<1>(1)":
                        break
                    ne, _, sc, sv = exec_fn_stmt(stmt.body, cur_e, ie)
                    if ret_c is None:
                        cur_e = ne
                        ret_c, ret_v = sc, sv
                    else:
                        merged_e = dict(cur_e)
                        for sym in set(cur_e) | set(ne):
                            if sym in cur_e and sym in ne and cur_e[sym].expr != ne[sym].expr:
                                merged_e[sym] = maybe_node("_fgr", Val(f"mux({ret_c.expr}, {cur_e[sym].expr}, {ne[sym].expr})", cur_e[sym].width, cur_e[sym].signed))
                        cur_e = merged_e
                        if sc is not None and sv is not None:
                            ret_v = maybe_node("_fret", Val(f"mux({ret_c.expr}, {ret_v.expr}, {sv.expr})", ret_v.width, ret_v.signed))
                            if sc.expr == "UInt<1>(1)":
                                ret_c = Val("UInt<1>(1)", 1, False)
                            else:
                                ret_c = maybe_node("_frc", Val(f"or({ret_c.expr}, {sc.expr})", 1, False))
                for sym in ind_syms:
                    if sym in final_env and sym in cur_e:
                        w, sgn = cur_e[sym].width, cur_e[sym].signed
                        lit = f"UInt<{w}>({final_env[sym] & ((1 << w) - 1)})"
                        cur_e[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                return cur_e, final_env, ret_c, ret_v
            if k == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(stmt, cenv)
                cur_e = dict(env)
                ret_c: Val | None = None
                ret_v: Val | None = None
                for ie in iter_envs:
                    if ret_c is not None and ret_c.expr == "UInt<1>(1)":
                        break
                    ne, _, sc, sv = exec_fn_stmt(stmt.body, cur_e, ie)
                    if ret_c is None:
                        cur_e = ne
                        ret_c, ret_v = sc, sv
                    else:
                        merged_e = dict(cur_e)
                        for sym in set(cur_e) | set(ne):
                            if sym in cur_e and sym in ne and cur_e[sym].expr != ne[sym].expr:
                                merged_e[sym] = maybe_node("_fgr", Val(f"mux({ret_c.expr}, {cur_e[sym].expr}, {ne[sym].expr})", cur_e[sym].width, cur_e[sym].signed))
                        cur_e = merged_e
                        if sc is not None and sv is not None:
                            ret_v = maybe_node("_fret", Val(f"mux({ret_c.expr}, {ret_v.expr}, {sv.expr})", ret_v.width, ret_v.signed))
                            ret_c = Val("UInt<1>(1)", 1, False) if sc.expr == "UInt<1>(1)" else maybe_node("_frc", Val(f"or({ret_c.expr}, {sc.expr})", 1, False))
                return cur_e, cenv, ret_c, ret_v
            if k == ast.StatementKind.ExpressionStatement:
                if stmt.expr.kind == ast.ExpressionKind.Assignment:
                    targets = self.parse_lhs_targets(stmt.expr.left, cenv, locs)
                    total_w = sum(t.width for t in targets)
                    lval_single = None
                    if len(targets) == 1:
                        t0 = targets[0]
                        lval_single = self._extract_target_lval(t0, env.get(t0.sym), read_fn, deps, emit_mports, cenv, env)
                    rval = self.lower_expr(stmt.expr.right, read_fn, deps, emit_mports, cenv, env, lval_single, depth + 1)
                    rval_u = self.as_uint(self.resize(rval, total_w, False))
                    rc_int = self.try_eval_const_int(stmt.expr.right, cenv) if (len(targets) == 1 and targets[0].kind == "local_slice" and targets[0].hi == int(_canon_type(targets[0].sym.type).bitWidth) - 1 and targets[0].lo == 0) else None
                    if len(targets) > 1 and emit_mports:
                        rval_u = self.emit_node(self.fresh("_frhs"), rval_u)
                    ne = dict(env)
                    nc = dict(cenv)
                    pos = total_w
                    for t in targets:
                        pos -= t.width
                        part_v = rval_u if len(targets) == 1 else Val(f"bits({rval_u.expr}, {pos + t.width - 1}, {pos})", t.width, False)
                        cur_v = ne[t.sym]
                        if t.kind == "local_slice":
                            nv = self._splice_bits(cur_v, t.hi, t.lo, part_v)
                            ne[t.sym] = maybe_node(f"_fl_{sanitize_ident(t.sym.name)}", nv)
                            if rc_int is not None:
                                nc[t.sym] = rc_int
                            else:
                                nc.pop(t.sym, None)
                        elif t.kind == "local_dyn":
                            idx_v = self.lower_expr(t.idx_expr, read_fn, deps, emit_mports, cenv, env, None, depth + 1)
                            sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
                            nv = self._splice_dynamic(
                                cur_v, t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, part_v,
                                elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
                                base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
                            )
                            ne[t.sym] = maybe_node(f"_fl_{sanitize_ident(t.sym.name)}", nv)
                            nc.pop(t.sym, None)
                        else:
                            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-local write in function '{subr.name}'")
                    return ne, nc, None, None
                return env, cenv, None, None
            if k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(stmt.conditions[0].expr, cenv) if len(stmt.conditions) == 1 else None
                if cc is not None:
                    return exec_fn_stmt(stmt.ifTrue if cc != 0 else stmt.ifFalse, dict(env), dict(cenv))
                cv = self.to_bool(self.lower_expr(stmt.conditions[0].expr, read_fn, deps, emit_mports, cenv, env, None, depth + 1))
                cnode = maybe_node("_fcond", cv)
                te, _, trc, trv = exec_fn_stmt(stmt.ifTrue, dict(env), dict(cenv))
                fe, _, frc, frv = exec_fn_stmt(stmt.ifFalse, dict(env), dict(cenv))
                merged = dict(env)
                for sym in set(te) | set(fe):
                    if te[sym].expr != fe[sym].expr:
                        merged[sym] = maybe_node("_fm", Val(f"mux({cnode.expr}, {te[sym].expr}, {fe[sym].expr})", te[sym].width, te[sym].signed))
                    else:
                        merged[sym] = te[sym]
                # Dynamic branch invalidated constant tracking for mutated syms
                nc = {s: v for s, v in cenv.items() if s not in merged or merged[s].expr == env.get(s, Val("", 0)).expr}
                rc: Val | None = None
                rv: Val | None = None
                if trc is not None or frc is not None:
                    z1 = Val("UInt<1>(0)", 1, False)
                    tc = trc if trc is not None else z1
                    fc = frc if frc is not None else z1
                    rc = maybe_node("_frc", Val(f"mux({cnode.expr}, {tc.expr}, {fc.expr})", 1, False))
                    tv = trv if trv is not None else merged[subr.returnValVar]
                    fv = frv if frv is not None else merged[subr.returnValVar]
                    rv = maybe_node("_frv", Val(f"mux({cnode.expr}, {tv.expr}, {fv.expr})", tv.width, tv.signed))
                return merged, nc, rc, rv
            if k == ast.StatementKind.Case:
                sel_v = maybe_node("_fcsel", self.lower_expr(stmt.expr, read_fn, deps, emit_mports, cenv, env, None, depth + 1))
                de, _, drc, drv = exec_fn_stmt(stmt.defaultCase, dict(env), dict(cenv)) if stmt.defaultCase else (dict(env), dict(cenv), None, None)
                acc_e, acc_rc, acc_rv = de, drc, drv
                for it in reversed(stmt.items):
                    cond_exprs = [
                        self._match_expr_cond(sel_v, ce, read_fn, deps, emit_mports, cenv, env, depth + 1)
                        for ce in it.expressions
                    ]
                    cs = cond_exprs[0]
                    for x in cond_exprs[1:]:
                        cs = f"or({cs}, {x})"
                    cnode = maybe_node("_fcm", Val(cs, 1, False))
                    ae, _, arc, arv = exec_fn_stmt(it.stmt, dict(env), dict(cenv))
                    merged = dict(acc_e)
                    for sym in set(ae) | set(acc_e):
                        if ae[sym].expr != acc_e[sym].expr:
                            merged[sym] = maybe_node("_fc", Val(f"mux({cnode.expr}, {ae[sym].expr}, {acc_e[sym].expr})", ae[sym].width, ae[sym].signed))
                    acc_e = merged
                    if arc is not None or acc_rc is not None:
                        z1 = Val("UInt<1>(0)", 1, False)
                        tc = arc if arc is not None else z1
                        fc = acc_rc if acc_rc is not None else z1
                        acc_rc = maybe_node("_frc", Val(f"mux({cnode.expr}, {tc.expr}, {fc.expr})", 1, False))
                        tv = arv if arv is not None else acc_e[subr.returnValVar]
                        fv = acc_rv if acc_rv is not None else acc_e[subr.returnValVar]
                        acc_rv = maybe_node("_frv", Val(f"mux({cnode.expr}, {tv.expr}, {fv.expr})", tv.width, tv.signed))
                nc = {s: v for s, v in cenv.items() if s not in acc_e or acc_e[s].expr == env.get(s, Val("", 0)).expr}
                return acc_e, nc, acc_rc, acc_rv
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported statement {k} in function '{subr.name}'")

        out_env, _, ret_c, ret_v = exec_fn_stmt(subr.body, fn_env, const_env)
        rt = subr.returnType
        rw, rs = int(rt.bitWidth), bool(rt.isSigned)
        fallback = out_env[subr.returnValVar] if subr.returnValVar in out_env else Val(f"UInt<{rw}>(0)", rw, rs)
        if ret_v is None:
            return self.resize(fallback, rw, rs)
        if ret_c is not None and ret_c.expr == "UInt<1>(1)":
            return self.resize(ret_v, rw, rs)
        return self.resize(Val(f"mux({ret_c.expr}, {ret_v.expr}, {fallback.expr})", rw, rs), rw, rs)

    def lower_expr(
        self,
        expr,
        read_fn,
        deps: set[tuple[str, int, int]],
        emit_mports: bool = True,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
        lval_val: Val | None = None,
        fn_depth: int = 0,
    ) -> Val:
        k = expr.kind
        tw = int(expr.type.bitWidth)
        ts = bool(expr.type.isSigned)

        if k == ast.ExpressionKind.IntegerLiteral:
            iv = self._svint_int(expr.value, False)
            lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
            if ts:
                lit = f"asSInt({lit})"
            return Val(lit, tw, ts)

        if k == ast.ExpressionKind.UnbasedUnsizedIntegerLiteral:
            fill = (1 << tw) - 1 if self._unbased_lit_is_ones(expr.value) else 0
            lit = f"UInt<{tw}>({fill})"
            if ts:
                lit = f"asSInt({lit})"
            return Val(lit, tw, ts)

        if k == ast.ExpressionKind.StringLiteral:
            iv, sw = self._str_to_int(expr.value)
            lit = f"UInt<{sw}>({iv})"
            return self.resize(Val(lit, sw, False), max(1, tw) if tw > 0 else sw, ts)

        if k == ast.ExpressionKind.LValueReference:
            if lval_val is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: LValueReference without target value")
            return self.resize(lval_val, tw, ts)

        if k in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
            sym = expr.symbol
            if sym.kind in (ast.SymbolKind.Parameter, ast.SymbolKind.EnumValue):
                cv = sym.value
                if cv is not None and hasattr(cv.value, "hasUnknown"):
                    if not cv.value.hasUnknown or (self.x_assign == "0" and cv.value.countZs() == 0 and "?" not in str(cv.value)):
                        iv = self._svint_int(cv.value, False)
                        lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
                        if ts:
                            lit = f"asSInt({lit})"
                        return Val(lit, tw, ts)
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported constant value '{sym.name}'")
            if loop_env is not None and sym in loop_env:
                iv = loop_env[sym]
                lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
                return Val(f"asSInt({lit})" if ts else lit, tw, ts)
            if local_env is not None and sym in local_env:
                return self.resize(local_env[sym], tw, ts)
            nm = self._resolve_sig_key(expr)
            si = self.sigs[nm]
            return read_fn(nm, si.width - 1, 0, deps)

        if k == ast.ExpressionKind.Conversion:
            if expr.constant is not None and hasattr(expr.constant.value, "hasUnknown") and not expr.constant.value.hasUnknown and expr.operand.kind == ast.ExpressionKind.StringLiteral:
                iv = self._svint_int(expr.constant.value, False)
                lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
                return Val(f"asSInt({lit})" if ts else lit, tw, ts)
            opv = self.lower_expr(expr.operand, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            return self.resize(opv, tw, ts)

        if k == ast.ExpressionKind.Call:
            if expr.isSystemCall:
                sn = expr.subroutineName
                if sn == "$signed":
                    return self.as_sint(self.lower_expr(expr.arguments[0], read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
                if sn == "$unsigned":
                    return self.as_uint(self.lower_expr(expr.arguments[0], read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
                if expr.constant is not None and hasattr(expr.constant.value, "hasUnknown"):
                    if expr.constant.value.hasUnknown and not (self.x_assign == "0" and expr.constant.value.countZs() == 0 and "?" not in str(expr.constant.value)):
                        fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: 4-state system call '{sn}' result")
                    iv = self._svint_int(expr.constant.value, False)
                    lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
                    return Val(f"asSInt({lit})" if ts else lit, tw, ts)
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported call '{sn}'")
            subr = expr.subroutine
            # Always check purity (4-state + no module-level writes) before constant folding
            self._check_subr_pure(subr)
            if expr.constant is not None and hasattr(expr.constant.value, "hasUnknown") and not (loop_env and self._expr_uses_syms(expr, set(loop_env.keys()))):
                if expr.constant.value.hasUnknown and not (self.x_assign == "0" and expr.constant.value.countZs() == 0 and "?" not in str(expr.constant.value)):
                    fail("FOUR_STATE_ERROR", f"{self.fir_mod_name}: 4-state call '{subr.name}' result")
                iv = self._svint_int(expr.constant.value, False)
                lit = f"UInt<{tw}>({iv & ((1 << tw) - 1)})"
                return Val(f"asSInt({lit})" if ts else lit, tw, ts)
            arg_vals = [self.lower_expr(a, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth) for a in expr.arguments]
            arg_consts = [self.try_eval_const_int(a, loop_env) for a in expr.arguments]
            return self.resize(self._inline_function(subr, arg_vals, arg_consts, read_fn, deps, emit_mports, fn_depth), tw, ts)

        if k in (
            ast.ExpressionKind.StructuredAssignmentPattern,
            ast.ExpressionKind.SimpleAssignmentPattern,
            ast.ExpressionKind.ReplicatedAssignmentPattern,
        ):
            if not getattr(_canon_type(expr.type), "isIntegral", False):
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-integral assignment pattern unsupported")
            ops = []
            for e in expr.elements:
                ew = int(_canon_type(e.type).bitWidth)
                ev = self.as_uint(self.resize(self.lower_expr(e, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth), ew, False))
                ops.append(ev)
            if k == ast.ExpressionKind.ReplicatedAssignmentPattern:
                cnt = self.try_eval_const_int(expr.count, loop_env)
                if cnt is None or cnt < 1:
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: invalid replication count in assignment pattern")
                if len(ops) == 1 and cnt > 1 and emit_mports:
                    ops = [self.emit_node(self.fresh("_prep"), ops[0])]
                ops = ops * cnt
            acc = ops[-1]
            for o in reversed(ops[:-1]):
                acc = Val(f"cat({o.expr}, {acc.expr})", o.width + acc.width, False)
            return self.resize(acc, tw, ts)

        if k in (ast.ExpressionKind.MemberAccess, ast.ExpressionKind.ElementSelect, ast.ExpressionKind.RangeSelect):
            if k == ast.ExpressionKind.ElementSelect:
                mem_nm = self._is_mem_select(expr)
                if mem_nm is not None:
                    if not emit_mports:
                        self.lower_expr(expr.selector, read_fn, deps, False, loop_env, local_env, lval_val, fn_depth)
                        mi = self.mems[mem_nm]
                        return Val(f"@@mem:{mem_nm}@@", mi.elem_width, mi.elem_signed)
                    mv = self._emit_mem_read(mem_nm, expr.selector, read_fn, deps, loop_env, local_env)
                    return self.resize(mv, tw, ts)

                carr = self._resolve_const_array_access(expr)
                if carr is not None:
                    sym, dims, elem_ct, idx_exprs = carr
                    ew, esgn = int(elem_ct.bitWidth), bool(elem_ct.isSigned)
                    flat = self._const_arr_flatten(sym.value.value)
                    idx_cs = [self.try_eval_const_int(ie, loop_env) for ie in idx_exprs]
                    if all(c is not None for c in idx_cs):
                        lin = _sarr_static_lin(dims, idx_cs)
                        iv = 0 if (lin is None or lin >= len(flat)) else (flat[lin] & ((1 << ew) - 1))
                        lit = f"UInt<{ew}>({iv})"
                        return self.resize(Val(f"asSInt({lit})" if esgn else lit, ew, esgn), tw, ts)
                    idx_vals = [self.lower_expr(ie, read_fn, deps, emit_mports, loop_env, local_env, None, fn_depth) for ie in idx_exprs]
                    if not emit_mports:
                        return Val(f"@@carr:{sym.name}@@", tw, ts)
                    lin_v, in_b = self._sarr_dyn_lin_val(dims, idx_vals, True)
                    zlit = f"UInt<{ew}>(0)"
                    acc = Val(f"asSInt({zlit})" if esgn else zlit, ew, esgn)
                    for i, cval in enumerate(flat):
                        elit = f"UInt<{ew}>({cval & ((1 << ew) - 1)})"
                        ev = Val(f"asSInt({elit})" if esgn else elit, ew, esgn)
                        cond_i = f"and({in_b.expr}, eq({lin_v.expr}, UInt<{lin_v.width}>({i})))"
                        acc = self.emit_node(self.fresh("_crm"), Val(f"mux({cond_i}, {ev.expr}, {acc.expr})", ew, esgn))
                    return self.resize(acc, tw, ts)

            sarr_acc = self._peel_sarr_access(expr)
            if sarr_acc is not None:
                sa, idx_exprs, leaf_expr, _root_expr = sarr_acc
                idx_cs = [self.try_eval_const_int(ie, loop_env) for ie in idx_exprs]
                all_static = all(c is not None for c in idx_cs)
                if expr is leaf_expr:
                    if all_static:
                        lin = _sarr_static_lin(sa.dims, idx_cs)
                        if lin is None:
                            lit = f"UInt<{sa.elem_width}>(0)"
                            return self.resize(Val(f"asSInt({lit})" if sa.elem_signed else lit, sa.elem_width, sa.elem_signed), tw, ts)
                        ek = sa.elem_keys[lin]
                        return self.resize(read_fn(ek, sa.elem_width - 1, 0, deps), tw, ts)
                    mv = self._sarr_mux_read(
                        sa.name, sa.elem_keys, sa.dims, sa.elem_width, sa.elem_signed,
                        idx_exprs, read_fn, deps, emit_mports, loop_env, local_env, fn_depth,
                    )
                    return self.resize(mv, tw, ts)
                if all_static:
                    lin = _sarr_static_lin(sa.dims, idx_cs)
                    if lin is None:
                        lit = f"UInt<{tw}>(0)"
                        return Val(f"asSInt({lit})" if ts else lit, tw, ts)
                    _r, sinfo = self._resolve_packed_path(expr, loop_env, stop_expr=leaf_expr)
                    if sinfo is not None and not sinfo["dyn"]:
                        ek = sa.elem_keys[lin]
                        return self.resize(read_fn(ek, sinfo["hi"], sinfo["lo"], deps), tw, ts)

            # Fast exact packed-path resolution for NamedValue/HierarchicalValue roots (preserves slice DAG accuracy)
            root, info = self._resolve_packed_path(expr, loop_env)
            if info is not None and root.kind in (ast.ExpressionKind.NamedValue, ast.ExpressionKind.HierarchicalValue):
                sym = root.symbol
                if not info["dyn"]:
                    hi, lo, pw = info["hi"], info["lo"], info["width"]
                    if loop_env is not None and sym in loop_env:
                        bv_c = loop_env[sym]
                        val_i = ((bv_c >> lo) & ((1 << pw) - 1)) if lo >= 0 else ((bv_c << (-lo)) & ((1 << pw) - 1))
                        return self.resize(Val(f"UInt<{pw}>({val_i})", pw, False), tw, ts)
                    if local_env is not None and sym in local_env:
                        bv = self.as_uint(local_env[sym])
                        return self.resize(Val(f"bits({bv.expr}, {hi}, {lo})", pw, False), tw, ts)
                    if sym.kind in (ast.SymbolKind.Parameter, ast.SymbolKind.EnumValue):
                        bv_c = self.try_eval_const_int(root, loop_env)
                        if bv_c is not None:
                            val_i = ((bv_c >> lo) & ((1 << pw) - 1)) if lo >= 0 else ((bv_c << (-lo)) & ((1 << pw) - 1))
                            return self.resize(Val(f"UInt<{pw}>({val_i})", pw, False), tw, ts)
                    nm = self._resolve_sig_key(root)
                    v = read_fn(nm, hi, lo, deps)
                    return self.resize(v, tw, ts)
                else:
                    bv = self.as_uint(self.lower_expr(root, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
                    idx_v = self.lower_expr(info["idx_expr"], read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
                    return self.resize(
                        self._dyn_extract(
                            bv, info["dyn_left"], info["dyn_right"], info["sel_kind"], info["slice_elems"],
                            idx_v, emit_mports, elem_stride=info["elem_stride"], sub_lo=info["sub_lo"],
                            out_w=info["width"], base_lo=info["dyn_base_lo"], span_bits=info["dyn_span"],
                        ),
                        tw, ts,
                    )

            # Recursive fallback (handles arbitrary expression bases, nested dynamic packed dims, and OOB static selects)
            if k == ast.ExpressionKind.MemberAccess:
                bv = self.as_uint(self.lower_expr(expr.value, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
                off = int(expr.member.bitOffset)
                fw = int(_canon_type(expr.member.type).bitWidth)
                return self.resize(Val(f"bits({bv.expr}, {off + fw - 1}, {off})", fw, False), tw, ts)

            if k == ast.ExpressionKind.ElementSelect:
                base = expr.value
                bct = _canon_type(base.type)
                ew = _packed_elem_width(bct)
                b_left, b_right = _type_range(bct)
                idx_c = self.try_eval_const_int(expr.selector, loop_env)
                bv = self.as_uint(self.lower_expr(base, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
                if idx_c is not None:
                    nb = self._norm_bit(b_left, b_right, idx_c)
                    if nb < 0 or (nb + 1) * ew > bv.width:
                        return self.resize(Val(f"UInt<{ew}>(0)", ew, False), tw, ts)
                    return self.resize(Val(f"bits({bv.expr}, {(nb + 1) * ew - 1}, {nb * ew})", ew, False), tw, ts)
                sv = self.lower_expr(expr.selector, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
                return self.resize(self._dyn_extract(bv, b_left, b_right, ast.RangeSelectionKind.IndexedUp, 1, sv, emit_mports, elem_stride=ew), tw, ts)

            base = expr.value
            bct = _canon_type(base.type)
            ew = _packed_elem_width(bct)
            b_left, b_right = _type_range(bct)
            lv = self.try_eval_const_int(expr.left, loop_env)
            rv = self.try_eval_const_int(expr.right, loop_env)
            bv = self.as_uint(self.lower_expr(base, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
            if lv is not None and rv is not None:
                hi_e, lo_e = self._norm_range(b_left, b_right, expr.selectionKind, lv, rv)
                lo = lo_e * ew
                hi = (hi_e + 1) * ew - 1
                return self.resize(Val(f"bits({bv.expr}, {hi}, {lo})", hi - lo + 1, False), tw, ts)
            if lv is None and expr.selectionKind in (ast.RangeSelectionKind.IndexedUp, ast.RangeSelectionKind.IndexedDown) and rv is not None:
                idx_v = self.lower_expr(expr.left, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
                return self.resize(self._dyn_extract(bv, b_left, b_right, expr.selectionKind, rv, idx_v, emit_mports, elem_stride=ew), tw, ts)
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported dynamic RangeSelect")

        if k == ast.ExpressionKind.Concatenation:
            ops = [self.as_uint(self.lower_expr(o, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)) for o in expr.operands]
            acc = ops[-1]
            for o in reversed(ops[:-1]):
                acc = Val(f"cat({o.expr}, {acc.expr})", o.width + acc.width, False)
            return self.resize(acc, tw, ts)

        if k == ast.ExpressionKind.Replication:
            cnt = self.try_eval_const_int(expr.count, loop_env)
            if cnt is None:
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: non-constant replication count")
            unit = self.as_uint(self.lower_expr(expr.concat, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
            unit_node = self.emit_node(self.fresh("_rep"), unit) if (cnt > 1 and emit_mports) else unit
            acc = unit_node
            for _ in range(cnt - 1):
                acc = Val(f"cat({unit_node.expr}, {acc.expr})", unit_node.width + acc.width, False)
            return self.resize(acc, tw, ts)

        if k == ast.ExpressionKind.ConditionalOp:
            cc = self.try_eval_const_int(expr.conditions[0].expr, loop_env)
            if cc is not None:
                return self.resize(self.lower_expr(expr.left if cc != 0 else expr.right, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth), tw, ts)
            cval = self.to_bool(self.lower_expr(expr.conditions[0].expr, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth))
            lv = self.resize(self.lower_expr(expr.left, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth), tw, ts)
            rv = self.resize(self.lower_expr(expr.right, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth), tw, ts)
            return Val(f"mux({cval.expr}, {lv.expr}, {rv.expr})", tw, ts)

        if k == ast.ExpressionKind.UnaryOp:
            op = expr.op
            ov = self.lower_expr(expr.operand, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            if op == ast.UnaryOperator.Plus:
                return self.resize(ov, tw, ts)
            if op == ast.UnaryOperator.Minus:
                sv = self.resize(ov, tw, True)
                return self.resize(Val(f"tail(neg({sv.expr}), 1)", tw, False), tw, ts)
            if op == ast.UnaryOperator.BitwiseNot:
                uv = self.as_uint(self.resize(ov, tw, ov.signed))
                return self.resize(Val(f"not({uv.expr})", tw, False), tw, ts)
            if op == ast.UnaryOperator.LogicalNot:
                return Val(f"eq({self.to_bool(ov).expr}, UInt<1>(0))", 1, False)
            if op == ast.UnaryOperator.BitwiseAnd:
                return Val(f"andr({self.as_uint(ov).expr})", 1, False)
            if op == ast.UnaryOperator.BitwiseOr:
                return Val(f"orr({self.as_uint(ov).expr})", 1, False)
            if op == ast.UnaryOperator.BitwiseXor:
                return Val(f"xorr({self.as_uint(ov).expr})", 1, False)
            if op == ast.UnaryOperator.BitwiseNand:
                return Val(f"not(andr({self.as_uint(ov).expr}))", 1, False)
            if op == ast.UnaryOperator.BitwiseNor:
                return Val(f"not(orr({self.as_uint(ov).expr}))", 1, False)
            if op == ast.UnaryOperator.BitwiseXnor:
                return Val(f"not(xorr({self.as_uint(ov).expr}))", 1, False)
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported unary op {op}")

        if k == ast.ExpressionKind.BinaryOp:
            op = expr.op
            if op in (
                ast.BinaryOperator.LogicalOr,
                ast.BinaryOperator.LogicalAnd,
                ast.BinaryOperator.BinaryOr,
                ast.BinaryOperator.BinaryAnd,
                ast.BinaryOperator.BinaryXor,
                ast.BinaryOperator.Add,
            ):
                chain = self._collect_assoc_chain(expr, op, tw, ts)
                if len(chain) >= 8:
                    return self._lower_assoc_chain(op, chain, tw, ts, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            lv = self.lower_expr(expr.left, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            rv = self.lower_expr(expr.right, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)

            if op in (
                ast.BinaryOperator.LogicalShiftLeft,
                ast.BinaryOperator.ArithmeticShiftLeft,
            ):
                sh_const = self.try_eval_const_int(expr.right, loop_env)
                base_const = self.try_eval_const_int(expr.left, loop_env)
                base = self.as_uint(self.resize(lv, tw, lv.signed))
                if sh_const is not None:
                    if sh_const >= tw:
                        return self.resize(Val(f"UInt<{tw}>(0)", tw, False), tw, ts)
                    if sh_const < 0:
                        return self.resize(Val(f"UInt<{tw}>(0)", tw, False), tw, ts)
                    return self.resize(Val(f"bits(shl({base.expr}, {sh_const}), {tw - 1}, 0)", tw, False), tw, ts)
                sh_u = self.as_uint(rv)
                # GSIM pattern1 alignment: emit pure dshl(UInt<1>(1), sel) when non-overflowing one-hot
                if base_const == 1 and sh_u.width <= 12 and (1 << sh_u.width) <= tw:
                    oh_w = 1 << sh_u.width
                    sh_node = self.emit_node(self.fresh("_oh_sel"), sh_u) if emit_mports else sh_u
                    oh_val = Val(f"dshl(UInt<1>(1), {sh_node.expr})", oh_w, False)
                    if oh_w == tw and not ts:
                        return oh_val
                    if emit_mports:
                        oh_val = self.emit_node(self.fresh("_oh"), oh_val)
                    return self.resize(oh_val, tw, ts)
                sw = max(1, math.ceil(math.log2(max(2, tw))))
                sh_node = self.emit_node(self.fresh("_shl_amt"), sh_u) if emit_mports else sh_u
                clamped = f"bits({sh_node.expr}, {sw - 1}, 0)" if sh_node.width > sw else sh_node.expr
                shifted = f"bits(dshl({base.expr}, {clamped}), {tw - 1}, 0)"
                ovf = f"geq({sh_node.expr}, UInt<{max(sh_node.width, tw.bit_length())}>({tw}))"
                return self.resize(Val(f"mux({ovf}, UInt<{tw}>(0), {shifted})", tw, False), tw, ts)

            if op == ast.BinaryOperator.LogicalShiftRight:
                base = self.as_uint(self.resize(lv, max(lv.width, tw), False))
                sh_const = self.try_eval_const_int(expr.right, loop_env)
                if sh_const is not None:
                    if sh_const >= base.width or sh_const < 0:
                        return self.resize(Val(f"UInt<{tw}>(0)", tw, False), tw, ts)
                    return self.resize(Val(f"pad(shr({base.expr}, {sh_const}), {tw})", tw, False), tw, ts)
                sh_u = self.as_uint(rv)
                return self.resize(Val(f"dshr({base.expr}, {sh_u.expr})", base.width, False), tw, ts)

            if op == ast.BinaryOperator.ArithmeticShiftRight:
                base_w = max(lv.width, tw)
                if lv.signed:
                    base = self.resize(lv, base_w, True)
                    sh_const = self.try_eval_const_int(expr.right, loop_env)
                    if sh_const is not None:
                        if sh_const >= base_w:
                            sbit = f"bits({base.expr}, {base_w - 1}, {base_w - 1})"
                            return self.resize(Val(f"asSInt(pad(neg({sbit}), {tw}))", tw, True), tw, ts)
                        return self.resize(Val(f"pad(shr({base.expr}, {sh_const}), {tw})", tw, True), tw, ts)
                    sh_u = self.as_uint(rv)
                    return self.resize(Val(f"dshr({base.expr}, {sh_u.expr})", base_w, True), tw, ts)
                base = self.as_uint(self.resize(lv, base_w, False))
                sh_u = self.as_uint(rv)
                return self.resize(Val(f"dshr({base.expr}, {sh_u.expr})", base_w, False), tw, ts)

            if op == ast.BinaryOperator.LogicalAnd:
                return Val(f"and({self.to_bool(lv).expr}, {self.to_bool(rv).expr})", 1, False)
            if op == ast.BinaryOperator.LogicalOr:
                return Val(f"or({self.to_bool(lv).expr}, {self.to_bool(rv).expr})", 1, False)

            if op in (
                ast.BinaryOperator.Equality,
                ast.BinaryOperator.Inequality,
                ast.BinaryOperator.LessThan,
                ast.BinaryOperator.LessThanEqual,
                ast.BinaryOperator.GreaterThan,
                ast.BinaryOperator.GreaterThanEqual,
            ):
                cmp_signed = lv.signed and rv.signed
                cw = max(lv.width, rv.width)
                lc = self.resize(lv, cw, cmp_signed)
                rc = self.resize(rv, cw, cmp_signed)
                fop = {
                    ast.BinaryOperator.Equality: "eq",
                    ast.BinaryOperator.Inequality: "neq",
                    ast.BinaryOperator.LessThan: "lt",
                    ast.BinaryOperator.LessThanEqual: "leq",
                    ast.BinaryOperator.GreaterThan: "gt",
                    ast.BinaryOperator.GreaterThanEqual: "geq",
                }[op]
                return Val(f"{fop}({lc.expr}, {rc.expr})", 1, False)

            op_w = max(lv.width, rv.width, tw)
            op_signed = lv.signed and rv.signed
            lu = self.resize(lv, op_w, op_signed)
            ru = self.resize(rv, op_w, op_signed)

            if op == ast.BinaryOperator.Add:
                return self.resize(Val(f"tail(add({lu.expr}, {ru.expr}), 1)", op_w, False), tw, ts)
            if op == ast.BinaryOperator.Subtract:
                return self.resize(Val(f"tail(sub({lu.expr}, {ru.expr}), 1)", op_w, False), tw, ts)
            if op == ast.BinaryOperator.Multiply:
                return self.resize(Val(f"bits(mul({lu.expr}, {ru.expr}), {tw - 1}, 0)", tw, False), tw, ts)
            if op == ast.BinaryOperator.BinaryAnd:
                return self.resize(Val(f"and({self.as_uint(lu).expr}, {self.as_uint(ru).expr})", op_w, False), tw, ts)
            if op == ast.BinaryOperator.BinaryOr:
                return self.resize(Val(f"or({self.as_uint(lu).expr}, {self.as_uint(ru).expr})", op_w, False), tw, ts)
            if op == ast.BinaryOperator.BinaryXor:
                return self.resize(Val(f"xor({self.as_uint(lu).expr}, {self.as_uint(ru).expr})", op_w, False), tw, ts)
            if op == ast.BinaryOperator.BinaryXnor:
                return self.resize(Val(f"not(xor({self.as_uint(lu).expr}, {self.as_uint(ru).expr}))", op_w, False), tw, ts)
            if op == ast.BinaryOperator.Divide:
                return self.resize(Val(f"div({lu.expr}, {ru.expr})", op_w, op_signed), tw, ts)
            if op == ast.BinaryOperator.Mod:
                return self.resize(Val(f"rem({lu.expr}, {ru.expr})", op_w, op_signed), tw, ts)
            if op == ast.BinaryOperator.Power:
                lc = self.try_eval_const_int(expr.left, loop_env)
                rc = self.try_eval_const_int(expr.right, loop_env)
                if lc is not None and rc is not None:
                    val_i = 0 if rc < 0 else (pow(lc, rc) & ((1 << tw) - 1))
                    lit = f"UInt<{tw}>({val_i})"
                    return Val(f"asSInt({lit})" if ts else lit, tw, ts)
                if lc == 2:
                    sh_u = self.as_uint(rv)
                    sw = max(1, math.ceil(math.log2(max(2, tw))))
                    sh_node = self.emit_node(self.fresh("_pow_amt"), sh_u) if emit_mports else sh_u
                    if sh_u.width <= 12 and (1 << sh_u.width) <= tw:
                        oh_w = 1 << sh_u.width
                        oh_val = Val(f"dshl(UInt<1>(1), {sh_node.expr})", oh_w, False)
                        if oh_w == tw and not ts:
                            return oh_val
                        if emit_mports:
                            oh_val = self.emit_node(self.fresh("_pow"), oh_val)
                        return self.resize(oh_val, tw, ts)
                    clamped = f"bits({sh_node.expr}, {sw - 1}, 0)" if sh_node.width > sw else sh_node.expr
                    shifted = f"bits(dshl(UInt<{tw}>(1), {clamped}), {tw - 1}, 0)"
                    ovf = f"geq({sh_node.expr}, UInt<{max(sh_node.width, tw.bit_length())}>({tw}))"
                    return self.resize(Val(f"mux({ovf}, UInt<{tw}>(0), {shifted})", tw, False), tw, ts)
                fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported non-constant power base")
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported binary op {op}")

        if k == ast.ExpressionKind.Inside:
            sel_v = self.lower_expr(expr.left, read_fn, deps, emit_mports, loop_env, local_env, lval_val, fn_depth)
            sel_node = self.emit_node(self.fresh("_ins"), sel_v) if (emit_mports and len(expr.rangeList) > 1) else sel_v
            terms = [
                self._match_expr_cond(sel_node, item, read_fn, deps, emit_mports, loop_env, local_env, fn_depth)
                for item in expr.rangeList
            ]
            if not terms:
                return Val("UInt<1>(0)", 1, False)
            acc = terms[0]
            for tm in terms[1:]:
                acc = f"or({acc}, {tm})"
            return Val(acc, 1, False)

        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unsupported expression kind {k}")

    # ---------- Lower Combinational Procedural Blocks ----------

    def lower_comb_block(self, blk: ast.ProceduralBlockSymbol) -> None:
        inner = blk.body.stmt if blk.body.kind == ast.StatementKind.Timed else blk.body
        assigned_vars = self.collect_assigned_vars(inner, include_mem=False)
        deps_by_var: dict[str, set[tuple[str, int, int]]] = {v: set() for v in assigned_vars}

        captured_lines: list[str] = []
        prev_cap = self._capture_aux
        self._capture_aux = captured_lines

        def make_ph(rn: str, rhi: int, rlo: int, d: set[tuple[str, int, int]]) -> Val:
            rsi = self.sigs[rn]
            d.add((rn, rhi, rlo))
            if rhi == rsi.width - 1 and rlo == 0:
                return Val(f"@@{rn}:{rhi}:{rlo}@@", rsi.width, rsi.signed)
            return Val(f"@@{rn}:{rhi}:{rlo}@@", rhi - rlo + 1, False)

        def zero_val_for(v: str) -> Val:
            si = self.sigs[v]
            lit = f"UInt<{si.width}>(0)"
            return Val(f"asSInt({lit})" if si.signed else lit, si.width, si.signed)

        def make_read_fn(env: dict[str, Val]):
            def rf(rn: str, rhi: int, rlo: int, d: set[tuple[str, int, int]]) -> Val:
                if rn in env:
                    ev = env[rn]
                    rsi = self.sigs[rn]
                    if rhi == rsi.width - 1 and rlo == 0:
                        return ev
                    return Val(f"bits({ev.expr}, {rhi}, {rlo})", rhi - rlo + 1, False)
                return make_ph(rn, rhi, rlo, d)
            return rf

        def exec_stmt(
            stmt,
            env: dict[str, Val],
            loop_env: dict[object, int],
            local_env: dict[object, Val],
            local_syms: set[object],
        ) -> tuple[dict[str, Val], dict[object, int], dict[object, Val]]:
            if stmt is None or stmt.kind == ast.StatementKind.Empty:
                return env, loop_env, local_env
            k = stmt.kind
            if k == ast.StatementKind.Block:
                ne, _, nloc = exec_stmt(stmt.body, dict(env), dict(loop_env), dict(local_env), set(local_syms))
                kept_loc = {sym: nloc[sym] for sym in local_env if sym in nloc}
                return ne, loop_env, kept_loc
            if k == ast.StatementKind.List:
                cur_e = env
                cur_l = dict(loop_env)
                cur_loc = dict(local_env)
                cur_locs = set(local_syms)
                for s in stmt.list:
                    if s is not None and s.kind == ast.StatementKind.VariableDeclaration:
                        sym = s.symbol
                        cur_locs.add(sym)
                        if getattr(sym.type, "isIntegral", False):
                            w, sgn = int(sym.type.bitWidth), bool(sym.type.isSigned)
                            init = sym.initializer
                            if init is not None and init.kind != ast.ExpressionKind.Invalid:
                                td: set[tuple[str, int, int]] = set()
                                iv = self.resize(self.lower_expr(init, make_read_fn(cur_e), td, True, cur_l, cur_loc), w, sgn)
                                cur_loc[sym] = self.emit_node(self.fresh(f"_cl_{sanitize_ident(sym.name)}"), iv)
                                ic = self.try_eval_const_int(init, cur_l)
                                if ic is not None:
                                    cur_l[sym] = ic
                                else:
                                    cur_l.pop(sym, None)
                            else:
                                lit = f"UInt<{w}>(0)"
                                cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                        continue
                    cur_e, cur_l, cur_loc = exec_stmt(s, cur_e, cur_l, cur_loc, cur_locs)
                return cur_e, cur_l, cur_loc
            if k == ast.StatementKind.VariableDeclaration:
                return env, loop_env, local_env
            if k == ast.StatementKind.ForLoop:
                iter_envs, final_env, ind_syms = self.unroll_for_loop(stmt, loop_env)
                cur_e = env
                cur_loc = dict(local_env)
                for ie in iter_envs:
                    cur_e, _, cur_loc = exec_stmt(stmt.body, cur_e, ie, cur_loc, local_syms)
                for sym in ind_syms:
                    if sym in final_env and sym in cur_loc:
                        w, sgn = cur_loc[sym].width, cur_loc[sym].signed
                        lit = f"UInt<{w}>({final_env[sym] & ((1 << w) - 1)})"
                        cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                return cur_e, final_env, cur_loc
            if k == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(stmt, loop_env)
                cur_e = env
                cur_loc = dict(local_env)
                for ie in iter_envs:
                    cur_e, _, cur_loc = exec_stmt(stmt.body, cur_e, ie, cur_loc, local_syms)
                return cur_e, loop_env, cur_loc
            if k == ast.StatementKind.ExpressionStatement:
                if stmt.expr.kind == ast.ExpressionKind.Assignment:
                    lhs_sl = self._resolve_sarr_slice(stmt.expr.left, loop_env)
                    if lhs_sl is not None:
                        sa_l, tgt_keys, tgt_dims = lhs_sl
                        rf = make_read_fn(env)
                        d_rhs: set[tuple[str, int, int]] = set()
                        new_env = dict(env)
                        for i, ek in enumerate(tgt_keys):
                            ev = self._lower_sarr_elem_rhs(stmt.expr.right, tgt_dims, i, sa_l.elem_sv_type, rf, d_rhs, True, loop_env, local_env)
                            new_env[ek] = self.emit_node(self.fresh(f"_{self.sigs[ek].fir_name}_s"), ev)
                            deps_by_var[ek] |= d_rhs
                        return new_env, loop_env, local_env
                    targets = self.parse_lhs_targets(stmt.expr.left, loop_env, local_syms)
                    if not targets:
                        return env, loop_env, local_env
                    total_w = sum(t.width for t in targets)
                    rf = make_read_fn(env)
                    d_rhs: set[tuple[str, int, int]] = set()
                    lval_single = None
                    if len(targets) == 1:
                        t0 = targets[0]
                        if t0.kind == "sarr_dyn":
                            lval_single = self._extract_target_lval(t0, None, rf, d_rhs, True, loop_env, local_env, env)
                        else:
                            base_v = local_env.get(t0.sym) if t0.kind.startswith("local_") else env.get(t0.key)
                            lval_single = self._extract_target_lval(t0, base_v, rf, d_rhs, True, loop_env, local_env)
                    rval = self.lower_expr(stmt.expr.right, rf, d_rhs, True, loop_env, local_env, lval_single)
                    rval_u = self.as_uint(self.resize(rval, total_w, False))
                    if len(targets) > 1:
                        rval_u = self.emit_node(self.fresh("_crhs"), rval_u)
                    new_env = dict(env)
                    new_loc = dict(local_env)
                    new_loop = dict(loop_env)
                    pos = total_w
                    for t in targets:
                        pos -= t.width
                        part_v = rval_u if len(targets) == 1 else Val(f"bits({rval_u.expr}, {pos + t.width - 1}, {pos})", t.width, False)
                        if t.kind == "sig_slice":
                            si = self.sigs[t.key]
                            if t.hi == si.width - 1 and t.lo == 0:
                                nv = self.resize(part_v, si.width, si.signed)
                            else:
                                cur_v = new_env.get(t.key, zero_val_for(t.key))
                                nv = self._splice_bits(cur_v, t.hi, t.lo, part_v)
                            new_env[t.key] = self.emit_node(self.fresh(f"_{si.fir_name}_s"), nv)
                            deps_by_var[t.key] |= d_rhs
                        elif t.kind == "sig_dyn":
                            si = self.sigs[t.key]
                            cur_v = new_env.get(t.key, zero_val_for(t.key))
                            idx_v = self.lower_expr(t.idx_expr, rf, d_rhs, True, loop_env, local_env)
                            sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
                            nv = self._splice_dynamic(
                                cur_v, t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, part_v,
                                elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
                                base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
                            )
                            new_env[t.key] = self.emit_node(self.fresh(f"_{si.fir_name}_s"), nv)
                            deps_by_var[t.key] |= d_rhs
                        elif t.kind == "sarr_dyn":
                            new_env = self._apply_sarr_dyn_write(t, new_env, part_v, rf, d_rhs, loop_env, local_env, "s", zero_val_for)
                            for ek in self.scalar_arrays[t.key].elem_keys:
                                deps_by_var[ek] |= d_rhs
                        elif t.kind == "local_slice":
                            cur_v = new_loc[t.sym]
                            nv = self._splice_bits(cur_v, t.hi, t.lo, part_v)
                            new_loc[t.sym] = self.emit_node(self.fresh(f"_cl_{sanitize_ident(t.sym.name)}"), nv)
                            new_loop.pop(t.sym, None)
                        elif t.kind == "local_dyn":
                            cur_v = new_loc[t.sym]
                            idx_v = self.lower_expr(t.idx_expr, rf, d_rhs, True, loop_env, local_env)
                            sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
                            nv = self._splice_dynamic(
                                cur_v, t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, part_v,
                                elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
                                base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
                            )
                            new_loc[t.sym] = self.emit_node(self.fresh(f"_cl_{sanitize_ident(t.sym.name)}"), nv)
                            new_loop.pop(t.sym, None)
                    return new_env, new_loop, new_loc
                return env, loop_env, local_env
            if k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(stmt.conditions[0].expr, loop_env) if len(stmt.conditions) == 1 else None
                if cc is not None:
                    br = stmt.ifTrue if cc != 0 else stmt.ifFalse
                    ne, _, nl = exec_stmt(br, dict(env), dict(loop_env), dict(local_env), local_syms)
                    return ne, loop_env, nl
                d_cond: set[tuple[str, int, int]] = set()
                cval = self.to_bool(self.lower_expr(stmt.conditions[0].expr, make_read_fn(env), d_cond, True, loop_env, local_env))
                cnode = self.emit_node(self.fresh("_cond"), cval)
                t_env, _, t_loc = exec_stmt(stmt.ifTrue, dict(env), dict(loop_env), dict(local_env), local_syms)
                f_env, _, f_loc = exec_stmt(stmt.ifFalse, dict(env), dict(loop_env), dict(local_env), local_syms)
                merged = dict(env)
                for v in set(t_env) | set(f_env):
                    tv = t_env.get(v, zero_val_for(v))
                    fv = f_env.get(v, zero_val_for(v))
                    if tv.expr == fv.expr:
                        merged[v] = tv
                    else:
                        mv = self.emit_node(
                            self.fresh(f"_{self.sigs[v].fir_name}_m"),
                            Val(f"mux({cnode.expr}, {tv.expr}, {fv.expr})", tv.width, tv.signed),
                        )
                        merged[v] = mv
                        deps_by_var[v] |= d_cond
                merged_loc = dict(local_env)
                for sym in set(t_loc) & set(f_loc):
                    if t_loc[sym].expr != f_loc[sym].expr:
                        merged_loc[sym] = self.emit_node(self.fresh("_clm"), Val(f"mux({cnode.expr}, {t_loc[sym].expr}, {f_loc[sym].expr})", t_loc[sym].width, t_loc[sym].signed))
                    else:
                        merged_loc[sym] = t_loc[sym]
                return merged, loop_env, merged_loc
            if k == ast.StatementKind.Case:
                d_sel: set[tuple[str, int, int]] = set()
                read_sel = make_read_fn(env)
                sel_val = self.emit_node(self.fresh("_csel"), self.lower_expr(stmt.expr, read_sel, d_sel, True, loop_env, local_env))
                item_envs = []
                for it in stmt.items:
                    cond_exprs = [
                        self._match_expr_cond(sel_val, ce, read_sel, d_sel, True, loop_env, local_env)
                        for ce in it.expressions
                    ]
                    cond_str = cond_exprs[0]
                    for ce_s in cond_exprs[1:]:
                        cond_str = f"or({cond_str}, {ce_s})"
                    cnode = self.emit_node(self.fresh("_cm"), Val(cond_str, 1, False))
                    ienv, _, iloc = exec_stmt(it.stmt, dict(env), dict(loop_env), dict(local_env), local_syms)
                    item_envs.append((cnode, ienv, iloc))
                def_env, _, def_loc = exec_stmt(stmt.defaultCase, dict(env), dict(loop_env), dict(local_env), local_syms) if stmt.defaultCase else (dict(env), dict(loop_env), dict(local_env))
                all_v = set(def_env)
                for _, ie, _ in item_envs:
                    all_v |= set(ie)
                merged = dict(env)
                for v in all_v:
                    acc = def_env.get(v, zero_val_for(v))
                    for cnode, ie, _ in reversed(item_envs):
                        iv = ie.get(v, zero_val_for(v))
                        if iv.expr != acc.expr:
                            acc = self.emit_node(
                                self.fresh(f"_{self.sigs[v].fir_name}_c"),
                                Val(f"mux({cnode.expr}, {iv.expr}, {acc.expr})", iv.width, iv.signed),
                            )
                            deps_by_var[v] |= d_sel
                    merged[v] = acc
                merged_loc = dict(local_env)
                for sym in set(def_loc):
                    acc = def_loc[sym]
                    for cnode, _, iloc in reversed(item_envs):
                        if sym in iloc and iloc[sym].expr != acc.expr:
                            acc = self.emit_node(self.fresh("_clc"), Val(f"mux({cnode.expr}, {iloc[sym].expr}, {acc.expr})", acc.width, acc.signed))
                    merged_loc[sym] = acc
                return merged, loop_env, merged_loc
            return env, loop_env, local_env

        try:
            final_env, _, _ = exec_stmt(inner, {}, {}, {}, set())
        finally:
            self._capture_aux = prev_cap

        aux_stmts: list[tuple[str, str, str]] = []
        for ln in captured_lines:
            mn = re.match(r"^\s*node\s+([A-Za-z0-9_$]+)\s*=\s*(.+)$", ln)
            if mn:
                aux_stmts.append(("node", mn.group(1), mn.group(2)))
                continue
            mm = re.match(r"^\s*read mport\s+([A-Za-z0-9_$]+)\s*=\s*(.+)$", ln)
            if mm:
                aux_stmts.append(("mport", mm.group(1), mm.group(2)))

        all_deps = set().union(*deps_by_var.values()) if deps_by_var else set()
        for v in assigned_vars:
            si = self.sigs[v]
            self.comb_assigns.append(
                SliceAssign(
                    v,
                    si.width - 1,
                    0,
                    None,
                    lowered_val=final_env[v],
                    deps=set(deps_by_var[v]) | (all_deps if len(assigned_vars) == 1 else set()),
                    aux_stmts=aux_stmts,
                )
            )

    # ---------- Combinational Bit-Slice Pseudo-Loop Decomposition + Tarjan SCC ----------

    def emit_combinational_dag(self) -> None:
        assigns_by_sig: dict[str, list[SliceAssign]] = {}
        for sa in self.comb_assigns:
            assigns_by_sig.setdefault(sa.sig, []).append(sa)

        self._const_sigs = {}
        changed = True
        while changed:
            changed = False
            for sig, sas in assigns_by_sig.items():
                if sig in self._const_sigs or sig in self.reg_names or len(sas) != 1:
                    continue
                sa = sas[0]
                si = self.sigs[sig]
                if sa.hi != si.width - 1 or sa.lo != 0 or sa.lowered_val is not None or sa.rhs_slice is not None or sa.sarr_rhs_idx is not None or sa.rhs_ast is None:
                    continue
                cv = self.try_eval_const_int(sa.rhs_ast, None)
                if cv is not None:
                    self._const_sigs[sig] = cv
                    changed = True

        def collect_read_deps(sig_name: str, rhi: int, rlo: int, d: set[tuple[str, int, int]]) -> Val:
            rsi = self.sigs[sig_name]
            d.add((sig_name, rhi, rlo))
            return Val(f"@@{sig_name}:{rhi}:{rlo}@@", rhi - rlo + 1, rsi.signed if (rhi == rsi.width - 1 and rlo == 0) else False)

        split_sigs: set[str] = set()
        cuts_by_sig: dict[str, set[int]] = {}
        for sig, sas in assigns_by_sig.items():
            si = self.sigs[sig]
            if len(sas) > 1 or any(sa.hi != si.width - 1 or sa.lo != 0 for sa in sas):
                split_sigs.add(sig)
                cuts = {0, si.width}
                for sa in sas:
                    cuts.add(sa.lo)
                    cuts.add(sa.hi + 1)
                cuts_by_sig[sig] = cuts

        ph_pat = re.compile(r"@@([^@:]+):(\d+):(\d+)@@")
        ident_pat = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")

        def collect_needed_aux(sa: SliceAssign) -> list[tuple[str, str, str]]:
            if sa.lowered_val is None or not sa.aux_stmts:
                return []
            aux_map = {aname: (kind, aexpr) for kind, aname, aexpr in sa.aux_stmts}
            order: list[tuple[str, str, str]] = []
            seen: set[str] = set()
            def visit(expr_str: str) -> None:
                stripped = ph_pat.sub(" ", expr_str)
                for tok in ident_pat.findall(stripped):
                    if tok in aux_map and tok not in seen:
                        seen.add(tok)
                        kind, aexpr = aux_map[tok]
                        visit(aexpr)
                        order.append((kind, tok, aexpr))
            visit(sa.lowered_val.expr)
            return order

        needed_aux_by_sa: dict[int, list[tuple[str, str, str]]] = {}
        for sig, sas in assigns_by_sig.items():
            for sa in sas:
                if sa.lowered_val is None and sa.rhs_ast is not None:
                    d: set[tuple[str, int, int]] = set()
                    if sa.sarr_rhs_idx is not None:
                        assert sa.sarr_rhs_dims is not None
                        self._lower_sarr_elem_rhs(
                            sa.rhs_ast, sa.sarr_rhs_dims, sa.sarr_rhs_idx, self.sigs[sig].sv_type,
                            collect_read_deps, d, False, None, None,
                        )
                    else:
                        self.lower_expr(sa.rhs_ast, collect_read_deps, d, emit_mports=False)
                    sa.deps = d
                elif sa.lowered_val is not None:
                    naux = collect_needed_aux(sa)
                    needed_aux_by_sa[id(sa)] = naux
                    real_deps: set[tuple[str, int, int]] = set()
                    for m in ph_pat.finditer(sa.lowered_val.expr):
                        real_deps.add((m.group(1), int(m.group(2)), int(m.group(3))))
                    for _k, _an, ae in naux:
                        for m in ph_pat.finditer(ae):
                            real_deps.add((m.group(1), int(m.group(2)), int(m.group(3))))
                    sa.deps = real_deps
                for rsig, rhi, rlo in sa.deps:
                    if rsig in split_sigs:
                        cuts_by_sig[rsig].add(rlo)
                        cuts_by_sig[rsig].add(rhi + 1)

        unit_to_sa: dict[tuple[str, int, int], SliceAssign] = {}
        sig_atomic_intervals: dict[str, list[tuple[int, int]]] = {}
        for sig, sas in assigns_by_sig.items():
            si = self.sigs[sig]
            if sig in split_sigs:
                pts = sorted(cuts_by_sig[sig])
                intervals = [(pts[i + 1] - 1, pts[i]) for i in range(len(pts) - 1)]
                sig_atomic_intervals[sig] = list(reversed(intervals))
                for hi, lo in intervals:
                    match = [sa for sa in sas if sa.lo <= lo and sa.hi >= hi]
                    if len(match) != 1:
                        fail("MULTI_DRIVER_ERROR", f"{self.fir_mod_name}: slice {sig}[{hi}:{lo}] has {len(match)} drivers")
                    unit_to_sa[(sig, hi, lo)] = match[0]
            else:
                key = (sig, si.width - 1, 0)
                sig_atomic_intervals[sig] = [(si.width - 1, 0)]
                unit_to_sa[key] = sas[0]

        def resolve_dep_units(rsig: str, rhi: int, rlo: int) -> list[tuple[str, int, int]]:
            if rsig not in assigns_by_sig:
                return []
            return [(rsig, ahi, alo) for ahi, alo in sig_atomic_intervals[rsig] if min(ahi, rhi) >= max(alo, rlo)]

        adj: dict[tuple[str, int, int], list[tuple[str, int, int]]] = {}
        for u, sa in unit_to_sa.items():
            edges = set()
            for rsig, rhi, rlo in sa.deps:
                for du in resolve_dep_units(rsig, rhi, rlo):
                    edges.add(du)
            adj[u] = sorted(edges)

        index_counter = 0
        indices: dict[tuple[str, int, int], int] = {}
        lowlink: dict[tuple[str, int, int], int] = {}
        on_stack: set[tuple[str, int, int]] = set()
        stack: list[tuple[str, int, int]] = []
        topo_order: list[tuple[str, int, int]] = []

        def strongconnect(v):
            nonlocal index_counter
            indices[v] = index_counter
            lowlink[v] = index_counter
            index_counter += 1
            stack.append(v)
            on_stack.add(v)
            for w in adj[v]:
                if w == v:
                    fail("COMB_LOOP_ERROR", f"{self.fir_mod_name}: combinational self-loop on {v[0]}[{v[1]}:{v[2]}]")
                if w not in indices:
                    strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            if lowlink[v] == indices[v]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    desc = ", ".join(f"{c[0]}[{c[1]}:{c[2]}]" for c in comp)
                    fail("COMB_LOOP_ERROR", f"{self.fir_mod_name}: combinational loop SCC detected: {desc}")
                topo_order.append(comp[0])

        for u in sorted(unit_to_sa.keys()):
            if u not in indices:
                strongconnect(u)

        emitted_slice: dict[tuple[str, int, int], str] = {}

        def make_read_expr(rsig: str, rhi: int, rlo: int, _deps) -> Val:
            rsi = self.sigs[rsig]
            if rsig in self.reg_effective:
                base = self.reg_effective[rsig]
                if rhi == rsi.width - 1 and rlo == 0:
                    return Val(base, rsi.width, rsi.signed)
                return Val(f"bits({base}, {rhi}, {rlo})", rhi - rlo + 1, False)
            if rsig not in assigns_by_sig:
                if not (rsi.is_port and rsi.port_dir == "input"):
                    fail("UNDRIVEN_SIGNAL_ERROR", f"{self.fir_mod_name}: signal '{rsig}' is read without any driver")
                base = rsi.fir_name
                if rhi == rsi.width - 1 and rlo == 0:
                    return Val(base, rsi.width, rsi.signed)
                return Val(f"bits({base}, {rhi}, {rlo})", rhi - rlo + 1, False)
            pieces = []
            for ahi, alo in sig_atomic_intervals[rsig]:
                oh = min(ahi, rhi)
                ol = max(alo, rlo)
                if oh < ol:
                    continue
                snode = emitted_slice[(rsig, ahi, alo)]
                if oh == ahi and ol == alo:
                    pieces.append(snode)
                else:
                    pieces.append(f"bits({snode}, {oh - alo}, {ol - alo})")
            acc = pieces[-1]
            for p in reversed(pieces[:-1]):
                acc = f"cat({p}, {acc})"
            out_w = rhi - rlo + 1
            if rhi == rsi.width - 1 and rlo == 0 and rsi.signed:
                return Val(f"asSInt({acc})", out_w, True)
            return Val(acc, out_w, False)

        emitted_aux: set[str] = set()

        def expand_ph(expr_str: str) -> str:
            return ph_pat.sub(
                lambda m: make_read_expr(m.group(1), int(m.group(2)), int(m.group(3)), None).expr,
                expr_str,
            )

        for sig, hi, lo in topo_order:
            sa = unit_to_sa[(sig, hi, lo)]
            si = self.sigs[sig]
            dummy_deps: set[tuple[str, int, int]] = set()
            for kind, aname, aexpr in needed_aux_by_sa.get(id(sa), sa.aux_stmts):
                if aname not in emitted_aux:
                    expanded = expand_ph(aexpr)
                    if kind == "node":
                        self.nodes.append(f"    node {aname} = {expanded}")
                    else:
                        self.nodes.append(f"    read mport {aname} = {expanded}")
                    emitted_aux.add(aname)
            if sa.lowered_val is not None:
                val = Val(expand_ph(sa.lowered_val.expr), sa.lowered_val.width, sa.lowered_val.signed)
            elif sa.sarr_rhs_idx is not None:
                assert sa.sarr_rhs_dims is not None
                full_v = self._lower_sarr_elem_rhs(
                    sa.rhs_ast, sa.sarr_rhs_dims, sa.sarr_rhs_idx, si.sv_type,
                    make_read_expr, dummy_deps, True, None, None,
                )
                full_v = self.resize(full_v, sa.hi - sa.lo + 1, si.signed if (sa.hi == si.width - 1 and sa.lo == 0) else False)
                val = full_v if (hi == sa.hi and lo == sa.lo) else Val(f"bits({full_v.expr}, {hi - sa.lo}, {lo - sa.lo})", hi - lo + 1, False)
            else:
                full_v = self.lower_expr(sa.rhs_ast, make_read_expr, dummy_deps, emit_mports=True)
                if sa.rhs_slice is not None:
                    rhi, rlo = sa.rhs_slice
                    full_u = self.as_uint(self.resize(full_v, max(full_v.width, rhi + 1), False))
                    full_v = Val(f"bits({full_u.expr}, {rhi}, {rlo})", rhi - rlo + 1, False)
                full_v = self.resize(full_v, sa.hi - sa.lo + 1, si.signed if (sa.hi == si.width - 1 and sa.lo == 0) else False)
                val = full_v if (hi == sa.hi and lo == sa.lo) else Val(f"bits({full_v.expr}, {hi - sa.lo}, {lo - sa.lo})", hi - lo + 1, False)

            if sig not in split_sigs and not si.is_port:
                node_name = si.fir_name
            else:
                node_name = self.alloc_name(f"{si.fir_name}__{hi}_{lo}", preserve=False)
            self.nodes.append(f"    node {node_name} = {val.expr}")
            emitted_slice[(sig, hi, lo)] = node_name

        for sig in sorted(assigns_by_sig.keys()):
            si = self.sigs[sig]
            if sig in split_sigs:
                pieces = [emitted_slice[(sig, ahi, alo)] for ahi, alo in sig_atomic_intervals[sig]]
                acc = pieces[-1]
                for p in reversed(pieces[:-1]):
                    acc = f"cat({p}, {acc})"
                if si.signed:
                    acc = f"asSInt({acc})"
                full_name = si.fir_name if not si.is_port else self.alloc_name(f"{si.fir_name}__full", preserve=False)
                self.nodes.append(f"    node {full_name} = {acc}")
                self.full_comb_node[sig] = full_name
            else:
                self.full_comb_node[sig] = emitted_slice[(sig, si.width - 1, 0)]

            if si.is_port and si.port_dir == "output":
                self.stmts.append(f"    connect {si.fir_name}, {self.full_comb_node[sig]}")
        self.comb_slice_intervals = sig_atomic_intervals
        self.comb_emitted_slice = emitted_slice
        self._const_sigs = {}
        self._comb_dag_done = True

    # ---------- Child Instance Connections ----------

    def emit_child_decls_and_outputs(self) -> None:
        for ch in self.child_insts:
            self.decls.append(f"    inst {ch.fir_inst} of {ch.fir_mod}")
            for p_orig, p_dir, expr in ch.port_conns:
                if p_dir != ast.ArgumentDirection.Out:
                    continue
                target_expr = expr.left if expr.kind == ast.ExpressionKind.Assignment else expr
                if target_expr.kind == ast.ExpressionKind.EmptyArgument:
                    continue
                if p_orig in ch.child_emitter.scalar_arrays:
                    csa = ch.child_emitter.scalar_arrays[p_orig]
                    lhs_sl = self._resolve_sarr_slice(target_expr)
                    if lhs_sl is None or len(lhs_sl[1]) != len(csa.elem_keys):
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: unpacked array output port '{ch.fir_inst}.{p_orig}' must connect to matching unpacked array")
                    for cek, pek in zip(csa.elem_keys, lhs_sl[1]):
                        cfir_p = ch.child_emitter.sigs[cek].fir_name
                        out_val = Val(f"{ch.fir_inst}.{cfir_p}", csa.elem_width, csa.elem_signed)
                        self.comb_assigns.append(SliceAssign(pek, csa.elem_width - 1, 0, None, lowered_val=out_val, deps=set()))
                    continue
                targets = self.parse_lhs_targets(target_expr)
                csi = ch.child_emitter.sigs[p_orig]
                cfir_port = ch.child_emitter.port_fir_map[p_orig]
                if len(targets) == 1:
                    t = targets[0]
                    if t.kind != "sig_slice":
                        fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic child output target unsupported")
                    out_val = Val(f"{ch.fir_inst}.{cfir_port}", csi.width, csi.signed)
                    self.comb_assigns.append(SliceAssign(t.key, t.hi, t.lo, None, lowered_val=out_val, deps=set()))
                else:
                    total_w = sum(t.width for t in targets)
                    base_v = self.as_uint(self.resize(Val(f"{ch.fir_inst}.{cfir_port}", csi.width, csi.signed), total_w, False))
                    pos = total_w
                    for t in targets:
                        if t.kind != "sig_slice":
                            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: dynamic child concat output target unsupported")
                        pos -= t.width
                        pv = Val(f"bits({base_v.expr}, {pos + t.width - 1}, {pos})", t.width, False)
                        self.comb_assigns.append(SliceAssign(t.key, t.hi, t.lo, None, lowered_val=pv, deps=set()))

    def emit_child_inputs(self) -> None:
        def read_fn(rsig: str, rhi: int, rlo: int, _d) -> Val:
            rsi = self.sigs[rsig]
            if (
                (rhi < rsi.width - 1 or rlo > 0)
                and rsig in self.comb_slice_intervals
                and rsig not in self.reg_effective
            ):
                pieces = []
                for ahi, alo in self.comb_slice_intervals[rsig]:
                    oh = min(ahi, rhi)
                    ol = max(alo, rlo)
                    if oh < ol:
                        continue
                    snode = self.comb_emitted_slice[(rsig, ahi, alo)]
                    if oh == ahi and ol == alo:
                        pieces.append(snode)
                    else:
                        pieces.append(f"bits({snode}, {oh - alo}, {ol - alo})")
                if pieces:
                    acc = pieces[-1]
                    for p in reversed(pieces[:-1]):
                        acc = f"cat({p}, {acc})"
                    return Val(acc, rhi - rlo + 1, False)
            base = self.fir_ref(rsig)
            if rhi == rsi.width - 1 and rlo == 0:
                return Val(base, rsi.width, rsi.signed)
            return Val(f"bits({base}, {rhi}, {rlo})", rhi - rlo + 1, False)

        for ch in self.child_insts:
            for p_orig, p_dir, expr in ch.port_conns:
                if p_dir != ast.ArgumentDirection.In:
                    continue
                if p_orig in ch.child_emitter.scalar_arrays:
                    csa = ch.child_emitter.scalar_arrays[p_orig]
                    d: set[tuple[str, int, int]] = set()
                    for i, cek in enumerate(csa.elem_keys):
                        cfir_p = ch.child_emitter.sigs[cek].fir_name
                        val = self._lower_sarr_elem_rhs(expr, csa.dims, i, csa.elem_sv_type, read_fn, d, True, None, None)
                        self.stmts.append(f"    connect {ch.fir_inst}.{cfir_p}, {val.expr}")
                    continue
                cfir_port = ch.child_emitter.port_fir_map[p_orig]
                csi = ch.child_emitter.sigs[p_orig]
                if csi.is_clock:
                    ce = expr
                    while ce.kind == ast.ExpressionKind.Conversion:
                        ce = ce.operand
                    parent_clk_fir = self.sigs[self._resolve_sig_key(ce)].fir_name
                    self.stmts.append(f"    connect {ch.fir_inst}.{cfir_port}, {parent_clk_fir}")
                else:
                    d: set[tuple[str, int, int]] = set()
                    val = self.lower_expr(expr, read_fn, d, emit_mports=True)
                    val = self.resize(val, csi.width, csi.signed)
                    self.stmts.append(f"    connect {ch.fir_inst}.{cfir_port}, {val.expr}")

    # ---------- Lower Memories & Sequential Blocks ----------

    def emit_mem_decls(self) -> None:
        for mi in self.mems.values():
            self.decls.append(f"    cmem {mi.fir_name} : UInt<{mi.elem_width}>[{mi.depth}]")

    def _prepare_split_seq_regs(self) -> None:
        reg_to_blks: dict[str, list[int]] = {}
        for bi, (blk, _clk_sig, _spec) in enumerate(self.seq_blocks):
            inner = blk.body.stmt
            for r in sorted(self.collect_assigned_vars(inner, include_mem=False)):
                reg_to_blks.setdefault(r, []).append(bi)

        multi_regs = [r for r, blks in reg_to_blks.items() if len(blks) > 1]
        if not multi_regs:
            return

        def collect_mask(stmts: list, target_r: str, env: dict[object, int], locs: set[object]) -> int:
            mask = 0
            cur_env = dict(env)
            cur_locs = set(locs)
            for s in stmts:
                if s is None or s.kind == ast.StatementKind.Empty:
                    continue
                k = s.kind
                if k == ast.StatementKind.VariableDeclaration:
                    cur_locs.add(s.symbol)
                elif k == ast.StatementKind.Block:
                    mask |= collect_mask(self.flatten_stmts(s.body), target_r, dict(cur_env), set(cur_locs))
                elif k == ast.StatementKind.List:
                    mask |= collect_mask(self.flatten_stmts(s), target_r, cur_env, cur_locs)
                elif k == ast.StatementKind.ForLoop:
                    iter_envs, cur_env, _ = self.unroll_for_loop(s, cur_env)
                    for ie in iter_envs:
                        mask |= collect_mask(self.flatten_stmts(s.body), target_r, ie, set(cur_locs))
                elif k == ast.StatementKind.ForeachLoop:
                    iter_envs, _ = self._unroll_foreach_loop(s, cur_env)
                    for ie in iter_envs:
                        mask |= collect_mask(self.flatten_stmts(s.body), target_r, ie, set(cur_locs))
                elif k == ast.StatementKind.ExpressionStatement:
                    if s.expr.kind == ast.ExpressionKind.Assignment:
                        if self._parse_mem_lhs(s.expr.left, cur_env) is not None:
                            continue
                        if self._resolve_sarr_slice(s.expr.left, cur_env) is not None:
                            continue
                        for t in self.parse_lhs_targets(s.expr.left, cur_env, cur_locs):
                            if t.kind == "sig_dyn" and t.key == target_r:
                                fail(
                                    "UNSUPPORTED_ERROR",
                                    f"{self.fir_mod_name}: register '{target_r}' driven dynamically across multiple sequential blocks",
                                )
                            elif t.kind == "sig_slice" and t.key == target_r:
                                mask |= ((1 << (t.hi - t.lo + 1)) - 1) << t.lo
                elif k == ast.StatementKind.Conditional:
                    cc = self.try_eval_const_int(s.conditions[0].expr, cur_env) if len(s.conditions) == 1 else None
                    if cc is not None:
                        br = s.ifTrue if cc != 0 else s.ifFalse
                        if br is not None:
                            mask |= collect_mask(self.flatten_stmts(br), target_r, dict(cur_env), set(cur_locs))
                    else:
                        mask |= collect_mask(self.flatten_stmts(s.ifTrue), target_r, dict(cur_env), set(cur_locs))
                        if s.ifFalse is not None:
                            mask |= collect_mask(self.flatten_stmts(s.ifFalse), target_r, dict(cur_env), set(cur_locs))
                elif k == ast.StatementKind.Case:
                    for it in s.items:
                        mask |= collect_mask(self.flatten_stmts(it.stmt), target_r, dict(cur_env), set(cur_locs))
                    if s.defaultCase is not None:
                        mask |= collect_mask(self.flatten_stmts(s.defaultCase), target_r, dict(cur_env), set(cur_locs))
            return mask

        def mask_to_ranges(m: int, width: int) -> list[tuple[int, int]]:
            ranges: list[tuple[int, int]] = []
            lo = None
            for b in range(width):
                bit = (m >> b) & 1
                if bit and lo is None:
                    lo = b
                elif not bit and lo is not None:
                    ranges.append((b - 1, lo))
                    lo = None
            if lo is not None:
                ranges.append((width - 1, lo))
            return ranges

        for r in multi_regs:
            si = self.sigs[r]
            used_mask = 0
            slices_info: list[tuple[int, int, str, int]] = []
            for bi in reg_to_blks[r]:
                blk, _clk_sig, spec = self.seq_blocks[bi]
                blk_mask = collect_mask(self.flatten_stmts(blk.body.stmt), r, {}, set())
                if blk_mask == 0:
                    continue
                if used_mask & blk_mask:
                    fail(
                        "MULTI_DRIVER_ERROR",
                        f"{self.fir_mod_name}: register '{r}' has overlapping bits driven by multiple sequential blocks",
                    )
                used_mask |= blk_mask
                for hi, lo in mask_to_ranges(blk_mask, si.width):
                    sub_key = f"{r}__bs{hi}_{lo}"
                    sub_fir = self.alloc_name(f"{si.fir_name}__bs{hi}_{lo}", preserve=False)
                    self.sigs[sub_key] = SigInfo(
                        name=sub_key,
                        fir_name=sub_fir,
                        width=hi - lo + 1,
                        signed=False,
                        left=hi - lo,
                        right=0,
                        is_port=False,
                        is_reg=True,
                    )
                    self.reg_names.add(sub_key)
                    slices_info.append((hi, lo, sub_key, bi))
                    self.split_reg_blk_keys.setdefault((bi, r), []).append(sub_key)
                    # Assemble reset constant for this sub-range from spec.slice_inits / spec.init_vals
                    if r in spec.init_vals:
                        m_init = re.fullmatch(r"UInt<\d+>\((\d+)\)", spec.init_vals[r].expr)
                        if m_init:
                            val = (int(m_init.group(1)) >> lo) & ((1 << (hi - lo + 1)) - 1)
                            spec.init_vals[sub_key] = Val(f"UInt<{hi - lo + 1}>({val})", hi - lo + 1, False)
                    elif spec.slice_inits:
                        sub_val = 0
                        hit_any = False
                        for (sr, shi, slo), sv in spec.slice_inits.items():
                            if sr != r:
                                continue
                            oh, ol = min(shi, hi), max(slo, lo)
                            if oh >= ol:
                                m_sv = re.fullmatch(r"UInt<\d+>\((\d+)\)", sv.expr)
                                if m_sv:
                                    part = (int(m_sv.group(1)) >> (ol - slo)) & ((1 << (oh - ol + 1)) - 1)
                                    sub_val |= part << (ol - lo)
                                    hit_any = True
                        if hit_any:
                            spec.init_vals[sub_key] = Val(f"UInt<{hi - lo + 1}>({sub_val})", hi - lo + 1, False)
            if slices_info:
                self.split_reg_slices[r] = slices_info

    def _remap_seq_targets(self, targets: list[LhsTarget]) -> list[LhsTarget]:
        if not self.split_reg_slices:
            return targets
        out: list[LhsTarget] = []
        for t in targets:
            if t.kind == "sig_slice" and t.key in self.split_reg_slices:
                matched = None
                for bhi, blo, sub_key, _bi in self.split_reg_slices[t.key]:
                    if bhi >= t.hi and t.lo >= blo:
                        matched = (bhi, blo, sub_key)
                        break
                if matched is None:
                    fail(
                        "UNSUPPORTED_ERROR",
                        f"{self.fir_mod_name}: split register slice '{t.key}[{t.hi}:{t.lo}]' spans multiple sequential blocks",
                    )
                _bhi, blo, sub_key = matched
                out.append(LhsTarget(kind="sig_slice", key=sub_key, sym=t.sym, hi=t.hi - blo, lo=t.lo - blo, width=t.width))
            else:
                out.append(t)
        return out

    def _expand_split_reg_set(self, regs: set[str], blk_idx: int | None = None) -> set[str]:
        if not self.split_reg_slices:
            return regs
        out: set[str] = set()
        for r in regs:
            if r in self.split_reg_slices:
                if blk_idx is not None:
                    out.update(self.split_reg_blk_keys.get((blk_idx, r), []))
                else:
                    for _bhi, _blo, sub_key, _bi in self.split_reg_slices[r]:
                        out.add(sub_key)
            else:
                out.add(r)
        return out

    def emit_sequential_decls(self) -> None:
        self._prepare_split_seq_regs()
        for bi, (blk, clk_sig, spec) in enumerate(self.seq_blocks):
            clk_fir = self.sigs[clk_sig].fir_name
            inner = blk.body.stmt
            assigned = sorted(self.collect_assigned_vars(inner, include_mem=False))
            decl_regs: list[str] = []
            for r in assigned:
                if r in self.split_reg_slices:
                    decl_regs.extend(self.split_reg_blk_keys.get((bi, r), []))
                else:
                    decl_regs.append(r)
            # If a non-split block only matched partial-slice sync reset constants, keep legacy 'none' handling
            eff_kind = spec.kind
            if eff_kind in ("sync_low", "sync_high") and spec.slice_inits:
                if any((r not in self.split_reg_slices and r not in spec.init_vals) for r in assigned):
                    eff_kind = "none"
                    spec.kind = "none"
            if eff_kind == "async":
                rst_fir = self.sigs[spec.rst_sig].fir_name
                arst_cond = rst_fir if spec.rst_active_high else f"eq({rst_fir}, UInt<1>(0))"
                arst_node = self.fresh("__arst_active")
                self.nodes.append(f"    node {arst_node} = {arst_cond}")
                spec.cond_val = Val(arst_node, 1, False)
                for r in decl_regs:
                    si = self.sigs[r]
                    rstore = self.alloc_name(f"{si.fir_name}_reg", preserve=False)
                    self.decls.append(f"    reg {rstore} : UInt<{si.width}>, {clk_fir}")
                    init_v = spec.init_vals.get(r, Val(f"UInt<{si.width}>(0)", si.width, False))
                    eff_name = self.alloc_name(f"{si.fir_name}_eff", preserve=False)
                    self.nodes.append(f"    node {eff_name} = mux({arst_node}, {init_v.expr}, {rstore})")
                    self.reg_effective[r] = eff_name
            elif eff_kind == "sync_low":
                rst_w = self.emitted_rst_wires.get(spec.rst_sig)
                if rst_w is None:
                    rst_fir = self.sigs[spec.rst_sig].fir_name
                    rst_w = self.alloc_name(f"__rst_hi_{rst_fir}", preserve=False)
                    self.decls.append(f"    wire {rst_w} : UInt<1>")
                    self.nodes.append(f"    connect {rst_w}, eq({rst_fir}, UInt<1>(0))")
                    self.emitted_rst_wires[spec.rst_sig] = rst_w
                spec.cond_val = Val(rst_w, 1, False)
                for r in decl_regs:
                    si = self.sigs[r]
                    rstore = self.alloc_name(f"{si.fir_name}_reg", preserve=False)
                    init_v = spec.init_vals.get(r, Val(f"UInt<{si.width}>(0)", si.width, False))
                    self.decls.append(f"    regreset {rstore} : UInt<{si.width}>, {clk_fir}, {rst_w}, {init_v.expr}")
                    self.reg_effective[r] = rstore
            else:
                for r in decl_regs:
                    si = self.sigs[r]
                    rstore = self.alloc_name(f"{si.fir_name}_reg", preserve=False)
                    self.decls.append(f"    reg {rstore} : UInt<{si.width}>, {clk_fir}")
                    self.reg_effective[r] = rstore

        for r, slices in self.split_reg_slices.items():
            si = self.sigs[r]
            ordered = sorted(slices, key=lambda x: x[0], reverse=True)
            parts: list[str] = []
            cur_bit = si.width - 1
            for hi, lo, sub_key, _bi in ordered:
                if hi < cur_bit:
                    gap = cur_bit - hi
                    parts.append(f"UInt<{gap}>(0)")
                parts.append(self.reg_effective[sub_key])
                cur_bit = lo - 1
            if cur_bit >= 0:
                parts.append(f"UInt<{cur_bit + 1}>(0)")
            expr = parts[-1]
            for p in reversed(parts[:-1]):
                expr = f"cat({p}, {expr})"
            if si.signed:
                expr = f"asSInt({expr})"
            eff_name = self.alloc_name(f"{si.fir_name}_eff", preserve=False)
            self.nodes.append(f"    node {eff_name} = {expr}")
            self.reg_effective[r] = eff_name

    def _reg_lhs_name(self, r: str) -> str:
        reg_lhs = self.reg_effective[r]
        return (reg_lhs[:-4] + "_reg") if reg_lhs.endswith("_eff") else reg_lhs

    def lower_seq_stmts(
        self,
        stmts: list,
        indent: str,
        in_when: bool,
        partial_regs: set[str] | None = None,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
        local_syms: set[object] | None = None,
    ) -> tuple[list[str], dict[object, int]]:
        lines: list[str] = []
        skip_regs = partial_regs if partial_regs else set()
        cur_loop = dict(loop_env) if loop_env else {}
        cur_loc = dict(local_env) if local_env else {}
        cur_locs = set(local_syms) if local_syms else set()

        def read_fn(rsig: str, rhi: int, rlo: int, _d) -> Val:
            rsi = self.sigs[rsig]
            base = self.fir_ref(rsig)
            if rhi == rsi.width - 1 and rlo == 0:
                return Val(base, rsi.width, rsi.signed)
            return Val(f"bits({base}, {rhi}, {rlo})", rhi - rlo + 1, False)

        for s in stmts:
            k = s.kind
            if k == ast.StatementKind.Empty:
                continue
            if k == ast.StatementKind.VariableDeclaration:
                sym = s.symbol
                cur_locs.add(sym)
                if getattr(sym.type, "isIntegral", False):
                    w, sgn = int(sym.type.bitWidth), bool(sym.type.isSigned)
                    init = sym.initializer
                    if init is not None and init.kind != ast.ExpressionKind.Invalid:
                        d: set[tuple[str, int, int]] = set()
                        iv = self.resize(self.lower_expr(init, read_fn, d, True, cur_loop, cur_loc), w, sgn)
                        cur_loc[sym] = self.emit_node(self.fresh(f"_sl_{sanitize_ident(sym.name)}"), iv)
                        ic = self.try_eval_const_int(init, cur_loop)
                        if ic is not None:
                            cur_loop[sym] = ic
                        else:
                            cur_loop.pop(sym, None)
                    else:
                        lit = f"UInt<{w}>(0)"
                        cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                continue
            if k == ast.StatementKind.Block:
                bl, _ = self.lower_seq_stmts(self.flatten_stmts(s.body), indent, in_when, skip_regs, dict(cur_loop), dict(cur_loc), set(cur_locs))
                lines.extend(bl)
            elif k == ast.StatementKind.List:
                ll, cur_loop = self.lower_seq_stmts(self.flatten_stmts(s), indent, in_when, skip_regs, cur_loop, cur_loc, cur_locs)
                lines.extend(ll)
            elif k == ast.StatementKind.ForLoop:
                # Registers assigned inside for loops are handled by partial_regs symbolic env
                _, cur_loop, _ = self.unroll_for_loop(s, cur_loop)
            elif k == ast.StatementKind.ForeachLoop:
                pass
            elif k == ast.StatementKind.ExpressionStatement:
                if s.expr.kind == ast.ExpressionKind.Assignment:
                    if self._parse_mem_lhs(s.expr.left, cur_loop) is not None:
                        continue
                    lhs_sl = self._resolve_sarr_slice(s.expr.left, cur_loop)
                    if lhs_sl is not None:
                        sa_l, tgt_keys, tgt_dims = lhs_sl
                        d = set()
                        for i, ek in enumerate(tgt_keys):
                            if ek in skip_regs:
                                continue
                            ev = self._lower_sarr_elem_rhs(s.expr.right, tgt_dims, i, sa_l.elem_sv_type, read_fn, d, True, cur_loop, cur_loc)
                            lines.append(f"{indent}connect {self._reg_lhs_name(ek)}, {ev.expr}")
                        continue
                    targets = self._remap_seq_targets(self.parse_lhs_targets(s.expr.left, cur_loop, cur_locs))
                    emit_targets = [t for t in targets if t.kind == "sig_slice" and t.key not in skip_regs]
                    if not emit_targets and all(t.kind in ("sig_slice", "sig_dyn", "sarr_dyn") for t in targets):
                        continue
                    total_w = sum(t.width for t in targets)
                    d = set()
                    lval_single = None
                    if len(targets) == 1:
                        t0 = targets[0]
                        if t0.kind.startswith("local_"):
                            lval_single = self._extract_target_lval(t0, cur_loc.get(t0.sym), read_fn, d, True, cur_loop, cur_loc)
                        elif t0.kind == "sig_slice":
                            lval_single = read_fn(t0.key, t0.hi, t0.lo, d)
                    rval = self.lower_expr(s.expr.right, read_fn, d, True, cur_loop, cur_loc, lval_single)
                    if len(targets) == 1 and targets[0].kind == "local_slice":
                        t0 = targets[0]
                        nv = self._splice_bits(cur_loc[t0.sym], t0.hi, t0.lo, rval)
                        cur_loc[t0.sym] = self.emit_node(self.fresh(f"_sl_{sanitize_ident(t0.sym.name)}"), nv)
                        cur_loop.pop(t0.sym, None)
                        continue
                    rval_u = self.as_uint(self.resize(rval, total_w, False))
                    if len(targets) > 1 and emit_targets:
                        rval_u = self.emit_node(self.fresh("_srhs"), rval_u)
                    pos = total_w
                    for t in targets:
                        pos -= t.width
                        if t.kind != "sig_slice" or t.key in skip_regs:
                            continue
                        si = self.sigs[t.key]
                        pv = rval_u if len(targets) == 1 else Val(f"bits({rval_u.expr}, {pos + t.width - 1}, {pos})", t.width, False)
                        pv = self.resize(pv, si.width, si.signed)
                        lines.append(f"{indent}connect {self._reg_lhs_name(t.key)}, {pv.expr}")
            elif k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(s.conditions[0].expr, cur_loop) if len(s.conditions) == 1 else None
                if cc is not None:
                    br = s.ifTrue if cc != 0 else s.ifFalse
                    if br is not None:
                        bl, _ = self.lower_seq_stmts(self.flatten_stmts(br), indent, in_when, skip_regs, dict(cur_loop), dict(cur_loc), set(cur_locs))
                        lines.extend(bl)
                    continue
                tb, _ = self.lower_seq_stmts(self.flatten_stmts(s.ifTrue), indent + "  ", True, skip_regs, dict(cur_loop), dict(cur_loc), set(cur_locs))
                fb, _ = self.lower_seq_stmts(self.flatten_stmts(s.ifFalse), indent + "  ", True, skip_regs, dict(cur_loop), dict(cur_loc), set(cur_locs)) if s.ifFalse is not None else ([], cur_loop)
                if not tb and not fb:
                    continue
                d = set()
                cval = self.to_bool(self.lower_expr(s.conditions[0].expr, read_fn, d, True, cur_loop, cur_loc))
                cnode = self.emit_node(self.fresh("_scond"), cval)
                lines.append(f"{indent}when {cnode.expr} :")
                lines.extend(tb if tb else [f"{indent}  skip"])
                if fb:
                    lines.append(f"{indent}else :")
                    lines.extend(fb)
            elif k == ast.StatementKind.Case:
                assigned_here = self._expand_split_reg_set(self.collect_assigned_vars(s, include_mem=False, loop_env=cur_loop, local_syms=cur_locs)) - skip_regs
                if not assigned_here:
                    continue
                d = set()
                sel_val = self.lower_expr(s.expr, read_fn, d, True, cur_loop, cur_loc)
                sel_v = self.emit_node(self.fresh("_scsel"), sel_val)
                lines.extend(self._lower_case_seq(sel_v, s, indent, read_fn, skip_regs, cur_loop, cur_loc, cur_locs))
        return lines, cur_loop

    def _has_mem_write(
        self,
        stmts: list,
        loop_env: dict[object, int] | None = None,
        local_syms: set[object] | None = None,
    ) -> bool:
        cur_loop = dict(loop_env) if loop_env else {}
        cur_locs = set(local_syms) if local_syms else set()
        for s in stmts:
            if s is None or s.kind == ast.StatementKind.Empty:
                continue
            if s.kind == ast.StatementKind.VariableDeclaration:
                cur_locs.add(s.symbol)
                continue
            if s.kind == ast.StatementKind.ForLoop:
                iter_envs, cur_loop, _ = self.unroll_for_loop(s, cur_loop)
                for ie in iter_envs:
                    if self.collect_assigned_vars(s.body, include_mem=True, loop_env=ie, local_syms=cur_locs) & set(self.mems.keys()):
                        return True
                continue
            if s.kind == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(s, cur_loop)
                for ie in iter_envs:
                    if self.collect_assigned_vars(s.body, include_mem=True, loop_env=ie, local_syms=cur_locs) & set(self.mems.keys()):
                        return True
                continue
            if self.collect_assigned_vars(s, include_mem=True, loop_env=cur_loop, local_syms=cur_locs) & set(self.mems.keys()):
                return True
        return False

    def _apply_mem_write(
        self,
        txns: dict[str, MemWriteTxn],
        mem_nm: str,
        addr_expr,
        hi: int,
        lo: int,
        rhs_expr,
        read_fn,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
    ) -> dict[str, MemWriteTxn]:
        mi = self.mems[mem_nm]
        if hi < lo or lo < 0 or hi >= mi.elem_width:
            fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: out-of-range slice [{hi}:{lo}] on memory '{mem_nm}'")
        akey = self._expr_addr_key(addr_expr, loop_env)
        d: set[tuple[str, int, int]] = set()
        idx_v = self.lower_expr(addr_expr, read_fn, d, True, loop_env, local_env)
        addr_v = self.emit_node(self.fresh("__maddr"), self._lower_mem_addr_val(mi, idx_v))
        sw = hi - lo + 1
        rhs_v = self.as_uint(self.resize(self.lower_expr(rhs_expr, read_fn, d, True, loop_env, local_env), sw, False))
        full_mask_int = (1 << mi.elem_width) - 1
        smask_int = ((1 << sw) - 1) << lo
        smask_val = Val(f"UInt<{mi.elem_width}>({smask_int})", mi.elem_width, False)
        is_full = (lo == 0 and hi == mi.elem_width - 1)
        if is_full:
            aligned_rhs = rhs_v
        else:
            shifted_expr = f"shl({rhs_v.expr}, {lo})" if lo > 0 else rhs_v.expr
            aligned_rhs = self.emit_node(
                self.fresh("__mwdata"),
                self.resize(Val(shifted_expr, sw + lo, False), mi.elem_width, False),
            )

        out = dict(txns)
        if mem_nm not in out:
            out[mem_nm] = MemWriteTxn(
                en=Val("UInt<1>(1)", 1, False),
                addr_val=addr_v,
                addr_key=akey,
                mask=smask_val,
                data=aligned_rhs,
                static_mask_int=smask_int,
                full_when_en=is_full,
            )
            return out

        cur = out[mem_nm]
        if cur.addr_key != akey:
            fail(
                "MULTI_WRITE_MEM_ERROR",
                f"{self.fir_mod_name}: memory '{mem_nm}' has multiple concurrent write addresses in the same cycle",
            )
        new_en = Val("UInt<1>(1)", 1, False)
        if is_full:
            out[mem_nm] = MemWriteTxn(
                en=new_en,
                addr_val=cur.addr_val,
                addr_key=cur.addr_key,
                mask=Val(f"UInt<{mi.elem_width}>({full_mask_int})", mi.elem_width, False),
                data=aligned_rhs,
                static_mask_int=full_mask_int,
                full_when_en=True,
            )
            return out

        if cur.static_mask_int is not None:
            new_mask_int = cur.static_mask_int | smask_int
            new_mask = Val(f"UInt<{mi.elem_width}>({new_mask_int})", mi.elem_width, False)
            new_full = (new_mask_int == full_mask_int)
        else:
            new_mask_int = None
            new_mask = self.emit_node(
                self.fresh("__mmask"),
                Val(f"or({cur.mask.expr}, {smask_val.expr})", mi.elem_width, False),
            )
            new_full = cur.full_when_en

        inv_smask = full_mask_int ^ smask_int
        new_data = self.emit_node(
            self.fresh("__mwdata"),
            Val(
                f"or(and({cur.data.expr}, UInt<{mi.elem_width}>({inv_smask})), {aligned_rhs.expr})",
                mi.elem_width,
                False,
            ),
        )
        out[mem_nm] = MemWriteTxn(
            en=new_en,
            addr_val=cur.addr_val,
            addr_key=cur.addr_key,
            mask=new_mask,
            data=new_data,
            static_mask_int=new_mask_int,
            full_when_en=new_full,
        )
        return out

    def _merge_mem_txns(
        self,
        cnode: Val,
        t_txns: dict[str, MemWriteTxn],
        f_txns: dict[str, MemWriteTxn],
    ) -> dict[str, MemWriteTxn]:
        merged: dict[str, MemWriteTxn] = {}
        not_cnode: Val | None = None
        for mem_nm in sorted(set(t_txns) | set(f_txns)):
            mi = self.mems[mem_nm]
            in_t = mem_nm in t_txns
            in_f = mem_nm in f_txns
            if in_t and not in_f:
                t = t_txns[mem_nm]
                en = cnode if t.en.expr == "UInt<1>(1)" else self.emit_node(
                    self.fresh("__men"), Val(f"and({cnode.expr}, {t.en.expr})", 1, False)
                )
                mask = self.emit_node(
                    self.fresh("__mmask"), Val(f"mux({cnode.expr}, {t.mask.expr}, UInt<{mi.elem_width}>(0))", mi.elem_width, False)
                )
                merged[mem_nm] = MemWriteTxn(
                    en=en,
                    addr_val=t.addr_val,
                    addr_key=t.addr_key,
                    mask=mask,
                    data=t.data,
                    static_mask_int=None,
                    full_when_en=t.full_when_en,
                )
            elif in_f and not in_t:
                f = f_txns[mem_nm]
                if not_cnode is None:
                    not_cnode = self.emit_node(self.fresh("__mnc"), Val(f"not({cnode.expr})", 1, False))
                en = not_cnode if f.en.expr == "UInt<1>(1)" else self.emit_node(
                    self.fresh("__men"), Val(f"and({not_cnode.expr}, {f.en.expr})", 1, False)
                )
                mask = self.emit_node(
                    self.fresh("__mmask"), Val(f"mux({cnode.expr}, UInt<{mi.elem_width}>(0), {f.mask.expr})", mi.elem_width, False)
                )
                merged[mem_nm] = MemWriteTxn(
                    en=en,
                    addr_val=f.addr_val,
                    addr_key=f.addr_key,
                    mask=mask,
                    data=f.data,
                    static_mask_int=None,
                    full_when_en=f.full_when_en,
                )
            else:
                t = t_txns[mem_nm]
                f = f_txns[mem_nm]
                if t.en.expr == f.en.expr and t.addr_key == f.addr_key and t.mask.expr == f.mask.expr and t.data.expr == f.data.expr:
                    merged[mem_nm] = t
                    continue
                en = t.en if t.en.expr == f.en.expr else self.emit_node(
                    self.fresh("__men"), Val(f"mux({cnode.expr}, {t.en.expr}, {f.en.expr})", 1, False)
                )
                if t.addr_key == f.addr_key:
                    addr_val, addr_key = t.addr_val, t.addr_key
                else:
                    addr_val = self.emit_node(
                        self.fresh("__maddr"), Val(f"mux({cnode.expr}, {t.addr_val.expr}, {f.addr_val.expr})", mi.addr_width, False)
                    )
                    addr_key = self.fresh("__maddr_mux")
                mask = t.mask if t.mask.expr == f.mask.expr else self.emit_node(
                    self.fresh("__mmask"), Val(f"mux({cnode.expr}, {t.mask.expr}, {f.mask.expr})", mi.elem_width, False)
                )
                data = t.data if t.data.expr == f.data.expr else self.emit_node(
                    self.fresh("__mwdata"), Val(f"mux({cnode.expr}, {t.data.expr}, {f.data.expr})", mi.elem_width, False)
                )
                static_mask = t.static_mask_int if (t.static_mask_int is not None and t.static_mask_int == f.static_mask_int) else None
                merged[mem_nm] = MemWriteTxn(
                    en=en,
                    addr_val=addr_val,
                    addr_key=addr_key,
                    mask=mask,
                    data=data,
                    static_mask_int=static_mask,
                    full_when_en=(t.full_when_en and f.full_when_en),
                )
        return merged

    def _lower_seq_mem_stmts(
        self,
        stmts: list,
        cur_txns: dict[str, MemWriteTxn],
        read_fn,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
        local_syms: set[object] | None = None,
    ) -> dict[str, MemWriteTxn]:
        txns = dict(cur_txns)
        cur_loop = dict(loop_env) if loop_env else {}
        cur_loc = dict(local_env) if local_env else {}
        cur_locs = set(local_syms) if local_syms else set()
        for s in stmts:
            k = s.kind
            if k == ast.StatementKind.Empty:
                continue
            if k == ast.StatementKind.VariableDeclaration:
                sym = s.symbol
                cur_locs.add(sym)
                if getattr(sym.type, "isIntegral", False):
                    w, sgn = int(sym.type.bitWidth), bool(sym.type.isSigned)
                    init = sym.initializer
                    if init is not None and init.kind != ast.ExpressionKind.Invalid:
                        d: set[tuple[str, int, int]] = set()
                        iv = self.resize(self.lower_expr(init, read_fn, d, True, cur_loop, cur_loc), w, sgn)
                        cur_loc[sym] = self.emit_node(self.fresh(f"_ml_{sanitize_ident(sym.name)}"), iv)
                        ic = self.try_eval_const_int(init, cur_loop)
                        if ic is not None:
                            cur_loop[sym] = ic
                        else:
                            cur_loop.pop(sym, None)
                    else:
                        lit = f"UInt<{w}>(0)"
                        cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                continue
            if k == ast.StatementKind.Block:
                txns = self._lower_seq_mem_stmts(self.flatten_stmts(s.body), txns, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
            elif k == ast.StatementKind.List:
                txns = self._lower_seq_mem_stmts(self.flatten_stmts(s), txns, read_fn, cur_loop, cur_loc, cur_locs)
            elif k == ast.StatementKind.ForLoop:
                iter_envs, final_env, _ = self.unroll_for_loop(s, cur_loop)
                for ie in iter_envs:
                    txns = self._lower_seq_mem_stmts(self.flatten_stmts(s.body), txns, read_fn, ie, dict(cur_loc), cur_locs)
                cur_loop = final_env
            elif k == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(s, cur_loop)
                for ie in iter_envs:
                    txns = self._lower_seq_mem_stmts(self.flatten_stmts(s.body), txns, read_fn, ie, dict(cur_loc), cur_locs)
            elif k == ast.StatementKind.ExpressionStatement:
                if s.expr.kind == ast.ExpressionKind.Assignment:
                    mem_lhs = self._parse_mem_lhs(s.expr.left, cur_loop)
                    if mem_lhs is not None:
                        mem_nm, addr_expr, hi, lo = mem_lhs
                        txns = self._apply_mem_write(txns, mem_nm, addr_expr, hi, lo, s.expr.right, read_fn, cur_loop, cur_loc)
            elif k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(s.conditions[0].expr, cur_loop) if len(s.conditions) == 1 else None
                if cc is not None:
                    br = s.ifTrue if cc != 0 else s.ifFalse
                    if br is not None:
                        txns = self._lower_seq_mem_stmts(self.flatten_stmts(br), txns, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    continue
                t_list = self.flatten_stmts(s.ifTrue)
                f_list = self.flatten_stmts(s.ifFalse) if s.ifFalse is not None else []
                if not self._has_mem_write(t_list, cur_loop, cur_locs) and not self._has_mem_write(f_list, cur_loop, cur_locs):
                    continue
                d = set()
                cval = self.to_bool(self.lower_expr(s.conditions[0].expr, read_fn, d, True, cur_loop, cur_loc))
                cnode = self.emit_node(self.fresh("_mcond"), cval)
                t_txns = self._lower_seq_mem_stmts(t_list, dict(txns), read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                f_txns = self._lower_seq_mem_stmts(f_list, dict(txns), read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                txns = self._merge_mem_txns(cnode, t_txns, f_txns)
            elif k == ast.StatementKind.Case:
                if not (self.collect_assigned_vars(s, include_mem=True, loop_env=cur_loop, local_syms=cur_locs) & set(self.mems.keys())):
                    continue
                d = set()
                sel_v = self.emit_node(self.fresh("_mcsel"), self.lower_expr(s.expr, read_fn, d, True, cur_loop, cur_loc))
                acc_txns = (
                    self._lower_seq_mem_stmts(self.flatten_stmts(s.defaultCase), dict(txns), read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    if s.defaultCase is not None
                    else dict(txns)
                )
                for it in reversed(s.items):
                    cond_exprs = [
                        self._match_expr_cond(sel_v, ce, read_fn, d, True, cur_loop, cur_loc)
                        for ce in it.expressions
                    ]
                    cond_str = cond_exprs[0]
                    for ce_s in cond_exprs[1:]:
                        cond_str = f"or({cond_str}, {ce_s})"
                    cnode = self.emit_node(self.fresh("_mcm"), Val(cond_str, 1, False))
                    arm_txns = self._lower_seq_mem_stmts(self.flatten_stmts(it.stmt), dict(txns), read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    acc_txns = self._merge_mem_txns(cnode, arm_txns, acc_txns)
                txns = acc_txns
        return txns

    def _emit_mem_write_txns(self, txns: dict[str, MemWriteTxn], indent: str) -> list[str]:
        lines: list[str] = []
        clk_fir = self.sigs[self.clock_name].fir_name
        for mem_nm, txn in txns.items():
            if mem_nm in self.written_mems:
                fail("MULTI_WRITE_MEM_ERROR", f"{self.fir_mod_name}: memory '{mem_nm}' written by multiple procedural blocks")
            self.written_mems.add(mem_nm)
            mi = self.mems[mem_nm]
            waddr = self.fresh("__waddr")
            self._push_aux_line(f"    node {waddr} = {txn.addr_val.expr}")
            if txn.full_when_en:
                final_wdata = txn.data.expr
            else:
                rmw_old = self.fresh("__rmw_old")
                self._push_aux_line(f"    read mport {rmw_old} = {mi.fir_name}[{waddr}], {clk_fir}")
                rmw_data = self.fresh("__rmw_data")
                self._push_aux_line(
                    f"    node {rmw_data} = or(and({rmw_old}, not({txn.mask.expr})), and({txn.data.expr}, {txn.mask.expr}))"
                )
                final_wdata = rmw_data
            wmp = self.fresh("__wmp")
            self._push_aux_line(f"    write mport {wmp} = {mi.fir_name}[{waddr}], {clk_fir}")
            lines.append(f"{indent}when {txn.en.expr} :")
            lines.append(f"{indent}  connect {wmp}, {final_wdata}")
        return lines

    def _find_partial_or_loop_regs(self, stmts: list) -> set[str]:
        partial: set[str] = set()

        def scan(s_list: list, env: dict[object, int], locs: set[object], in_loop: bool) -> dict[object, int]:
            cur_env = dict(env)
            cur_locs = set(locs)
            for s in s_list:
                if s is None or s.kind == ast.StatementKind.Empty:
                    continue
                k = s.kind
                if k == ast.StatementKind.VariableDeclaration:
                    cur_locs.add(s.symbol)
                elif k == ast.StatementKind.Block:
                    scan(self.flatten_stmts(s.body), dict(cur_env), set(cur_locs), in_loop)
                elif k == ast.StatementKind.List:
                    cur_env = scan(self.flatten_stmts(s), cur_env, cur_locs, in_loop)
                elif k == ast.StatementKind.ForLoop:
                    iter_envs, cur_env, ind_syms = self.unroll_for_loop(s, cur_env)
                    for ie in iter_envs:
                        res = self._expand_split_reg_set(self.collect_assigned_vars(s.body, include_mem=False, loop_env=ie, local_syms=cur_locs))
                        partial.update(res)
                elif k == ast.StatementKind.ForeachLoop:
                    iter_envs, _ = self._unroll_foreach_loop(s, cur_env)
                    for ie in iter_envs:
                        res = self._expand_split_reg_set(self.collect_assigned_vars(s.body, include_mem=False, loop_env=ie, local_syms=cur_locs))
                        partial.update(res)
                elif k == ast.StatementKind.ExpressionStatement:
                    if s.expr.kind == ast.ExpressionKind.Assignment:
                        if self._parse_mem_lhs(s.expr.left, cur_env) is not None:
                            continue
                        lhs_sl = self._resolve_sarr_slice(s.expr.left, cur_env)
                        if lhs_sl is not None:
                            if in_loop:
                                partial.update(lhs_sl[1])
                            continue
                        for t in self._remap_seq_targets(self.parse_lhs_targets(s.expr.left, cur_env, cur_locs)):
                            if t.kind == "sarr_dyn":
                                partial.update(self.scalar_arrays[t.key].elem_keys)
                            elif t.kind == "sig_dyn":
                                partial.update(self._expand_split_reg_set({t.key}))
                            elif t.kind == "sig_slice":
                                si = self.sigs[t.key]
                                if in_loop or t.hi != si.width - 1 or t.lo != 0:
                                    partial.add(t.key)
                elif k == ast.StatementKind.Conditional:
                    cc = self.try_eval_const_int(s.conditions[0].expr, cur_env) if len(s.conditions) == 1 else None
                    if cc is not None:
                        br = s.ifTrue if cc != 0 else s.ifFalse
                        if br is not None:
                            scan(self.flatten_stmts(br), dict(cur_env), set(cur_locs), in_loop)
                    else:
                        scan(self.flatten_stmts(s.ifTrue), dict(cur_env), set(cur_locs), in_loop)
                        if s.ifFalse is not None:
                            scan(self.flatten_stmts(s.ifFalse), dict(cur_env), set(cur_locs), in_loop)
                elif k == ast.StatementKind.Case:
                    for it in s.items:
                        scan(self.flatten_stmts(it.stmt), dict(cur_env), set(cur_locs), in_loop)
                    if s.defaultCase is not None:
                        scan(self.flatten_stmts(s.defaultCase), dict(cur_env), set(cur_locs), in_loop)
            return cur_env

        scan(stmts, {}, set(), False)
        return partial

    def _lower_seq_reg_env(
        self,
        stmts: list,
        reg_env: dict[str, Val],
        partial_regs: set[str],
        read_fn,
        loop_env: dict[object, int],
        local_env: dict[object, Val],
        local_syms: set[object],
    ) -> tuple[dict[str, Val], dict[object, int], dict[object, Val]]:
        cur_reg = dict(reg_env)
        cur_loop = dict(loop_env)
        cur_loc = dict(local_env)
        cur_locs = set(local_syms)
        for s in stmts:
            k = s.kind
            if k == ast.StatementKind.Empty:
                continue
            if k == ast.StatementKind.VariableDeclaration:
                sym = s.symbol
                cur_locs.add(sym)
                if getattr(sym.type, "isIntegral", False):
                    w, sgn = int(sym.type.bitWidth), bool(sym.type.isSigned)
                    init = sym.initializer
                    if init is not None and init.kind != ast.ExpressionKind.Invalid:
                        d: set[tuple[str, int, int]] = set()
                        iv = self.resize(self.lower_expr(init, read_fn, d, True, cur_loop, cur_loc), w, sgn)
                        cur_loc[sym] = self.emit_node(self.fresh(f"_rl_{sanitize_ident(sym.name)}"), iv)
                        ic = self.try_eval_const_int(init, cur_loop)
                        if ic is not None:
                            cur_loop[sym] = ic
                        else:
                            cur_loop.pop(sym, None)
                    else:
                        lit = f"UInt<{w}>(0)"
                        cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                continue
            if k == ast.StatementKind.Block:
                cur_reg, _, _ = self._lower_seq_reg_env(self.flatten_stmts(s.body), cur_reg, partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
            elif k == ast.StatementKind.List:
                cur_reg, cur_loop, cur_loc = self._lower_seq_reg_env(self.flatten_stmts(s), cur_reg, partial_regs, read_fn, cur_loop, cur_loc, cur_locs)
            elif k == ast.StatementKind.ForLoop:
                iter_envs, final_env, ind_syms = self.unroll_for_loop(s, cur_loop)
                for ie in iter_envs:
                    cur_reg, _, cur_loc = self._lower_seq_reg_env(self.flatten_stmts(s.body), cur_reg, partial_regs, read_fn, ie, dict(cur_loc), cur_locs)
                for sym in ind_syms:
                    if sym in final_env and sym in cur_loc:
                        w, sgn = cur_loc[sym].width, cur_loc[sym].signed
                        lit = f"UInt<{w}>({final_env[sym] & ((1 << w) - 1)})"
                        cur_loc[sym] = Val(f"asSInt({lit})" if sgn else lit, w, sgn)
                cur_loop = final_env
            elif k == ast.StatementKind.ForeachLoop:
                iter_envs, _ = self._unroll_foreach_loop(s, cur_loop)
                for ie in iter_envs:
                    cur_reg, _, cur_loc = self._lower_seq_reg_env(self.flatten_stmts(s.body), cur_reg, partial_regs, read_fn, ie, dict(cur_loc), cur_locs)
            elif k == ast.StatementKind.ExpressionStatement:
                if s.expr.kind == ast.ExpressionKind.Assignment:
                    if self._parse_mem_lhs(s.expr.left, cur_loop) is not None:
                        continue
                    lhs_sl = self._resolve_sarr_slice(s.expr.left, cur_loop)
                    if lhs_sl is not None:
                        sa_l, tgt_keys, tgt_dims = lhs_sl
                        if any(ek in partial_regs for ek in tgt_keys):
                            d = set()
                            new_vals = {}
                            for i, ek in enumerate(tgt_keys):
                                if ek in partial_regs:
                                    ev = self._lower_sarr_elem_rhs(s.expr.right, tgt_dims, i, sa_l.elem_sv_type, read_fn, d, True, cur_loop, cur_loc)
                                    new_vals[ek] = self.emit_node(self.fresh(f"_{self.sigs[ek].fir_name}_pr"), ev)
                            cur_reg.update(new_vals)
                        continue
                    targets = self._remap_seq_targets(self.parse_lhs_targets(s.expr.left, cur_loop, cur_locs))
                    hit = [
                        t for t in targets
                        if (t.kind in ("sig_slice", "sig_dyn") and t.key in partial_regs)
                        or (t.kind == "sarr_dyn" and any(ek in partial_regs for ek in self.scalar_arrays[t.key].elem_keys))
                    ]
                    if not hit and all(t.kind in ("sig_slice", "sig_dyn", "sarr_dyn") for t in targets):
                        continue
                    total_w = sum(t.width for t in targets)
                    d = set()
                    lval_s = None
                    if len(targets) == 1:
                        t0 = targets[0]
                        if t0.kind == "sarr_dyn":
                            lval_s = self._extract_target_lval(t0, None, read_fn, d, True, cur_loop, cur_loc, cur_reg)
                        else:
                            base_v = cur_loc.get(t0.sym) if t0.kind.startswith("local_") else cur_reg.get(t0.key)
                            lval_s = self._extract_target_lval(t0, base_v, read_fn, d, True, cur_loop, cur_loc)
                    rval = self.lower_expr(s.expr.right, read_fn, d, True, cur_loop, cur_loc, lval_s)
                    rval_u = self.as_uint(self.resize(rval, total_w, False))
                    if len(targets) > 1:
                        rval_u = self.emit_node(self.fresh("_prhs"), rval_u)
                    pos = total_w
                    for t in targets:
                        pos -= t.width
                        pv = rval_u if len(targets) == 1 else Val(f"bits({rval_u.expr}, {pos + t.width - 1}, {pos})", t.width, False)
                        if t.kind == "local_slice":
                            cur_loc[t.sym] = self.emit_node(self.fresh(f"_rl_{sanitize_ident(t.sym.name)}"), self._splice_bits(cur_loc[t.sym], t.hi, t.lo, pv))
                            cur_loop.pop(t.sym, None)
                        elif t.kind == "local_dyn":
                            idx_v = self.lower_expr(t.idx_expr, read_fn, d, True, cur_loop, cur_loc)
                            sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
                            cur_loc[t.sym] = self.emit_node(
                                self.fresh(f"_rl_{sanitize_ident(t.sym.name)}"),
                                self._splice_dynamic(
                                    cur_loc[t.sym], t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, pv,
                                    elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
                                    base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
                                ),
                            )
                            cur_loop.pop(t.sym, None)
                        elif t.kind == "sarr_dyn":
                            cur_reg = self._apply_sarr_dyn_write(t, cur_reg, pv, read_fn, d, cur_loop, cur_loc, "pr", lambda ek: cur_reg[ek])
                        elif t.key in partial_regs:
                            si = self.sigs[t.key]
                            if t.kind == "sig_slice":
                                nv = self._splice_bits(cur_reg[t.key], t.hi, t.lo, pv)
                            else:
                                idx_v = self.lower_expr(t.idx_expr, read_fn, d, True, cur_loop, cur_loc)
                                sk = t.sel_kind if t.sel_kind is not None else ast.RangeSelectionKind.IndexedUp
                                nv = self._splice_dynamic(
                                    cur_reg[t.key], t.dyn_left, t.dyn_right, sk, t.slice_width, idx_v, pv,
                                    elem_stride=t.elem_stride, sub_lo=t.sub_lo, out_w=t.width,
                                    base_lo=t.dyn_base_lo, span_bits=t.dyn_span,
                                )
                            cur_reg[t.key] = self.emit_node(self.fresh(f"_{si.fir_name}_pr"), nv)
            elif k == ast.StatementKind.Conditional:
                cc = self.try_eval_const_int(s.conditions[0].expr, cur_loop) if len(s.conditions) == 1 else None
                if cc is not None:
                    br = s.ifTrue if cc != 0 else s.ifFalse
                    if br is not None:
                        cur_reg, _, _ = self._lower_seq_reg_env(self.flatten_stmts(br), cur_reg, partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    continue
                t_list = self.flatten_stmts(s.ifTrue)
                f_list = self.flatten_stmts(s.ifFalse) if s.ifFalse is not None else []
                t_hit = self._expand_split_reg_set(self.collect_assigned_vars(s.ifTrue, include_mem=False, loop_env=cur_loop, local_syms=cur_locs)) & partial_regs
                f_hit = (self._expand_split_reg_set(self.collect_assigned_vars(s.ifFalse, include_mem=False, loop_env=cur_loop, local_syms=cur_locs)) & partial_regs) if s.ifFalse is not None else set()
                if not t_hit and not f_hit:
                    continue
                d = set()
                cnode = self.emit_node(self.fresh("_pcond"), self.to_bool(self.lower_expr(s.conditions[0].expr, read_fn, d, True, cur_loop, cur_loc)))
                t_reg, _, _ = self._lower_seq_reg_env(t_list, dict(cur_reg), partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                f_reg, _, _ = self._lower_seq_reg_env(f_list, dict(cur_reg), partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                for r in sorted(partial_regs):
                    if t_reg[r].expr != f_reg[r].expr:
                        cur_reg[r] = self.emit_node(self.fresh(f"_{self.sigs[r].fir_name}_pm"), Val(f"mux({cnode.expr}, {t_reg[r].expr}, {f_reg[r].expr})", t_reg[r].width, t_reg[r].signed))
                    else:
                        cur_reg[r] = t_reg[r]
            elif k == ast.StatementKind.Case:
                if not (self._expand_split_reg_set(self.collect_assigned_vars(s, include_mem=False, loop_env=cur_loop, local_syms=cur_locs)) & partial_regs):
                    continue
                d = set()
                sel_v = self.emit_node(self.fresh("_pcsel"), self.lower_expr(s.expr, read_fn, d, True, cur_loop, cur_loc))
                acc_reg, _, _ = (
                    self._lower_seq_reg_env(self.flatten_stmts(s.defaultCase), dict(cur_reg), partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    if s.defaultCase is not None
                    else (dict(cur_reg), cur_loop, cur_loc)
                )
                for it in reversed(s.items):
                    cond_exprs = [
                        self._match_expr_cond(sel_v, ce, read_fn, d, True, cur_loop, cur_loc)
                        for ce in it.expressions
                    ]
                    cs = cond_exprs[0]
                    for x in cond_exprs[1:]:
                        cs = f"or({cs}, {x})"
                    cnode = self.emit_node(self.fresh("_pcm"), Val(cs, 1, False))
                    arm_reg, _, _ = self._lower_seq_reg_env(self.flatten_stmts(it.stmt), dict(cur_reg), partial_regs, read_fn, dict(cur_loop), dict(cur_loc), set(cur_locs))
                    for r in sorted(partial_regs):
                        if arm_reg[r].expr != acc_reg[r].expr:
                            acc_reg[r] = self.emit_node(self.fresh(f"_{self.sigs[r].fir_name}_pc"), Val(f"mux({cnode.expr}, {arm_reg[r].expr}, {acc_reg[r].expr})", arm_reg[r].width, arm_reg[r].signed))
                cur_reg = acc_reg
        return cur_reg, cur_loop, cur_loc

    def _lower_case_seq(
        self,
        sel_v: Val,
        s: ast.CaseStatement,
        indent: str,
        read_fn,
        skip_regs: set[str] | None = None,
        loop_env: dict[object, int] | None = None,
        local_env: dict[object, Val] | None = None,
        local_syms: set[object] | None = None,
    ) -> list[str]:
        lines: list[str] = []
        d: set[tuple[str, int, int]] = set()
        cur_ind = indent
        for it in s.items:
            cond_exprs = [
                self._match_expr_cond(sel_v, ce, read_fn, d, True, loop_env, local_env)
                for ce in it.expressions
            ]
            cond_str = cond_exprs[0]
            for ce_s in cond_exprs[1:]:
                cond_str = f"or({cond_str}, {ce_s})"
            lines.append(f"{cur_ind}when {cond_str} :")
            tb, _ = self.lower_seq_stmts(self.flatten_stmts(it.stmt), cur_ind + "  ", True, skip_regs, loop_env, local_env, local_syms)
            lines.extend(tb if tb else [f"{cur_ind}  skip"])
            lines.append(f"{cur_ind}else :")
            cur_ind += "  "
        if s.defaultCase is not None:
            db, _ = self.lower_seq_stmts(self.flatten_stmts(s.defaultCase), cur_ind, True, skip_regs, loop_env, local_env, local_syms)
            lines.extend(db if db else [f"{cur_ind}skip"])
        else:
            lines.append(f"{cur_ind}skip")
        return lines

    def emit_seq_updates(self) -> None:
        emitted_out_regs: set[str] = set()

        def read_fn(rsig: str, rhi: int, rlo: int, _d) -> Val:
            rsi = self.sigs[rsig]
            base = self.fir_ref(rsig)
            if rhi == rsi.width - 1 and rlo == 0:
                return Val(base, rsi.width, rsi.signed)
            return Val(f"bits({base}, {rhi}, {rlo})", rhi - rlo + 1, False)

        def emit_body_with_partial_and_mem(stmts: list, indent: str, in_when: bool) -> list[str]:
            pregs = self._find_partial_or_loop_regs(stmts)
            lines, _ = self.lower_seq_stmts(stmts, indent, in_when, partial_regs=pregs)
            if pregs:
                init_env = {
                    r: Val(self._reg_lhs_name(r), self.sigs[r].width, self.sigs[r].signed)
                    for r in sorted(pregs)
                }
                final_env, _, _ = self._lower_seq_reg_env(stmts, init_env, pregs, read_fn, {}, {}, set())
                for r in sorted(pregs):
                    lhs = self._reg_lhs_name(r)
                    if final_env[r].expr != lhs:
                        lines.append(f"{indent}connect {lhs}, {self.resize(final_env[r], self.sigs[r].width, self.sigs[r].signed).expr}")
            if self._has_mem_write(stmts):
                mtxns = self._lower_seq_mem_stmts(stmts, {}, read_fn)
                lines.extend(self._emit_mem_write_txns(mtxns, indent))
            return lines

        for blk, clk_sig, spec in self.seq_blocks:
            inner = blk.body.stmt
            assigned = sorted(self.collect_assigned_vars(inner, include_mem=False))
            if spec.kind in ("async", "sync_low"):
                assert spec.cond_val is not None
                if self._has_mem_write(spec.rst_stmts):
                    fail("UNSUPPORTED_ERROR", f"{self.fir_mod_name}: memory write inside reset branch is unsupported")
                self.stmts.append(f"    when {spec.cond_val.expr} :")
                rb, _ = self.lower_seq_stmts(spec.rst_stmts, "      ", in_when=True)
                self.stmts.extend(rb if rb else ["      skip"])
                self.stmts.append("    else :")
                nb = emit_body_with_partial_and_mem(spec.norm_stmts, "      ", in_when=True)
                self.stmts.extend(nb if nb else ["      skip"])
            else:
                flat = self.flatten_stmts(inner)
                self.stmts.extend(emit_body_with_partial_and_mem(flat, "    ", in_when=False))

            for r in assigned:
                si = self.sigs[r]
                if si.is_port and si.port_dir == "output" and r not in emitted_out_regs:
                    self.stmts.append(f"    connect {si.fir_name}, {self.reg_effective[r]}")
                    emitted_out_regs.add(r)

    def analyze_and_generate(self) -> None:
        self.collect_symbols()
        self.emit_mem_decls()
        self.emit_child_decls_and_outputs()
        self.emit_sequential_decls()
        for blk in self.comb_blocks:
            self.lower_comb_block(blk)
        self.emit_combinational_dag()
        self.emit_child_inputs()
        self.emit_seq_updates()

        lines = [f"  module {self.fir_mod_name} :"]
        for nm, si in self.sigs.items():
            if not si.is_port:
                continue
            ptype = "Clock" if (si.is_clock and si.port_dir == "input") else f"{'SInt' if si.signed else 'UInt'}<{si.width}>"
            lines.append(f"    {si.port_dir} {si.fir_name} : {ptype}")
        lines.append("")
        lines.extend(self.decls)
        if self.decls:
            lines.append("")
        lines.extend(self.nodes)
        if self.nodes:
            lines.append("")
        lines.extend(self.stmts)
        if not self.decls and not self.nodes and not self.stmts:
            lines.append("    skip")
        self.module_lines = lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", nargs="+", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("-I", "--include", action="append", default=[])
    ap.add_argument("-D", "--define", action="append", default=[])
    ap.add_argument("-P", "--param", action="append", default=[])
    ap.add_argument("--timing-json", default=None)
    ap.add_argument("--x-assign", choices=["error", "0"], default="error")
    args = ap.parse_args()

    in_paths = []
    for raw_in in args.input:
        p = Path(raw_in).resolve()
        if not p.is_file():
            fail("IO_ERROR", f"Input file not found: {p}")
        in_paths.append(p)
    out_path = Path(args.out).resolve()

    t_parse_start = time.perf_counter()
    sm = pyslang.SourceManager()
    for inc in args.include:
        sm.addUserDirectories(str(Path(inc).resolve()))
    co = ast.CompilationOptions()
    co.paramOverrides = list(args.param)
    co.topModules = [args.top]
    pp = parsing.PreprocessorOptions()
    pp.predefines = list(args.define)
    bag = pyslang.Bag([co, pp])

    comp = ast.Compilation(bag)
    for p in in_paths:
        st = syn.SyntaxTree.fromFile(str(p), sm, bag)
        comp.addSyntaxTree(st)

    diags = comp.getAllDiagnostics()
    for d in diags:
        if d.isError():
            msg = pyslang.DiagnosticEngine.reportAll(comp.sourceManager, [d]).strip()
            if "UnknownModule" in str(d.code) or "unknown module" in msg.lower():
                fail("BLACKBOX_ERROR", f"{args.top}: {msg}")
            fail("SLANG_ERROR", f"{args.top}: {msg}")

    root = comp.getRoot()
    top_inst = None
    for ti in root.topInstances:
        if ti.name == args.top:
            top_inst = ti
            break
    if top_inst is None:
        fail("SLANG_ERROR", f"Top module '{args.top}' not found (available: {[t.name for t in root.topInstances]})")
    t_parse_end = time.perf_counter()

    design = DesignEmitter(top_inst, x_assign=args.x_assign)
    fir = design.emit_circuit()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(fir, encoding="utf-8")
    t_lower_end = time.perf_counter()

    if args.timing_json:
        import_ms = round((T_AFTER_IMPORT - T_START) * 1000.0, 3)
        parse_ms = round((t_parse_end - t_parse_start) * 1000.0, 3)
        lower_ms = round((t_lower_end - t_parse_end) * 1000.0, 3)
        pure_ms = round(parse_ms + lower_ms, 3)
        total_ms = round((t_lower_end - T_START) * 1000.0, 3)
        tj = Path(args.timing_json).resolve()
        tj.parent.mkdir(parents=True, exist_ok=True)
        tj.write_text(json.dumps({
            "import_pyslang_ms": import_ms,
            "parse_ms": parse_ms,
            "lower_ms": lower_ms,
            "pure_ms": pure_ms,
            "total_ms": total_ms,
        }, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
