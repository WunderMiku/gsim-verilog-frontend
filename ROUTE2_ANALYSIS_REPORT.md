# GSIM SystemVerilog/Verilog 前端路线二深度分析报告

> **项目定位**：在不修改上游 `gsim`（`721428c`）与上游 RTL 源码的前提下，基于 `pyslang 12.3 → FIRRTL 3.3.0 → GSIM` 构建可综合 2 态单时钟 SystemVerilog/Verilog 前端，完成 L0–L4 全梯度（含真实 RISC-V 处理器 **SERV** 与 **lowRISC Ibex**）周期精确差分验证，并沉淀 1:1 可迁回原生 C++ `slang` 的工程蓝图。  
> **配套可视化看板**：[docs/route2_analysis_dashboard.html](docs/route2_analysis_dashboard.html)（支持亮/暗主题、交互式流水线、演进柱状图、吞吐对比与功能边界检索）

---

## 1. 执行摘要与核心指标

| 指标维度 | 实测结果 | 口径与证据 |
|---|---|---|
| **L0–L3SV 正向差分** | **21 / 21 PASS**（0 误差） | Verilator 5.020 逐周期比对（含 `SvTypesStructEnum` 2007 拍、`SvExprControl` 2010 拍、`SvUnpackedArrays` 2012 拍），7 项存储均保留 `cmem`（[results/route2_l0_l3sv_results.json](results/route2_l0_l3sv_results.json)） |
| **L-Neg 安全门禁** | **12 / 12 PASS** | 精准拦截锁存器、组合环、`inout`、4 态/`inside` `x/z`、黑盒、多时钟、`negedge`、多写口存储、无驱动信号 |
| **L4a `ServSoc` 实战** | **40 / 40 PASS**（3 SKIP） | 零修改 `olofk/serv@f200eb2`（`WITH_CSR=0`），`-O3` 达 **7.42–9.66 MHz**（**0.97×–1.04×** Verilator，[results/l4a_serv_riscv_results.json](results/l4a_serv_riscv_results.json)） |
| **L4b `IbexSoc` 实战** | **40 / 40 PASS**（3 SKIP） | 零修改 `lowRISC/ibex@35c95d7`（`RV32MSlow, RV32Zca`），严格 `--x-assign=error`，`-O3` 干净单跑 **0.66–1.01 MHz**（`add`/`sll`/`lw` 为 Verilator 的 **1.16×–1.87×**，[results/l4b_ibex_riscv_results.json](results/l4b_ibex_riscv_results.json)） |
| **外部 456 用例 SV 审计** | **311 / 372 = 83.6%** | 基线 104 → P0 279 → M1–M4 **311**（总通过率 68.2%，`lost_pass=0`），剔除 77 `REJECT` + 7 `NO_TOP`（[results/sv_audit_m1_m3_diff.json](results/sv_audit_m1_m3_diff.json)） |
| **上游 GSIM 后端断言** | **`TODO(GSIM_IR)` = 0** | 从 10 项清零（10 项 `isAggr` 转显式 `UNDRIVEN_SIGNAL_ERROR` 门禁，`multiplier.v` 通过原子切片读消除词级伪环） |
| **上游仓库修改数** | **0 行** | `gsim@721428c`、`serv@f200eb2`、`ibex@35c95d7` 均 `git status` 干净 |

---

## 2. 架构总览与双路线对比

### 2.1 路线二编译流水线（6-Pass Lowering）

```mermaid
flowchart LR
  A["SV / Verilog 源码"] --> B["pyslang 12.3<br/>预编译 + Elaboration"]
  B --> C["Pass 1: 门禁扫描<br/>4-state / inout / initial / blackbox"]
  C --> D["Pass 2: 符号与分层<br/>_canon_type / ScalarArray / cmem"]
  D --> E["Pass 3: 过程块分析<br/>单时钟 / 复位分类 / 锁存掩码"]
  E --> F["Pass 4: 组合 DAG<br/>原子区间切分 / Tarjan SCC / 常量折叠"]
  F --> G["Pass 5: 子模块与时序<br/>原子切片读 / 位段拆分 reg / RMW cmem"]
  G --> H["FIRRTL 3.3.0"]
  H --> I["GSIM 721428c<br/>双 NO Loop! 校验"]
  I --> J["C++20 仿真模型<br/>clang++-19 -O3"]
```

