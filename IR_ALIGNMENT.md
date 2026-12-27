# 双边 IR 生成与消费对齐规范（路线二 `pyslang` ↔ GSIM）

本文档梳理路线二前端（[v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py)）生成的 FIRRTL 3.3.0 与上游 GSIM（`/home/antigravity/gsim`，`master-2026-12-23-721428c`）内部解析器、图构建与代码生成之间的契约与关键边界，作为 L3–L5 持续迭代的对齐手册。

> 原则：上游 `/home/antigravity/gsim` 保持**零修改**（`git status` 干净），所有语义差异与已知缺陷均在 FIRRTL 3.3.0 发射侧或 C++ 驱动侧显式规避并验证 0 误差。完整缺陷源码证据见 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)。

---

## 1. 词法与语法边界

对应 GSIM 源码：`parser/lexical.l`、`parser/syntax.y`、`src/AST2Graph.cpp`。

| 项目 | GSIM 实际接受/行为 | 路线二对齐规则 |
|---|---|---|
| 文件头 | `FIRRTL version X.Y.Z` + `circuit <Top> :` | 固定发射 `FIRRTL version 3.3.0`；`circuit` 名必须与顶层 `module` 名完全一致（`AST2Graph.cpp` 按 `root->name` 匹配顶层）。 |
| 连接语句 | 支持 `connect lhs, rhs` 与 `lhs <- rhs` | 统一发射 `connect lhs, rhs`（以及 `invalidate`、`skip`）。 |
| 寄存器 | `reg r : T, clk` / `regreset r : T, clk, rst, init` | 统一使用 FIRRTL 3.x `reg` / `regreset`，不使用旧版 `with : (reset => ...)`。 |
| 条件块 | `when cond :` / `else :`（缩进敏感，2 空格） | 固定 2 空格缩进；空分支补 `skip`。 |
| 存储器 | **仅支持 CHIRRTL**：`cmem`、`smem` + `read/write/infer/rdwr mport` | **禁止**发射旧版 `mem ... : data-type => ...`（`visitStmt` 未分发旧 `mem`）。 |
| 层次化 | `inst u of Mod` + `u.port` | 先声明 `inst`，再用 `connect` 访问 `u.port`。 |
| 字面量 | `UInt<W>(N)`、`SInt<W>(N)`、`UInt<W>(0h...)` | 统一发射无符号十进制 `UInt<W>(N)`，有符号包 `asSInt(...)`。 |
| 保留关键字 | `circuit`, `module`, `extmodule`, `intmodule`, `input`, `output`, `wire`, `reg`, `regreset`, `mem`, `smem`, `cmem`, `mport`, `node`, `inst`, `of`, `when`, `else`, `skip`, `stop`, `printf`, `assert`, `connect`, `invalidate`, `define`, `layer`, `layerblock`, `public`, `flip`, `Clock`, `Reset`, `AsyncReset`, `UInt`, `SInt`, `Analog`, `Fixed`, `Probe`, `probe`, `read`, `write`, `rdwr`, `infer`, `old`, `new`, `undefined`, `mux`, `validif`, `cat`, `add`, `sub`, `mul`, `div`, `rem`, `lt`, `leq`, `gt`, `geq`, `eq`, `neq`, `dshl`, `dshr`, `and`, `or`, `xor`, `not`, `neg`, `andr`, `orr`, `xorr`, `asUInt`, `asSInt`, `asClock`, `asAsyncReset`, `cvt`, `pad`, `shl`, `shr`, `head`, `tail`, `bits`, `const`, `attach`, `intrinsic`, `parameter`, `defname`, `version`, `FIRRTL` | **顶层端口名严格保留原名**（对齐 `S<Top>::set_*/get_*`）；所有**非顶层端口**标识符（模块名、实例名、子模块端口名、内部 wire/reg/cmem/mport/node 名）若命中保留字或含非法字符，统一加 `v_` 前缀并维护稳定映射 `orig_name -> fir_name`。 |

---

## 2. 字级算子、位宽与符号语义

对应 `pyslang` AST 与 FIRRTL/GSIM `src/inferWidth.cpp`、`src/instsGenerator.cpp`：

