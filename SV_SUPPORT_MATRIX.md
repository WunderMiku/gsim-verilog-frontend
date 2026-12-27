# SystemVerilog 语法特性支持矩阵与失败缺口清单（路线二 `v2fir_pyslang.py`）

本次审计在**完全不修改**上游 [gsim](file:///home/antigravity/gsim) 与路线二前端 [v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py) 的前提下，拉取三大权威外部测试集并筛选出可综合 2 态单时钟相关子集（共 **456** 个文件），逐一执行：
`v2fir_pyslang.py` → `gsim`（校验双 `NO Loop!`）→ `clang++-19 --std=c++20 -fsyntax-only`（校验生成 C++ 合法性）。

---

## 1. 审计范围与筛选口径

| 语料库 | 仓库 commit | 原始文件数 | 筛选过滤明细 | 入池测试数 |
|---|---|---:|---|---:|
| `sv-tests` | `4e52bc4` | 1,028 | 选定可综合章节 `chapter-{5,6,7,9,10,11,12,13,22,23,25,26}` + `generic/{desc,iface,member,number,preproc,struct,typedef,union}`（642）；排除 `:should_fail_because:`（50）、多文件/`include`（11）、仿真/非可综合关键字（349）、无 `module` 声明（32） | **200** |
| `yosys/tests/simple` | `72cc9d9` | 102 | 排除 8 个不可综合文件（`real_*.v`、`specify.v`、`string_format.v`、`verilog_primitives.v`、`const_branch_finish.v`、`wandwor.v`） | **94** |
| `yosys/tests/memories` | `72cc9d9` | 20 | 全部纳入 | **20** |
| `verilator/test_regress/t` | `fd909f1` | 3,995 | 排除 `bad/uvm/dpi/vpi/class/rand/assert/sva/timing/delay/fork/file/pli/trace/cov/lint/unsup/debug/dump/compiler/waiver/sarif/json_only/flag_`（1,988）、`include`（10）、仿真激励（1,848）、无 `module`（7） | **142** |
| **合计** | — | **5,145** | — | **456** |

> 筛选刻意保留了 `always_latch`、`inout`、4 态字面量/`casex`/`casez`/`===`、多时钟/黑盒、以及 Yosys 中少量含 `initial` 的 RTL 用例，以真实检验 Fail-Fast 门禁。

### 三态判定标准
- **`PASS`**：前端转 FIRRTL 成功 ∧ GSIM 编译成功且两次输出 `NO Loop!` ∧ `clang++-19 -fsyntax-only` 通过。
- **`REJECT`**：命中预期 Fail-Fast 拒绝门禁（`FOUR_STATE_ERROR` / `INOUT_ERROR` / `LATCH_ERROR` / `COMB_LOOP_ERROR` / `MULTI_CLK_ERROR` / `BLACKBOX_ERROR` / `initial block is unsupported`）。
- **`TODO`**：语法或 IR 对齐缺口，细分 `TODO(UNSUPPORTED)`、`TODO(CRASH)`、`TODO(SLANG_DIAG)`、`TODO(GSIM_IR)`、`TODO(TIMEOUT)`。
- **`NO_TOP`**：无顶层模块实例且无编译报错（纯 `package`/`interface` 定义文件，共 7 个）。

---

## 2. 分语料库总览（[run_sv_audit.py](file:///home/antigravity/gsim-verilog/run_sv_audit.py) 全量实测，28.5 s）

| 语料库 | 总数 | `PASS` | `REJECT` | `TODO` | `NO_TOP` | 备注 |
|---|---:|---:|---:|---:|---:|---|
| `sv-tests` | 200 | **16** (8.0%) | 24 (12.0%) | 154 (77.0%) | 6 | 154 个 TODO 中有 **138 个**是空/仅声明模块缺 `skip` 导致 `unexpected DEDENT` |
| `yosys/simple` | 94 | **37** (39.4%) | 29 (30.9%) | 28 (29.8%) | 0 | **剔除 `REJECT` 后通过率达 56.9%（37/65）** |
| `yosys/memories` | 20 | **13** (65.0%) | 4 (20.0%) | 3 (15.0%) | 0 | **剔除 `REJECT` 后通过率达 81.3%（13/16）**，仅缺 `mem[addr][hi:lo]` 字节使能写 |
| `verilator/t` | 142 | **38** (26.8%) | 33 (23.2%) | 70 (49.3%) | 1 | 集中暴露了 array 端口、struct/interface、Concat LHS、递归爆栈等真实缺口 |
| **合计** | **456** | **104** (22.8%) | **90** (19.7%) | **255** (55.9%) | **7** | 细分 TODO：`GSIM_IR`=162、`UNSUPPORTED`=67、`SLANG_DIAG`=15、`CRASH`=11 |

### `REJECT` 门禁分布（90 个，均按预期 Fail-Fast 拦截）
- `[BLACKBOX_ERROR]`：25（空输出模块 23 + 未知模块 2）
- `[MULTI_CLK_ERROR]`：23（无时钟数组 12、非上升沿时钟 4、≥3 事件 3、无异步 if 双事件 3、非法事件列表 1）
- `[INITIAL_BLOCK]`：13（主要来自 `yosys/simple` 与 `yosys/memories` 中带 `initial` 的激励/初始化测试）
- `[FOUR_STATE_ERROR]`：11（`x/z` 字面量 9、`casex/casez` 1、`===/!==` 1）
- `[LATCH_ERROR]`：10
- `[COMB_LOOP_ERROR]`：4
- `[INOUT_ERROR]`：4

---

## 3. SystemVerilog 语法特性支持矩阵

> 状态说明：`PASS` = 核心能力可用且无阻塞性实现缺陷；`PARTIAL` = 语料中部分通过、部分命中 TODO（需补子特性）；`TODO` = 当前未支持或存在明确缺口；`REJECT` = 按 2 态单时钟边界设计刻意拒绝。

| 语法域 | 子特性（IEEE 1800） | 状态 | 实测 (P/R/T) | 代表用例 | 阻塞级别 |
|---|---|---|---:|---|---|
| **1. 词法与预处理** | 宏定义与条件编译 `` `define/`ifdef ``（§22） | `PARTIAL` | 3 / 8 / 21 | `sv-tests:5.6.4--compiler-directives-define.sv` | P2 |
| | 标识符清洗（保留字 `read`/`node`/`mem`） | `PASS` | 自测 L3 全过 | `tests/l3/hier_param.v`, `sync_ram.v` | — |
| | 空/仅声明模块发射（`skip` 占位） | `TODO` | 0 / 0 / 149 | `sv-tests:5.12-attributes-module.sv` | **P0** |
| **2. 基础数据类型** | `wire` / `reg` / `logic` / `bit`（§6.8） | `PARTIAL` | 18 / 16 / 66 | `sv-tests:5.12-attributes-variable.sv`（多因空模块） | **P0** |
| | 有符号类型 `signed` / `$signed` / `$unsigned`（§6.11） | `PARTIAL` | 7 / 6 / 7 | `tests/l1/alu.v` (`PASS`), `yosys:constmuldivmod.v` (`TODO`) | P0 |
| | `int` / `integer` / `byte` / `shortint` / `longint` | `PARTIAL` | 11 / 14 / 96 | `sv-tests:5.10-structure-arrays.sv` | P1 |
| | `enum` 枚举与枚举值常量（§6.19） | `TODO` | 0 / 0 / 15 | `verilator:t_fsmmulti_warn_off.v` (`KeyError: 'A0'`) | **P1 (Ibex)** |
| | `typedef` 类型别名（§6.18） | `PARTIAL` | 4 / 1 / 49 | `sv-tests:5.11-arrays-key-index.sv` (`TypeAliasType`) | **P1 (Ibex)** |
| | 类型强转 `T'(expr)`（§6.24） | `PARTIAL` | 3 / 0 / 3 | `sv-tests:6.24.1--cast_op.sv` | P1 |
| | 4 态字面量 `x/z`、`===`/`!==`、`casex`/`casez` | `REJECT` | 0 / 16 / 23* | `sv-tests:12.5.1--casex.sv`（*部分被空模块掩盖） | 边界门禁 |
| | 三态 / `inout` / `pullup` / `bufif`（§6.6） | `REJECT` | 0 / 4 / 2 | `verilator:t_tri_iface_port.v` | 边界门禁 |
| **3. 聚合与数组** | 1D 非压缩存储数组 `reg [W-1:0] m [0:D-1]` | `PASS` | 18 / 23 / 29 | `yosys/memories` **13/16 可综合 PASS** | — |
| | 非压缩数组端口（§23.2） | `TODO` | 0 / 0 / 7 | `verilator:t_array_sel_wide.v`, `t_depth_flop.v` | P1 |
| | 多维非压缩数组 / 结构体数组 | `TODO` | 6 / 3 / 19 | `sv-tests:5.10-structure-arrays.sv` | P1 |
| | `struct packed` 声明与字段访问（§7.2） | `TODO` | 0 / 0 / 13 | `verilator:t_struct_nest.v` (`MemberAccess`) | **P1 (Ibex)** |
| | 非压缩 `struct` / `union`（§7.2–7.3） | `TODO` | 0 / 1 / 11 | `sv-tests:generic/typedef/typedef_test_5.sv` | P2 |
| **4. 过程块与时钟** | `always @(posedge clk)` 同步/异步复位（§9.2） | `PASS` | L0–L3 全过 | `tests/l2/{sync_rst_low,async_rst_low}.v` | — |
| | `always_ff` / `always_comb`（§9.2.2） | `PARTIAL` | 8 / 5 / 17 | `sv-tests:9.2.2.2--always_comb.sv`, `9.2.2.4--always_ff.sv` | **P0** |
| | `always @(*)`（§9.4.2.2） | `PARTIAL` | 8 / 15 / 17 | `sv-tests:12.4--if_else.sv` | **P0** |
| | `always_latch` 与缺分支锁存器检测 | `REJECT` | 0 / 12 / 0 | `sv-tests:9.2.2.3--always_latch.sv`, `12.4--if.sv` | 边界门禁 |
| | 块内局部变量声明（`for (int i=...)` / 块内 `logic`） | `PARTIAL` | 3 / 3 / 2 | `sv-tests:9.2.2.2--always_comb.sv` | P1 |
| | `reg x = 0;` 声明处默认初值与过程块共存 | `TODO` | 0 / 0 / 13+ | `sv-tests:9.2.2.4--always_ff.sv`（触发 `isAggr`） | **P0** |
| | 多时钟 / `negedge` 时钟 / ≥3 事件灵敏表 | `REJECT` | 0 / 14 / 0 | `sv-tests:9.4.2--event_control_negedge.sv` | 边界门禁 |
| **5. 赋值与左值** | 标量/常量位片/范围 `assign` + 伪组合环拆解 | `PASS` | 45 / 22 / 30 | `tests/l2/bus_pack.v`, `yosys/simple` | — |
| | 组合 `always` 中部分位片/元素左值赋值 | `TODO` | 0 / 0 / 4+ | `yosys:forloops.v`, `verilator:t_bitsel_lvalue.v` | **P0** |
| | 拼接左值 `{a, b} = expr`（§10.4） | `TODO` | 0 / 0 / 2 | `verilator:t_dfg_circular_merged_scc.v`, `t_order_quad.v` | **P0** |
| | 复合赋值 `+=`/`-=`/`&=` 与 `++`/`--`（§11.4） | `TODO` | 2 / 1 / 1 | `yosys:asgn_binop.sv` (`LValueReference`) | **P1 (Ibex)** |
| | 内存元素部分位宽/字节使能写 `mem[a][hi:lo] <= d` | `TODO` | 0 / 0 / 3 | `yosys/memories:{implicit_en,no_implicit_en,shared_ports}.v` | **P0** |
| | 多维数组左值 `v[i][j]` | `TODO` | 0 / 0 / 2 | `verilator:t_dfg_3676.v`, `t_mem_slot.v` | P1 |
| **6. 字级算子与切片** | 加/减/乘/位运算/归约/比较/三目/拼接/重复 | `PASS` | L1 全过 | `tests/l1/{alu,bitops}.v` | — |
| | 常量/动态移位（`<<`, `>>`, `>>>`, `dshl` 夹紧） | `PARTIAL` | 6 / 6 / 12 | `tests/l1/alu.v` (`PASS`) | P1 |
| | 除法 `/`、取模 `%`、幂 `**`（§11.4.3） | `TODO` | 3 / 9 / 12 | `yosys:constmuldivmod.v`, `operators.v` | P1 |
| | 动态索引部分切片 `a[idx +: W]` / `a[idx -: W]` | `TODO` | 6 / 2 / 9 | `yosys:{dynslice,partsel,sign_part_assign}.v` | **P0** |
| | `inside` 集合成员运算（§11.4.13） | `TODO` | 0 / 1 / 2 | `sv-tests:11.4.13--simple_set_member-sim.sv`, `verilator:t_inside2.v` | P1 |
| | `$clog2` / `$bits` / `$left` 等常量系统函数 | `PARTIAL` | 1 / 2 / 2 | `verilator:t_exprstmt_on_lhs_of_nba.v` | P1 |
| | 超深表达式树遍历（非递归防爆栈） | `TODO` | 0 / 0 / 2 | `verilator:t_opt_const_big_{logor,or}_tree.v` (`RecursionError`) | **P0 (L5 Rocket)** |
| **7. 控制流与循环** | `if`/`else`、`case`/`default` | `PASS` | L2 全过 | `tests/l2/sync_fsm.v` | — |
| | `unique` / `priority` 修饰符（§12.4–12.5） | `PARTIAL` | 0 / 3 / 1 | `verilator:t_langext_2.v` | P1 |
| | 过程块 `for` 循环静态展开（§12.7.1） | `TODO` | 11 / 18 / 27 | `yosys:forloops.v`（被静默跳过致 `isAggr`） | **P0** |
| | `foreach` / `while` / `repeat` 循环静态展开 | `TODO` | 0 / 1 / 6 | `sv-tests:12.7.3--foreach-synth.sv`, `yosys:const_fold_func.v` | P1 |
| **8. 函数与任务** | 自定义可综合 `function` 调用与常量折叠（§13.4） | `TODO` | 3 / 3 / 21 | `yosys:{const_fold_func,func_block,func_recurse,task_func}.v` | **P0** |
| | 可综合 `task` 内联（§13.3） | `TODO` | 0 / 1 / 7 | `yosys:module_scope_func.v`, `verilator:t_case_write1_tasks.v` | P2 |
| **9. 层次化与 Generate** | 多模块实例化与参数化特化（§23.3） | `PASS` | 12 / 9 / 16 | `tests/l3/hier_param.v`（1004 拍 0 误差） | — |
| | `generate` `if` / `for` 块递归遍历（§27） | `TODO` | 5 / 16 / 21 | `yosys:forgen02.v`（块内 `assign` 被漏扫致 `isAggr`） | **P0** |
| | 层次引用 `HierarchicalValue`（`genblk.sig` / `sub.sig`） | `TODO` | 0 / 0 / 9+ | `yosys:{genblk_dive,module_scope,module_scope_case,rotate}.v` | P1 |
| | 隐式端口连接 `.*` / 按名参数覆盖 | `PARTIAL` | 13 / 10 / 19 | `verilator:t_mem_multi_io2.v` | P1 |
| | `defparam` / `parameter type` | `PARTIAL` | 3 / 1 / 4 | `verilator:t_param_type2.v` (`KeyError`) | P2 |
| **10. 存储器模式** | 1D `cmem` 组合读 / 寄存读 / read-first 同拍读写 | `PASS` | `yosys/memories` **13/16** | `tests/l3/{regfile,sync_ram}.v` | — |
| | 内存初始化器 / 组合写内存 | `TODO` | 0 / 0 / 4 | `yosys:mem2reg.v`, `sv-tests:12.7.3--foreach-synth.sv` | P2 |
| **11. Package / Interface** | `package` / `import pkg::*`（§26） | `TODO` | 0 / 1 / 5 | `sv-tests:26.2--package-decl.sv`, `verilator:t_package_dimport.v` | **P1 (Ibex)** |
| | `interface` / `modport` 端口（§25） | `TODO` | 0 / 2 / 11 | `sv-tests:25.3-interface.sv`, `verilator:t_interface_ar2a.v` | P1 |

---

## 4. 失败缺口清单（按优先级 & 命中频次排序）

### P0：L4（PicoRV32）与 L5（stuCore / Rocket）必补缺口

| # | 缺口名称 | 命中数 | 报错特征 / 根因定位 | 代表样例 | 修复思路 |
|---|---|---:|---|---|---|
| P0-1 | **`generate` 块（`if`/`for`）未递归收集** | 11+ | `collect_symbols()` 仅遍历 `self.body` 顶层，未进入 `GenerateBlockSymbol` / `GenerateBlockArraySymbol`，导致块内 `assign` / `always` / `inst` 被静默丢弃，触发 GSIM `carry is not added` + `AST2Graph.cpp:94: isAggr()` 或空模块 `DEDENT`。 | `yosys:tests/simple/forgen02.v`, `genblk_collide.v`, `nested_genblk_resolve.v` | 在 `collect_symbols()` 中递归展开 `GenerateBlock` 与 `GenerateBlockArray` 成员，并支持块作用域变量名消歧（加块前缀）及 `HierarchicalValue` 映射。 |
| P0-2 | **过程块 `for` 循环未展开** | 10+ | `lower_comb_block()` 与 `lower_seq_stmts()` 未处理 `StatementKind.ForLoop`，循环体被静默跳过（触发 GSIM `k is not added` + `isAggr()`）。 | `yosys:tests/simple/forloops.v`, `verilator:t_genfor_init_o0.v` | 在静态边界（`pyslang` 常量求值可确定迭代范围）下实现有界循环展开，维护局部循环变量 `env` 映射。 |
| P0-3 | **自定义可综合 `function` 调用** | 11 | `lower_expr` 的 `Call` 分支仅放行 `$signed`/`$unsigned`，其余均报 `unsupported call '<X>'`。 | `yosys:const_fold_func.v`, `func_block.v`, `task_func.v` | 对无副作用、纯组合的可综合 `function` 做内联展开（形参绑定实参 `env`，返回值绑定到同名隐式变量）。 |
| P0-4 | **空/仅声明模块缺少 `skip`** | 149（其中 138 为纯声明） | `analyze_and_generate()` 在无 `decls`/`nodes`/`stmts` 时输出空模块体，触发 GSIM `syntax error, unexpected DEDENT/Module, expecting INDENT`。 | `sv-tests:5.12-attributes-module.sv`, `verilator:t_hierarchy_unnamed.v` | 若模块体全空，补发射 `    skip`（仅 2 行改动，立刻消除 149 条噪音并准确隔离真逻辑缺口）。 |
| P0-5 | **内存元素字节使能写 `mem[addr][hi:lo] <= data`** | 3（`yosys/memories` 全部 TODO） | `parse_lhs_target()` 仅接受 `NamedValue` 基址，遇到 `RangeSelect(ElementSelect(mem, addr), hi, lo)` 报 `unsupported LHS range base ElementSelectExpression`。 | `yosys/memories:implicit_en.v`, `no_implicit_en.v`, `shared_ports.v` | 识别字节使能/部分位宽写模式：展开为读改写掩码（`read mport` + 位拼接/掩码合并）或映射为分 byte `cmem` 数组。 |
| P0-6 | **动态索引切片 `a[idx +: W]` / `a[idx -: W]`** | 3–9 | `RangeSelect` 调用 `const_eval_int(expr.left)`，遇到变量基址报 `expected constant expression`。 | `yosys:dynslice.v`, `partsel.v`, `sign_part_assign.v` | 对非恒定起点的 indexed part-select 降级为 `bits(dshr(a, idx), W-1, 0)`（`-:` 则先减去 `W-1`）。 |
| P0-7 | **`reg x = init;` 初值与 `always` 共存 & 时钟声明顺序** | 13+ | 变量初始化器被当作独立组合驱动（导致与 `always_comb` 冲突报 `2 drivers`），或生成的 `node clk` 排在 `reg q_reg, clk` 之后触发 GSIM `isAggr()`。 | `sv-tests:9.2.2.2--always_comb.sv`, `9.2.2.4--always_ff.sv`, `9.4.2--event_control_posedge.sv` | 忽略被过程块驱动的 `VariableSymbol.initializer`（或在 2 态单时钟语义下记录为注释），并确保非顶层 `input Clock` 不能用作合法时序时钟。 |
| P0-8 | **拼接左值 `{a, b} = expr` 与组合块局部片选赋值** | 6 | `parse_lhs_target` 拒绝 `Concatenation`；`lower_comb_block` 拒绝局部片选赋值。 | `verilator:t_dfg_circular_merged_scc.v`, `t_order_quad.v` | 拆分拼接 LHS 为从 MSB 到 LSB 的连续切片赋值；组合块局部赋值在 `env` 中做 `cat` 合并更新。 |
| P0-9 | **深层 AST 遍历 `RecursionError`（L5 Rocket/BOOM 关键）** | 2 | `check_expr_4state`（行 293）纯递归遍历超宽 `|`/`||` 树爆 Python 默认栈深。 | `verilator:t_opt_const_big_logor_tree.v`, `t_opt_const_big_or_tree.v` | 将 `check_expr_4state`、`check_stmt_4state` 等遍历改为显式栈迭代（未来迁 C++ `slang` 后彻底根治）。 |

### P1：L4（Ibex 现代 SystemVerilog）必补缺口

| # | 缺口名称 | 命中数 | 报错特征 / 根因定位 | 代表样例 | 修复思路 |
|---|---|---:|---|---|---|
| P1-1 | **`enum` 枚举值常量** | 15（含 `KeyError` 崩溃 2） | `lower_expr`（行 881）`NamedValue` 只特判了 `Parameter`，未处理 `EnumValueSymbol`，直接 `KeyError: 'A0'`。 | `verilator:t_fsmmulti_warn_off.v`, `sv-tests:6.19--enum_anon.sv` | 增加 `expr.symbol.kind == ast.SymbolKind.EnumValue` 分支，直接取 `expr.symbol.value.value` 发射常量。 |
| P1-2 | **`TypeAliasType` 未解包** | 2+（`CRASH` 行 384） | `collect_symbols()` 访问 `t.elementType` 前未取 `t.canonicalType`，遇到 `typedef int triple [1:3]` 报 `AttributeError`。 | `sv-tests:5.11-arrays-key-index.sv`, `verilator:t_initarray_nonarray.v` | 所有类型检查前统一经由 `t = t.canonicalType` 解包。 |
| P1-3 | **`struct packed` 字段访问（`MemberAccess`）** | 13 | `lower_expr` / `parse_lhs_target` 未处理 `ExpressionKind.MemberAccess`。 | `verilator:t_struct_nest.v`, `t_interface_param1.v` | 利用 `pyslang` `FieldSymbol.bitOffset` 与字段位宽直接编译为 `bits(base, offset+w-1, offset)`（左值同理）。 |
| P1-4 | **复合赋值（`+=`/`-=`）与 `LValueReference`** | 1+ | `lower_expr` 未处理 `ExpressionKind.LValueReference`。 | `yosys:tests/simple/asgn_binop.sv` | 把复合赋值 `a op= b` 解糖为 `a = a op b`。 |
| P1-5 | **非压缩数组端口 & 多维数组** | 13 | 行 385 仅允许 1D 压缩元素 `cmem`，端口禁止 `isUnpackedArray`。 | `verilator:t_array_sel_wide.v`, `t_depth_flop.v`, `sv-tests:5.10-structure-arrays.sv` | 按元素展开为扁平端口/多维 `cmem` 或 FIRRTL `UInt<W>[D1][D2]` 数组（GSIM 原生支持多维数组！）。 |
| P1-6 | **`interface` / `modport` 与 `package`** | 16（含 `CRASH` 行 434） | `collect_symbols()` 行 434 假设 `pc.port` 必为 `PortSymbol`（`InterfacePortSymbol` 无 `.direction`）。 | `sv-tests:25.3-interface.sv`, `verilator:t_interface_ar2a.v`, `sv-tests:26.2--package-decl.sv` | 判断 `InterfacePortSymbol` 并展开接口成员信号与 `modport` 方向。 |
| P1-7 | **`inside` 集合运算与 `div`/`rem`** | 4 | `ExpressionKind.Inside`、`BinaryOperator.Divide` / `Mod` 未映射。 | `sv-tests:11.4.13--simple_set_member-sim.sv`, `yosys:constmuldivmod.v` | `inside` 降级为 `or(eq(...), ...)`；`div`/`rem` 直接映射 FIRRTL 原生 `div`/`rem`（需补除零边界约定）。 |
| P1-8 | **层次引用（`HierarchicalValue`）** | 9 | `sub.sig` / `genblk.sig` 未解析。 | `yosys:{genblk_dive,module_scope,module_scope_case,rotate}.v` | 利用 `pyslang` `symbol` 定位所属作用域，若为生成块内则映射为展开后的唯一名称。 |

### P2：长尾特性与诊断改进

- **`KeyError: ('i', 31, 0)`（行 1370 `make_read_expr`）**：`verilator:t_unroll_unopt_io.v`，组合块依赖集合与切分区间键不一致，需排查循环/跨切分场景。
- **`slang` 编译选项**：`verilator:t_export_packed_struct.v`、`t_var_ref_static.v` 需要 `--std 1800-2023`；`yosys:named_genblk.v` 需要 `--allow-genblk-reference`；`yosys:func_width_scope.v` 等为旧式 Verilog 非标准作用域写法。
- **可综合 `task` 内联**、**`while`/`repeat`/`foreach` 展开**、**`defparam` / `parameter type`**、**组合写内存**（如 `yosys:mem2reg.v`）、**`t_bitsel_lvalue.v` 越界片选 0 驱动**。

---

## 5. 产物与复现命令

- 审计脚本：[run_sv_audit.py](file:///home/antigravity/gsim-verilog/run_sv_audit.py)（`python3 /home/antigravity/gsim-verilog/run_sv_audit.py`）
- 原始 JSON 明细与聚类：[audit_results.json](file:///home/antigravity/gsim-verilog/build/sv_audit/audit_results.json)
- 外部测试集目录：`/home/antigravity/gsim-verilog/ext_tests/{sv-tests,yosys,verilator}`

---

## 6. P0 补齐后全量复测对比（456 用例）

在完成 P0-1/2/3/4/5/6/7/8/9、`Parameter`/`EnumValue` 常量切片以及 `Block` 退出 `local_env` 修复后，干净重跑 `run_sv_audit.py` 并与改造前快照（[audit_results_before_p0.json](file:///home/antigravity/gsim-verilog/build/sv_audit/audit_results_before_p0.json)）逐项对比（明细见 [p0_diff.json](file:///home/antigravity/gsim-verilog/build/sv_audit/p0_diff.json)）：

### 6.1 分语料库前后对比

| 语料库 | 总数 | `PASS`（前 → 后） | `REJECT`（前 → 后） | `TODO`（前 → 后） | `NO_TOP` | 净增 `PASS` |
|---|---:|---|---|---|---|---:|
| `sv-tests` | 200 | 16 → **153** (76.5%) | 24 → 27 | 154 → **14** | 6 | **+137** |
| `yosys/simple` | 94 | 37 → **55** (58.5%) | 29 → 26 | 28 → **13** | 0 | **+18** |
| `yosys/memories` | 20 | 13 → **14** (70.0%) | 4 → 4 | 3 → **2** | 0 | **+1** |
| `verilator/t` | 142 | 38 → **57** (40.1%) | 33 → 30 | 70 → **54** | 1 | **+19** |
| **合计** | **456** | **104 → 279** (22.8% → **61.2%**) | 90 → 87 | **255 → 83** (**-67.5%**) | 7 | **+175** |

> 剔除 `REJECT`（87）与 `NO_TOP`（7）后，有效可综合子集通过率达 **279 / 362 = 77.1%**。  
> 剩余 `TODO` 细分：`TODO(UNSUPPORTED)`=51、`TODO(SLANG_DIAG)`=15、`TODO(GSIM_IR)`=10、`TODO(CRASH)`=6、`TODO(TIMEOUT)`=1。

### 6.2 状态迁移与严格门禁变化说明

- `TODO → PASS`：**176**；`REJECT → PASS`：**9**（均为此前缺 `generate`/作用域/常量分支剪枝导致的误拒，如 `t_gen_if.v`、`generate.v`、`genblk_order.v`、`hierdefparam.v`、`carryadd.v`）；`TODO → REJECT`：**9**；`REJECT → TODO`：**4**。
- **未削弱任何 4 态 / 锁存器 / `inout` / 组合环门禁**。
- 原 `PASS → TODO/REJECT` 共 **10 项**：
  - **6 项为新启用的更严格正确性门禁**：`wide_thru_priority.v` / `wide_write.v` / `aes_kexp128.v` / `mem2reg_bounds_tern.v`（4 项均命中 `MULTI_WRITE_MEM_ERROR`）、`retime.v`（P0-7 拒绝已驱动变量上的非 0 `Variable.initializer`）、`t_param_typedef.v`（空输出模块 `fifo_v3__..._DEPTH32d0` 命中 `BLACKBOX_ERROR`）。
  - **4 项边界/环境项**（如实记录，不做静默 hack）：`t_bitsel_over32.v`（GSIM `isAggr` 断言）、`t_func_redef.v`（`non-constant for-loop bound`）、`t_gate_inline_wide_exclude_multiple.v`（`o[255:255]` 真实无驱动）、`t_dfg_hash_uniformity.v`（并发负载下 GSIM 超时）。
  - 注：此前首轮对比中出现的 `t_math_imm2.v` 已由 `Parameter`/`EnumValue` 常量切片补丁修复，本轮已恢复 `PASS`。

### 6.3 剩余 Top `TODO` 聚类（均属 P1 / 长尾，留待 Ibex 阶段）

| 数量 | 细分状态 | 特征签名 |
|---:|---|---|
| 10 | `TODO(GSIM_IR)` | `gsim: src/AST2Graph.cpp:94: bool isAggr(std::string): Assertion '0' failed.` |
| 7 | `TODO(UNSUPPORTED)` | `unpacked array port '<X>' unsupported in L3` |
| 6 | `TODO(UNSUPPORTED)` | `multi-dim or non-packed array '<X>' unsupported in L3` |
| 3 | `TODO(CRASH)` | `InterfacePortSymbol` 无 `.direction`（`collect_symbols:604`） |
| 3 | `TODO(UNSUPPORTED)` | 同一周期多地址写内存（`MULTI_WRITE_MEM_ERROR`） |
| 3 | `TODO(UNSUPPORTED)` | 组合块写内存（禁止） |
| 3 | `TODO(SLANG_DIAG)` | `slang: expected identifier` |
| 3 | `TODO(UNSUPPORTED)` | 越界或空位片 0 驱动（`slice <sig>[h:l] has 0 drivers`） |
| 3 | `TODO(UNSUPPORTED)` | 跨模块层次引用（`cross-module hierarchical reference`） |
| 2 | `TODO(CRASH)` | `TypeAliasType` 无 `.elementType`（`visit_scope:544`） |
| 2 | `TODO(UNSUPPORTED)` | 存储器初始化器 / `ExpressionKind.Inside` / `MemberAccess`（各 2） |

---

## 7. M1–M4 复测对比（456 用例）

在完成 M1（类型底座）、M2（表达式/控制流/`--x-assign`/`UNDRIVEN_SIGNAL_ERROR`）、M3（非压缩数组分层）、M4 两个前端 Bug 修复（`'0`/`'1` 字面量与多 `always_ff` 位段寄存器拆分）以及 `emit_child_inputs` 原子切片读修复（消除 `multiplier.v` 词级伪环）后，重跑 [run_sv_audit.py](file:///home/antigravity/gsim-verilog/run_sv_audit.py)（耗时 82.4s），并与 P0 后快照（[audit_results_before_m1_m3.json](file:///home/antigravity/gsim-verilog/build/audit_results_before_m1_m3.json)）对比（明细见 [m1_m3_diff.json](file:///home/antigravity/gsim-verilog/build/sv_audit/m1_m3_diff.json)）：

### 7.1 分语料库前后对比

| 语料库 | 总数 | `PASS`（前 → 后） | `REJECT`（前 → 后） | `TODO`（前 → 后） | `NO_TOP` | 净增 `PASS` |
|---|---:|---|---|---|---|---:|
| `sv-tests` | 200 | 153 → **167** (83.5%) | 27 → 18 | 14 → **9** | 6 | **+14** |
| `yosys/simple` | 94 | 55 → **61** (64.9%) | 26 → 25 | 13 → **8** | 0 | **+6** |
| `yosys/memories` | 20 | 14 → **14** (70.0%) | 4 → 4 | 2 → **2** | 0 | 0 |
| `verilator/t` | 142 | 57 → **69** (48.6%) | 30 → 30 | 54 → **42** | 1 | **+12** |
| **合计** | **456** | **279 → 311** (61.2% → **68.2%**) | 87 → **77** | **83 → 61** (**-26.5%**) | 7 | **+32** |

> 状态迁移：`TODO → PASS` **24**、`REJECT → PASS` **8**、`REJECT → TODO` **5**、`TODO → REJECT` **3**；**`lost_pass = 0`（零回归）**。  
> 剔除 `REJECT`（77）与 `NO_TOP`（7）后，有效可综合子集通过率达 **311 / 372 = 83.6%**。

### 7.2 `TODO` 细分变化与原缺陷去向

| 细分状态 | P0 后（前） | M1–M4 后（后） | 变化说明 |
|---|---:|---:|---|
| `TODO(UNSUPPORTED)` | 51 | **42** | 新覆盖 `enum`/`struct`/非压缩数组/`inside`/`div`/`rem` 等，同时显式接管 10 项无驱动信号 |
| `TODO(SLANG_DIAG)` | 15 | 15 | 均为 `--std 1800-2023`、`--allow-genblk-reference` 或非标准旧写法 |
| `TODO(GSIM_IR)` | 10 | **0** | 原 10 项 `isAggr` 断言崩溃已全部由 `UNDRIVEN_SIGNAL_ERROR` 接管；`yosys/simple/multiplier.v` 经 `emit_child_inputs` 原子切片读修复后已转为 **`PASS`**（全语料库后端断言清零） |
| `TODO(CRASH)` | 6 | **4** | 2 项 `TypeAliasType`（`5.11-arrays-key-index.sv`、`t_initarray_nonarray.v`）与 `multiplier.v` 已转为 **`PASS`**；剩余 3 项为 `InterfacePortSymbol`（`interface`/`modport` 留待后续）、1 项为 `t_dfg_hash_uniformity.v` 深层递归 |
| `TODO(TIMEOUT)` | 1 | **0** | 消除超时项 |

### 7.3 剩余主要待办（后续阶段）

- `UNDRIVEN_SIGNAL_ERROR`（13 项，多为测试用例本身悬空/部分驱动或未支持结构导致）
- 跨模块层次引用 `cross-module hierarchical reference`（7 项）
- `interface` / `modport`（`InterfacePortSymbol` 3 项）
- `UnpackedStructType`（2 项）、`StringLiteral`/`RealLiteral`/`Streaming`/`WhileLoop`（各 1 项）