### 2.2 路线一（`sv2v + Yosys 0.33`）vs 路线二（`pyslang 12.3`）量化对比

| 维度 | 路线一：`sv2v + Yosys 0.33 + 清洗`（冻结基线） | 路线二：`pyslang 12.3 AST + 白名单`（主线） |
|---|---|---|
| `Alu` FIR 行数 / 初始→最终 IR | 255 L / 129 → 13（alias **-55**） | **81 L** / 68 → 13（alias **-5**） |
| `SyncFsm` FIR 行数 / 初始→最终 IR | 161 L / 82 → 11（alias **-36**） | **69 L** / 48 → 11（alias **-9**） |
| `BitOps` FIR 行数 / 初始→最终 IR | 45 L / 22 → 8（alias -5） | **23 L** / 14 → 8（alias -1） |
| `SyncRstLow` 命中 `subReset0()` | 0（未触发统一复位优化） | **1**（派生 `__rst_hi` 精确命中） |
| `RrArbiter` / `SyncFifo` GSIM 优化 | 未跑通 L3–L4 | `pattern1=1`, `pattern2=1`, `subRst=1` |
| GSIM 编译耗时（`Alu` / `SyncFsm`） | 25 ms / 37 ms | **4 ms / 3 ms**（快 **6×–12×**） |
| 报错与定位精度 | 依赖源码拼接 + `netnames` 反查 + `scc` 时序 | 直接基于 AST / 符号 / 精确诊断标签与行号 |
| 后端约束 | Yosys 0.33 缺失 `$adff`/`$sdff`/`$dffe`，`opt_expr` 会吞自环，存在 `full_case` 内部 `'x'` 噪声 | 自主掌控全部 FIRRTL 发射契约，无第三方出口历史包袱 |
| 未来大规模核（Rocket/BOOM）迁移 | 多进程 + 文本膨胀，上限低 | **1:1 映射原生 C++ `slang` 库直建 `gsim::Graph`** |

---

## 3. 路线二的核心优势

1. **工业级 SV 前端语义复用**：`slang` 提供标准 IEEE 1800-2017/2023 解析、宏预处理、参数化 Elaboration、`generate` 展开与完整类型推导，避免了自研 SV 解析器或经 `sv2v` 降维丢失结构化语义的代价。
2. **字级紧致 IR 直通 GSIM 优化**：生成的 FIRRTL 体积比路线一缩小 **2.3×–3.1×**，别名冗余降低 **4×–11×**；算子与 Chisel 高度同构，直接命中 GSIM 原生 `checkPattern1`（`dshl(1, sh)`）、`checkPattern2`（拼接等值）、`subReset0()` 与 `cmem` 优化路径。
3. **语义严格性与 Fail-Fast 诊断**：默认严格 2 态单时钟语义，所有不可综合/危险行为（锁存器、组合环、`inout`、4 态/`inside` `x/z`、多写口存储、无驱动信号）均在前端显式阻断，杜绝静默错算或后端莫名崩溃。
4. **上游零侵入兼容性**：面对 GSIM 现有兼容性边界与未覆盖路径，全部在前端 IR 契约层与外围驱动层以显式、可审计方式适配（详见 [GSIM_UPSTREAM_BUGS.md](GSIM_UPSTREAM_BUGS.md)），避免改动上游源码引入回归风险。
5. **平滑迁回原生 C++ `slang`**：Python 原型已完成数据结构、算法、门禁与不变量收敛（参见 [CPP_PORT_SPEC.md](CPP_PORT_SPEC.md)），迁入 C++ `slang` 后可直接构建 `gsim::Graph`，消除 Python import（~28 ms）与 FIRRTL 文本序列化/重解析开销。