- **位宽与符号追踪**：路线二对每个已降级表达式维护 `Val(expr, width, signed)`，通过 `resize(v, target_w, target_signed)` 显式控制零/符号扩展（`pad`）与截断（`bits(e, w-1, 0)`，注意 `bits` 返回值恒为 `UInt`）。
- **`add` / `sub` / `mul`**：
  - `add(UInt<W>, UInt<W>)` 返回 `UInt<W+1>` → `tail(..., 1)` 回收到 `UInt<W>`。
  - `sub(UInt<W>, UInt<W>)` 返回 **`SInt<W+1>`** → 必须 `tail(..., 1)` 才能回收到无符号环绕的 `UInt<W>`。
  - `mul` 结果截断 `bits(mul(a, b), W-1, 0)`。
- **动态移位**：
  - `dshl(a, shamt)` 的结果位宽随 `shamt` 指数增长（`W + 2^sw - 1`）→ 必须先把 `shamt` 夹紧到 `sw = max(1, ceil(log2(max(2, W))))` 位，并在 `shamt >= W` 时 `mux` 到 `0`，防止位宽爆炸。
  - `dshr(a, shamt)` 支持无符号逻辑右移与 `asSInt(a)` 算术右移。
- **比较运算符**：两操作数均为有符号时使用 `asSInt` 比较，否则按 `UInt` 比较。
- **位操作与拼接**：`{a, b, c}` 折叠为嵌套二元 `cat`，`{N{a}}` 先发射一次单元 `node` 再重复 `cat`；`bits(x, hi, lo)` 严格按 0 基准闭区间发射（适配非零 LSB 声明）。

---

## 3. 控制流、SSA 顺序与伪组合环

对应 GSIM 源码：`src/AST2Graph.cpp:94`、`src/loopDetector.cpp`、`src/topoSort.cpp`。

- **组合 `always` / `always_comb`**：路线二在符号执行时把中间 SSA 节点捕获到 `SliceAssign.aux_nodes`，外部读取先写成占位符 `@@sig:hi:lo@@`，直到 Tarjan SCC 拓扑排序完成后才按依赖顺序统一发射并展开占位符，彻底避免前向引用触发 GSIM `src/AST2Graph.cpp:94: isAggr()` 断言崩溃。
- **位片级伪组合环拆解**：对于被多条部分位片赋值的组合信号（如 `bus[3:0]`、`bus[7:4]`、`bus[15:8]`），按所有写边界和读切片边界切分成互不重叠的原子区间，在原子区间粒度上运行 Tarjan SCC：
  - 若仍存在自环或大小 > 1 的 SCC → Fail-Fast 报 `COMB_LOOP_ERROR`；
  - 否则按拓扑顺序发射各原子区间 `node`，将 RHS 位片读取直接重定向到原子区间 `node`，最后用 `cat(...)` 重组整向量，确保 GSIM `detectLoop()` 两次均输出 `NO Loop!`。

---

## 4. 复位语义与 GSIM 上游缺陷边界

对应 GSIM 源码：`src/cppEmitter.cpp:856`、`src/mergeNodes.cpp:227`、`src/resetAnalysis.cpp`、`src/replication.cpp`。