---

## 4. 开发中遇到的关键问题与根因复盘

### 4.1 上游 GSIM（`master-2026-12-23-721428c`）兼容性与契约（5 项）

| 编号 | 位置与根因 | 现象 | 零修改规避方案 |
|---|---|---|---|
| **Bug #1** | `src/cppEmitter.cpp:1330,1333`：`memset(&_var_start, 0, &_var_end - &_var_start)`，`uint32_t*` 指针相减少乘 `sizeof(uint32_t)`，仅清零前 1/4 字节 | 栈上 DUT 靠后寄存器与 `memory[]` 含垃圾值（`SameAddrRw` 首拍误读） | 所有 C++ 驱动改用 `static S<Top> dut;`（BSS 零初始化）并严格先写后读 |
| **Bug #2** | `src/cppEmitter.cpp:359-371,854-859`：`resetAll()` 跳过 `SUPER_ASYNC_RESET`，且 `set_arst()` 不激活自身 supernode | 顶层异步复位仅首拍有效，运行中再次拉低完全失效 | 不发射 `AsyncReset`；降级为 2 态周期精确 `reg q_reg` + `q_eff = mux(arst_active, init, q_reg)` + `when arst_active` |
| **Bug #3** | `src/replication.cpp:28-30,63-119`：`replicationOpt` 在 `mergeResetAll` 之后执行，未将 `resetNode` 加入 `mustNodes` | 低有效异步复位反相节点被复制为 `$DUP_1` 并删除原节点，导致 `subReset0()` 读恒 0 | 同 Bug #2，彻底避开 `SUPER_ASYNC_RESET` |
| **边界 #4** | `src/AST2Graph.cpp:973-986` vs `1156-1162`：仅 `whenConnect` 将 `NODE_WRITER` 包装为 `OP_WRITE_MEM` | 顶层无条件 `connect wmp, data` 无法写入存储 | 前端所有 `write mport` 一律包在 `when en :` 内（无条件写包 `when UInt<1>(1) :`） |
| **语义 #5** | `src/cppEmitter.cpp:862-875`：`step()` 在 `subStep0()` **之前**调用 `resetAll()` | 顶层 `input rst` 直连 `regreset` 会提前 1 拍生效 | 高有效顶层 `rst` 用 `when rst`；低有效 `rst_n` 用派生 `wire __rst_hi` 接 `regreset`（同时命中 `subReset0()` 与 0 误差） |

### 4.2 前端实现中的典型问题与根治方案（4 项）

1. **`StatementKind.Block` 退出时误丢弃外层 `local_env`**（L3.5 `Crc32`）：内层 `begin...end` 修改了外层声明的局部变量，原逻辑直接恢复旧 `dict` 快照导致更新丢失。**根治**：仅剔除内层新声明变量，保留外层已有符号的最新 SSA 节点。
2. **`UnbasedUnsizedIntegerLiteral` `'0`/`'1` 字符串子串误判**（L4b `IbexSoc`）：原 4 处检查（`check_expr_4state`、`try_eval_const_int`、`_lower_sarr_elem_rhs`、`lower_expr`）用 `"1" in str(svint)` 判断全 1，导致 `1'b0`（含字符 `'1'`）被误判为全 1、`8'd255`/`32'd4294967295` 漏判为 `0`。**根治**：新增 `_unbased_lit_is_ones()` 统一改用 `SVInt.hasUnknown` / `countZs()` / `countOnes()`；修复后 `IbexSoc` 立即从 **0/40 → 30/40 PASS**。
3. **多 `always_ff` 块驱动同一 packed array 寄存器不重叠位段**（L4b `ibex_fetch_fifo`）：`generate for` 生成 3 个 `always_ff` 分别写 `rdata_q[0..2]`（96-bit）和 `err_q[0..2]`（3-bit），原实现重复声明 `reg` 并触发 FIRRTL last-connect 覆盖丢弃前两路写入，取指取出 `0x0` 触发 `illegal_insn`。**根治**：新增 `_prepare_split_seq_regs()` / `_remap_seq_targets()` / `_expand_split_reg_set()` / `_extract_const_assigns_ex()`，在不重叠前提下拆为 `<r>__bs<hi>_<lo>` 子寄存器并按 MSB→LSB 重建 `cat(...)`（重叠位段显式报 `MULTI_DRIVER_ERROR`）；修复后 `IbexSoc` 达到 **40/40 PASS**。
4. **`emit_child_inputs()` 读取整条拼接组合总线制造词级伪环**（`yosys/simple/multiplier.v`）：`emit_combinational_dag()` 已将 `CC`/`PP` 拆为原子切片 `CC__i_i`，但子模块输入连接仍读拼回后的整信号 `CC`，形成 `CC → bits(CC,0,0) → FullAdder → CC__1_1 → CC` 伪环，导致 GSIM `src/splitArray.cpp:115` 找不到 `isArray()` 节点而 `Panic()`。**根治**：持久化 `comb_slice_intervals` / `comb_emitted_slice`，子模块输入非整宽组合读直接复用原子切片节点；修复后 `Multiplier_flat` & `Multiplier_2D` 均报 **`NO Loop! × 2`**，全语料库 `TODO(GSIM_IR)` 正式归零。

---

## 5. 量化评测结果

### 5.1 外部 456 用例 SV 语料库三阶段演进

```mermaid
flowchart LR
  S0["基线 (L0–L3)<br/>PASS 104 (22.8%)<br/>TODO 255 | REJECT 90"] -->|"+P0 (1–9)<br/>generate/for/函数/动态片选/显式栈"| S1["P0 后<br/>PASS 279 (61.2%)<br/>TODO 83 | REJECT 87"]
  S1 -->|"+M1–M4<br/>enum/struct/数组分层/字面量/位段拆分/原子切片读"| S2["当前 (M1–M4)<br/>PASS 311 (68.2% / 可综合 83.6%)<br/>TODO 61 | REJECT 77 | GSIM_IR 0"]
```

| 语料库 | 总数 | 基线 PASS | P0 后 PASS | **M1–M4 后 PASS** | REJECT | TODO | NO_TOP |
|---|---:|---:|---:|---:|---:|---:|---:|
| `sv-tests` | 200 | 16 (8.0%) | 153 (76.5%) | **167 (83.5%)** | 18 | 9 | 6 |
| `yosys/simple` | 94 | 37 (39.4%) | 55 (58.5%) | **61 (64.9%)** | 25 | 8 | 0 |
| `yosys/memories` | 20 | 13 (65.0%) | 14 (70.0%) | **14 (70.0%)** | 4 | 2 | 0 |
| `verilator/t` | 142 | 38 (26.8%) | 57 (40.1%) | **69 (48.6%)** | 30 | 42 | 1 |
| **合计** | **456** | **104 (22.8%)** | **279 (61.2%)** | **311 (68.2%)** | **77** | **61** | **7** |

> P0 → M1–M4 状态迁移：`TODO → PASS` **24**、`REJECT → PASS` **8**、`REJECT → TODO` **5**、`TODO → REJECT` **3**，**`lost_pass = 0`（零回归）**。  
> `TODO` 细分变化：`UNSUPPORTED` 51→**42**、`SLANG_DIAG` 15→15、`GSIM_IR` 10→**0**、`CRASH` 6→**4**、`TIMEOUT` 1→**0**。

### 5.2 真实 RISC-V 处理器对比（L4a `ServSoc` vs L4b `IbexSoc`）