| 场景 | 上游 GSIM（`master-2026-12-23-721428c`）行为 | 路线二当前对齐方式（零修改 GSIM） |
|---|---|---|
| 异步复位（非 `extmodule`） | **存在两处上游缺陷**：<br>1. `cppEmitter.cpp:856` 的 `resetAll()` 跳过 `SUPER_ASYNC_RESET`，且 `set_arst()` 不激活包含 `subReset0()` 的 supernode，初始化后永不再次触发；<br>2. 派生异步复位节点（如 `eq(arst_n, 0)`）会被 `replicationOpt` 复制为 `$DUP_1` 局部量，导致 `subReset0()` 读取的原节点恒为 `0`。 | 降级为 2 态周期精确模式：<br>`reg q_reg : UInt<W>, clk`<br>`node q_eff = mux(arst_active, init, q_reg)`<br>`when arst_active : connect q_reg, init else : ...`<br>所有读路径读 `q_eff`，在初始复位、正常拍、运行中异步拉低复位上均与 Verilator 0 误差。 |
| 同步高有效复位（顶层 `input rst`） | `step()` 在 `subStep0()` **之前**调用 `resetAll()`。直接把顶层 `input rst` 接 `regreset` 会使复位比普通数据输入快 1 拍生效，且若同拍 `en=1` 会覆盖 `q_reg$NEXT`。 | `reg q_reg : UInt<W>, clk` + `when rst : connect q_reg, init else : ...`，与 Verilator 采样约定（`clk=0; eval()`）逐拍 0 误差。 |
| 同步低有效复位（`!rst_n`） | `resetAnalysis.cpp` / `mergeNodes.cpp:227` 要求 `resetTree` 条件仅依赖**单个** `Node*`；派生 `wire __rst_hi` 在 `subStep0()` 更新并在下一拍 `resetAll()` 检查。 | `wire __rst_hi : UInt<1>` + `connect __rst_hi, eq(rst_n, UInt<1>(0))` + `regreset q_reg : UInt<W>, clk, __rst_hi, init` + `when __rst_hi` 保护，**既命中 `subReset0()` 统一复位优化，又与 Verilator 逐拍 0 误差对齐**。 |

> 后续何时需要修复 GSIM？仅当 L4/L5（如 Ibex）必须走原生 `AsyncReset` 硬件模型或 `extmodule` 外接异步复位且性能/语义无法通过 `mux` 规避时，再向 GSIM 提交针对 `set_arst` 激活与 `replicationOpt` 跳过复位源节点的最小补丁。

---

## 5. 层次化（`module` / `inst`）对齐

对应 GSIM 源码：`src/AST2Graph.cpp:495-525, 839-858, 920-945`、`src/clockOptimize.cpp`。

1. **模块发现与展开**：GSIM 先扫描所有 `module` 建立 `moduleMap`，再从顶层 `visitTopModule` 递归进入 `visitInst`，按 `SEP_MODULE`（默认 `$`）拼接层次前缀，并将子模块端口作为 `NODE_OTHERS` 加入 `allSignals`；`visitReference` 自动将 `u0.port` 映射为 `u0$port`。
2. **声明顺序**：`inst u of Mod` 必须先于任何引用 `u.<port>` 的 `node` / `connect` 出现。
3. **跨层次时钟传递**：`clockOptimize.cpp` 会沿 `u0$clk` 的 `connect` 链递归回溯到顶层 `NODE_INP` 时钟节点。路线二自底向上分析子模块 `clock_port`，在父模块中校验所有时序块与子模块时钟口均连到同一 `posedge` 时钟信号（否则报 `MULTI_CLK_ERROR`）。
4. **参数化特化**：`pyslang` 在编译期已完成参数求值与 `generate` 展开；路线二按 `(definition.name, params_signature)` 去重命名，为不同参数实例生成独立 FIRRTL `module`（如 `LeafAlu__W8`、`LeafAlu__W16`），同参数实例复用同一 `module`。
5. **黑盒门禁**：`UninstantiatedDefSymbol` 直接报 `BLACKBOX_ERROR`；若子模块存在输出端口却无任何驱动（连续赋值 / 过程块 / 子实例），同样报 `BLACKBOX_ERROR`。

---

## 6. 存储与数组（`cmem` / `smem` + `mport`）对齐

对应 GSIM 源码：`parser/syntax.y:170-185`、`src/AST2Graph.cpp:704-835, 985-1120, 1595-1675`、`src/Node.cpp:35-44, 225-240`、`src/instsGenerator.cpp:1355-1394`、`src/cppEmitter.cpp:207-212`。

1. **关键契约（先读后写）**：
   - `Node.cpp:35-44` 在图构建阶段强制添加 `NODE_READER -> NODE_WRITER` 依赖边，保证同一 `step()` 内**所有读端口先于所有写端口求值**。
   - `Node.cpp:225-230` 在写端口执行后将同内存的所有 `NODE_READER` 加入 `nextActiveId`，保证下一拍读出更新后的新值。
   - `cppEmitter.cpp:207-212` 将 `cmem` 声明为紧凑 C++ 数组 `uint<W>_t <name>[upperPower2(depth)]`，避免展开为巨型 mux 树。