| 维度 | L4a `ServSoc`（`serv_synth_wrapper`, `WITH_CSR=0`） | L4b `IbexSoc`（`ibex_core`, `RV32MSlow, RV32Zca`） |
|---|---|---|
| 上游代码修改 | **0 行** | **0 行** |
| FIRRTL 行数 | 1,350 L | 9,086 L |
| 前端耗时（pure / wall） | 42.9 ms / 209.2 ms | 393.7 ms / 587.6 ms |
| GSIM 图压缩（初始 → 最终 / super） | 943 → 158 / 10 | 8,044 → 630 / 64 |
| GSIM 编译耗时 / `NO Loop!` | 26 ms / 2 次 | 728 ms / 2 次 |
| `rv32ui-p-*` 逐拍差分 | **40 PASS / 3 SKIP / 0 FAIL** | **40 PASS / 3 SKIP / 0 FAIL**（严格 `--x-assign=error`） |

**`-O3` 独立吞吐对比（GSIM vs Verilator 5.020，独占 CPU 串行实测，含每 rep 重载 4096 word）**：

| 处理器 | 用例 | reps | GSIM (KHz) | Verilator (KHz) | 比值 (GSIM / Verilator) |
|---|---|---:|---:|---:|---:|
| `ServSoc` | `rv32ui-p-add` | 85 | **9,132.08** | 8,740.15 | **1.04×** |
| `ServSoc` | `rv32ui-p-sll` | 73 | **9,060.42** | 8,882.06 | **1.02×** |
| `ServSoc` | `rv32ui-p-lw` | 100 | **7,417.96** | 7,132.43 | **1.04×** |
| `ServSoc` | `rv32ui-p-ld_st` | 29 | 9,663.25 | **9,936.55** | 0.97× |
| `IbexSoc` | `rv32ui-p-add` | 87 | **838.59** | 598.16 | **1.40×** |
| `IbexSoc` | `rv32ui-p-sll` | 87 | **803.31** | 691.16 | **1.16×** |
| `IbexSoc` | `rv32ui-p-lw` | 91 | **664.05** | 355.80 | **1.87×** |
| `IbexSoc` | `rv32ui-p-ld_st` | 73 | 1,005.12 | **1,381.62** | 0.73× |

### 5.3 双覆盖率基线（[results/coverage_summary.json](results/coverage_summary.json)）

- **Python 前端语句覆盖**（L0–L3.5 + L-Neg 18 模块阶段快照）：**2,111 / 3,111 = 67.9%**（未命中主要是尚未覆盖的防御性错误分支与长尾语法）。
- **Verilator RTL 覆盖率**（18 个正向模块）：**15 / 18** 模块行覆盖 **100%**（其余 `AesRound` 99.2%、`SyncFsm` 95.3%、`HierParam` 92.9%）；**17 / 18** 模块翻转覆盖 **100%**（`HierParam` 97.3%）；**18 / 18** 分支覆盖 **100%**。

---

## 6. 目前功能边界、门禁与局限性

### 6.1 支持矩阵与 11 项 Fail-Fast 门禁

- **已完整支持**：多模块层次与参数化、`generate for/if`、可综合纯 `function` 内联、`for`/`foreach` 静态展开、`typedef`/`enum`/`struct packed`（含嵌套字段读写）、非压缩小数组与数组端口标量扁平（`__e<i>`，`<=256`）、`localparam` 常量数组查表、单写口 `cmem`（含字节使能 RMW）、同步高/低有效与异步复位、多 `always_ff` 不重叠位段寄存器拆分、`inside`、`unique case ... inside`、复合赋值、`div`/`rem`/常量 `pow`、动态索引切片 `+/-:`、拼接左值、深层结合律平衡树归约。
- **11 项显式门禁**：`LATCH_ERROR`、`COMB_LOOP_ERROR`、`INOUT_ERROR`、`FOUR_STATE_ERROR`（`--x-assign=error` 默认严格；显式 `--x-assign=0` 仅折叠普通 `x`，不放宽 `z`/`?`/`===`/`casex`/`casez`/`inside` 集合）、`BLACKBOX_ERROR`、`MULTI_CLK_ERROR`、`MULTI_WRITE_MEM_ERROR`、`MULTI_DRIVER_ERROR`、`INITIAL_BLOCK`、`UNDRIVEN_SIGNAL_ERROR`、`UNSUPPORTED_ERROR`。