2. **关键坑点 #1（`visitConnect` 不处理 `NODE_WRITER`）**：
   - `AST2Graph.cpp` 中，只有 `whenConnect`（在 `when` 分支内）会把 `NODE_WRITER` 的右值包装成 `OP_WRITE_MEM`；顶层 `visitConnect`（`AST2Graph.cpp:985` 附近）**不会**执行该转换！
   - **对齐规则**：路线二发射的所有 `write mport` 赋值**一律必须位于 `when` 内**；如果 Verilog 中是无条件 `mem[waddr] <= wdata`，则自动包一层 `when UInt<1>(1) :`。
3. **关键坑点 #2（`smem` 语义与 Verilog 寄存读不完全等价）**：
   - GSIM 中 `smem` 仅通过 `allocAddrNode` 给地址插 1 拍寄存器，缺乏显式读使能保持（`if (re) rdata <= mem[addr]`），且同拍同址读写行为与 Verilog `always @(posedge clk) if (we) mem[addr] <= wdata; if (re) rdata <= mem[addr];`（read-first）容易产生偏差。
   - **对齐规则**：L3 将 1D 非压缩存储数组（`reg [W-1:0] arr [0:D-1]`）统一映射为 **`cmem` + `read mport` + `write mport`**：
     - 组合读（RegFile）：直接使用 `read mport` 输出。
     - 寄存读（同步 RAM）：`read mport` 读出后接显式 `reg rdata_reg` + `when re : connect rdata_reg, __rmp`（复位仅清空 `rdata_reg` 而不清阵列），利用 GSIM 原生“先读后写”保证 read-first、读使能保持、以及复位行为与 Verilator 100% 逐拍一致。
4. **索引与声明顺序**：
   - 地址表达式先做 `lo_idx` 偏移修正（若数组下界非 0），再 `resize` 到 `addr_w = max(1, (depth - 1).bit_length())`。
   - `cmem` 声明放 `decls`；`node __raddr_K` / `read mport __rmp_K` / `node __waddr_K` / `write mport __wmp_K` 均需在对应引用之前按顺序发射。
   - `always_comb` 写 `cmem` 视为非法，Fail-Fast 报错。

---

## 7. P0 语法扩展、优化对齐与 L3b 存储封口规则

本节同步 [v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py) P0 补齐及 L3b 存储边界封口后的最新契约（上游缺陷对应关系见 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)）：

1. **P0-1 `generate` 递归收集与作用域消歧**：
   - `collect_symbols()` 递归进入 `GenerateBlock` / `GenerateBlockArray`（跳过 `isUninstantiated` 未选中分支），以 `sym_to_key` 按 `ast.Symbol` 对象身份映射到唯一层级键（子作用域带 `prefix.name`），同步登记 `subroutines` 与 `Port.internalSymbol`。
   - 支持模块内 `HierarchicalValue` 与 `StringLiteral`；跨模块层次引用一律报 `UNSUPPORTED_ERROR`。
   - 空/纯声明模块（P0-4）发射 `skip` 占位；若模块有输出端口却无任何驱动则继续由 `BLACKBOX_ERROR` 拦截。
2. **P0-2 `for` 静态展开与常量剪枝**：
   - `unroll_for_loop()` 设置上限 `MAX_FOR_UNROLL = 1024`，兼容 SV `loopVars` 与 Verilog `initializers`、常规/复合赋值及 `++/--` 步进，返回 `(iter_envs, final_env, ind_syms)`；循环诱导变量严格隔离，不落入 `reg_names`。
   - 常量条件剪枝接入 `collect_assigned_vars`、`check_comb_latches`、`lower_comb_block`、`lower_seq_stmts`、`_lower_seq_mem_stmts`、`_lower_seq_reg_env` 与 `_inline_function`，支持块内 `VariableDeclaration` 及 `Parameter`/`EnumValue` 上的常量 `ElementSelect`/`RangeSelect`（如 `DEPTH[AW:0]`）。
   - `lower_comb_block` 退出 `StatementKind.Block` 时仅丢弃内层新声明局部变量，**保留外层 `local_env` 已存在变量的最新 SSA 节点**（由 L3.5 `Crc32` 抓出并验证修复）。