### 6.2 剩余 61 项 `TODO` 解剖（456 用例中）

| 类别 | 数量 | 占比 | 性质与代表项 |
|---|---:|---:|---|
| 严格驱动完整性门禁 | 18 | 29.5% | 用例本身含悬空信号（`UNDRIVEN_SIGNAL_ERROR` 13）、部分位段 0 驱动（4）、40000 路多驱动压测（1） |
| `slang` 解析/标准诊断 | 15 | 24.6% | `--std 1800-2023`（2）、`--allow-genblk-reference`（1）、旧式非标准写法/宏缺失/超大对象（12） |
| `interface`/`modport` & 跨模块层次引用 | 11 | 18.0% | `InterfacePortSymbol`（3 CRASH）、跨模块路径（7）、`modport` 结构数组连接（1） |
| SV 长尾 / 不可综合特性 | 11 | 18.0% | `UnpackedStructType`（2）、非常量 `for`（2）、函数 `while`（1）、`Streaming`/`RealLiteral`/`StringLiteral`/`interconnect`/非 0 初值/无敏感表（各 1） |
| 多写口 / 复杂存储写模式 | 5 | 8.2% | 同拍多写地址（3）、多过程块写同一 `cmem`（1）、动态位片写 `cmem`（1） |
| Python 递归栈深 | 1 | 1.6% | `t_dfg_hash_uniformity.v` Tarjan DFS 超 Python 递归限制 |

### 6.3 当前路线的客观局限性

1. **暂不支持 `interface` / `modport` 与跨模块层次引用**：现代大型验证平台或部分 IP（如复杂 SoC 互联总线）需补齐接口展平后才能直吃。
2. **仅限 2 态单时钟单写口 `cmem`**：无多时钟域/CDC、无 `inout` 三态、无 4 态 `x/z` 运行时传播；`serv_rf_top` 默认配置与 `picorv32` 源码含 `'x` 字面量（需 `--x-assign=0` 或源码无 `x` 配置）。
3. **Python 原型与中间文本开销**：当前每次调用需 ~28 ms `import pyslang`，且经过 FIRRTL 3.3.0 文本序列化 → GSIM 重新解析；在超大规模 SoC（如 Rocket/BOOM）下，内存与解析延迟仍受限于 Python 层。
4. **上游 GSIM 固有边界**：`cppEmitter` 的 `memset` 缺陷、异步复位 `SUPER_ASYNC_RESET`、以及缺乏原生的多写口 `cmem` 支持，短期需靠前端/驱动侧契约规避。

---

## 7. 后续演进路线图

1. **Phase A — C++ `slang` 原生迁移（最高优先级）**：依据 [CPP_PORT_SPEC.md](CPP_PORT_SPEC.md) 将 6-Pass Lowering 以 C++20 迁入 `slang` 库，直建 `gsim::Graph`（绕过 FIRRTL 文本），同时将组合 DAG 的 Tarjan DFS 改为显式栈以根治深层递归（消除剩余 1 项栈深 `CRASH`）。
2. **Phase B — 补齐现代 SV 关键缺口**：实现 `InterfacePortSymbol` / `modport` 展平与有限跨模块层次引用（覆盖剩余 11 项高价值用例）；评估为多写口存储增加显式多端口 `cmem` 或优先级展开策略。
3. **Phase C — L5 超大核实战与上游反哺**：接入 `stuCore` / Rocket / BOOM 等大规模设计验证端到端吞吐与编译速度；将 [GSIM_UPSTREAM_BUGS.md](GSIM_UPSTREAM_BUGS.md) 中记录的 #1/#2/#3 问题整理为最小复现 PR 反馈上游 GSIM。