3. **P0-3 可综合纯函数内联**：
   - `_check_subr_pure()` 拒绝 `task`、非 `In` 形参、4 态运算、写内存或非局部信号；`_inline_function()` 设置上限 `MAX_FUNC_DEPTH = 32`，支持局部 `Variable`、`ForLoop`、`Conditional`、`Case` 与早返回合并。
   - 依赖探测阶段（`emit_mports == False`）`maybe_node` 返回截断占位符 `Val("@@fn_probe@@", w, s)`，防止多分支函数在循环内引发指数级字符串膨胀。
   - 系统调用支持 `$signed`/`$unsigned` 以及编译期常量 `expr.constant`（如 `$clog2`/`$bits`）。
4. **P0-6 动态索引切片与统一位坐标**：
   - `_norm_bit` / `_norm_range` 统一升序（`[0:7]`）、降序（`[7:0]`）及负下界（`[31:-32]`）位坐标映射。
   - 动态读/写切片（`+:`/`-:` 与变址单比特）基于 `cat(bv, UInt<W-1>(0))` 统一坐标公式处理越界补 0。
5. **P0-7 时钟与 `Variable.initializer` 契约**：
   - `_register_clock()` 强制要求时钟源必须是本模块 `input` 端口，否则报 `MULTI_CLK_ERROR`。
   - `Variable.initializer` 延迟到 Pass 4 判定：无其他驱动者降级为常量 `comb_assigns`；被其他语句驱动者仅接受常量 `0`（其余报 `UNSUPPORTED_ERROR`）。
6. **P0-8 拼接左值、局部片选与 `pattern1` 对齐**：
   - `parse_lhs_targets()` 递归展开 `Concatenation` 左值；连续赋值、子模块输出、组合/时序块与函数内联全量接入 `LhsTarget`。
   - `check_comb_latches()` 改按位掩码粒度追踪 `must_bits`（动态 LHS 不计入静态覆盖掩码）；时序局部/动态/循环内寄存器经 `_lower_seq_reg_env()` 在符号域合并后单次 `connect`。
   - `1 << sel` 在 `base_const == 1`、`sh_u.width <= 12` 且 `(1 << sh_u.width) <= tw` 时发射纯 `dshl(UInt<1>(1), sh_node)`，直接命中 GSIM `patternDetect::checkPattern1`（`RrArbiter` 实测 `pattern1=1`）；拼接相等 `{a, b} == const` 命中 `checkPattern2`（`SyncFifo`/`RrArbiter` 均实测 `pattern2=1`）。
7. **P0-9 深层 AST 显式栈与结合律链切分**：
   - `check_expr_4state`、`check_stmt_4state`、`collect_assigned_vars` 全部改为显式迭代栈，彻底消除深层 AST 的 `RecursionError`。
   - 同构结合律长链（`LogicalOr`/`LogicalAnd`/`BinaryOr`/`BinaryAnd`/`BinaryXor`/`Add`）经 `_collect_assoc_chain()` / `_lower_assoc_chain()` 做平衡二叉树归约并切分 `_chain` `node`（通过 Verilator `t_opt_const_big_logor_tree.v`、`t_opt_const_big_or_tree.v`）。
8. **L3b 单写口 RMW 字节使能与未初始化约定**：
   - 同拍针对同一 `cmem` 的多条部分位片写（如 `mem[addr][hi:lo] <= data`、`if (we[b]) mem[addr][8*b +: 8] <= ...`），前端按 `addr_key` 校验地址唯一性并合并为单个 `MemWriteTxn`，经 `read mport __rmw_old` → `((old & ~mask) | (data & mask))` → 单个 `write mport`（外包 `when en :`，对齐 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md) 边界 #4）发射。
   - 若同拍出现多个不同写地址或跨多个过程块写入同一 `cmem`，一律 Fail-Fast 报 `MULTI_WRITE_MEM_ERROR`。
   - 因上游 `cppEmitter.cpp:1330,1333` `memset` 少乘 `sizeof(uint32_t)`（[GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md) Bug #1），所有 C++ 测试驱动统一使用 `static S<Top> dut;`（BSS 零初始化）并遵守内存激励先写后读约定。

---

## 8. 现代 SV 降级约定（M1–M4）

1. **非压缩数组端口扁平化（`__e<i>`）**：为规避跨语言聚合端口掩码与后端差异、并便于 C++ `slang` 迁移，非压缩数组端口统一展平为独立标量端口 `<name>__e0`, `<name>__e1`, ...，子模块连线按元素逐一绑定。
2. **`cmem` 与标量化（`ScalarArrayInfo`）分层判定**：
   - 仅当非压缩数组存在同步写且未命中禁用条件（如异步/复杂复位写、整体赋值/切片等）时保留为 CHIRRTL `cmem`（保证 `RegFile`/`SyncRam`/`ByteEnSram`/`SharedPortSram`/`RegFile3R1W`/`SameAddrRw`/`SyncFifo` 继续生成 `cmem`）。
   - 无同步写或元素总数 `<= MAX_SCALAR_ARRAY (256)` 且被判定不可做 `cmem` 的数组标量化为独立信号；`localparam` 常量数组降级为组合常量查表 mux 链。
3. **多 `always_ff` 不重叠位段寄存器拆分（`__bs<hi>_<lo>`）**：
   - 同一寄存器被 `>1` 个时序块驱动时，经 `_prepare_split_seq_regs()` 收集各块静态位掩码（动态 LHS 报 `UNSUPPORTED_ERROR`）；若不同块存在重叠位则 Fail-Fast 报 `MULTI_DRIVER_ERROR`。
   - 对不重叠位段拆分为独立子寄存器 `<r>__bs<hi>_<lo>`（`slice_inits` 同步按位段切分复位常量），声明完成后按 MSB→LSB 顺序用 `cat(...)`（间隙补 `UInt<gap>(0)`）重建 `node <r>_eff` 供全模块统一读取，消除 FIRRTL last-connect 覆盖丢失。
4. **`--x-assign={error,0}` 契约**：
   - 默认严格模式 `--x-assign=error`：所有 `x`/`z`/`?`、`casex`/`casez`、`===`/`!==` 与 `inside` 集合内 `x`/`z` 一律报 `FOUR_STATE_ERROR`。
   - 显式 `--x-assign=0`（对齐 Verilator 初值 0 语义的受控放宽）：仅将普通非 `inside` 场景中的 `x` 折叠为 `0`；`z`/`?`、`===`/`!==`、`casex`/`casez`（非静态死分支）及 `inside` 集合内 `x` 仍保持严格拦截。
5. **`UNDRIVEN_SIGNAL_ERROR` 显式门禁**：
   - 在 `fir_ref` 与 `make_read_expr` 阶段检测被读取但无任何驱动源的信号，显式报 `[UNDRIVEN_SIGNAL_ERROR]` 退出，防止无驱动节点流入 GSIM 触发 `AST2Graph.cpp:94 isAggr()` 断言崩溃。
6. **无宽度未定基数整数字面量（`'0`/`'1`/`'x`/`'z`）**：
   - 统一通过 `SVInt.hasUnknown` / `countZs()` / `countOnes()` 判断，禁止对 `str(svint)` 做子串匹配（防止 `1'b0` 含 `'1'` 误判或 `8'd255` 漏判）。
7. **子模块输入端口复用原子切片（防词级伪环）**：
   - `emit_combinational_dag()` 结束后持久化 `comb_slice_intervals` 与 `comb_emitted_slice`；`emit_child_inputs()` 对非整宽组合信号读直接绑定/拼接原子切片节点（而非拼回后的整信号），避免涟漪进位/分段总线（如 `multiplier.v`）构造出词级伪组合环触发 GSIM `splitArray.cpp:115` 断言。
