# GSIM Verilog 接入可行性验证报告（L0–L4 & L-Neg）

## 1. 环境搭建与基线验证

- **上游仓库**：`/home/antigravity/gsim`（`master-2026-12-23-721428c`），**保持零改动（`git status` 干净）**；已确认的上游缺陷与前端/驱动显式规避策略见 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)。
- **工具链版本**：
  - `clang++-19`：`19.1.1`（GSIM `mk/toolchain.mk` 因 Clang 18 `_BitInt` 缺陷强制要求 Clang >= 19）
  - `verilator`：`5.020`
  - `yosys`：`0.33`
  - `sv2v`：`v0.0.13`（`/home/antigravity/gsim-verilog/tools/sv2v-Linux/sv2v`）
  - `pyslang`：`12.3.0`
- **GSIM 原生回归**：`make -C /home/antigravity/gsim CXX=clang++-19 TIME="" FIR_TEST_TIMEOUT=2m fir-tests` → **22/22 全部通过**。
  - 注：当前容器未预装 `/usr/bin/time`，因此使用 `TIME=""` 覆盖 Makefile 默认值。

---

## 2. 双路线实测对比矩阵（28/28 全绿）

所有正向用例均使用 `clang++-19 --std=c++20 -O1 -fsanitize=address,undefined -fno-sanitize-recover=all` 同时链接 GSIM 生成代码与 Verilator 5.020 参考模型逐周期比对（L0/L1/L2 共 14 项组合），所有负向用例均验证退出码非 0 且 stderr 包含精确错误标签（共 14 项组合）。

### 2.1 正向用例（L0–L2）

| Level | 模块 | 路线 | FIR 行数 | GSIM IR（初始 → 最终） | 优化统计（dead / alias / split） | `subReset` | 前端耗时 | GSIM 耗时 | Verilator 比对 |
|---|---|---|---:|---:|---|---:|---:|---:|---|
| L0 | `Counter` | 路线一 (sv2v+Yosys) | 19 | 9 → 5 | -0 / -2 / +0 | 0 | 85.9 ms | 12 ms | PASS（358 拍，0 误差） |
| L0 | `Counter` | 路线二 (pyslang) | 14 | 6 → 5 | -0 / -1 / +0 | 0 | 114.7 ms | 2 ms | PASS（358 拍，0 误差） |
| L1 | `Alu` | 路线一 (sv2v+Yosys) | 255 | 129 → 13 | -4 / -55 / +0 | 0 | 107.1 ms | 25 ms | PASS（1003 拍，0 误差） |
| L1 | `Alu` | 路线二 (pyslang) | 81 | 68 → 13 | -1 / -5 / +0 | 0 | 125.1 ms | 4 ms | PASS（1003 拍，0 误差） |
| L1 | `BitOps` | 路线一 (sv2v+Yosys) | 45 | 22 → 8 | -2 / -5 / +0 | 0 | 85.2 ms | 21 ms | PASS（1000 拍，0 误差） |
| L1 | `BitOps` | 路线二 (pyslang) | 23 | 14 → 8 | -0 / -1 / +0 | 0 | 133.6 ms | 2 ms | PASS（1000 拍，0 误差） |
| L2 | `SyncFsm` | 路线一 (sv2v+Yosys) | 161 | 82 → 11 | -6 / -36 / +0 | 0 | 103.2 ms | 37 ms | PASS（504 拍，0 误差） |
| L2 | `SyncFsm` | 路线二 (pyslang) | 69 | 48 → 11 | -3 / -9 / +0 | 0 | 119.8 ms | 3 ms | PASS（504 拍，0 误差） |
| L2 | `SyncRstLow` | 路线一 (sv2v+Yosys) | 25 | 13 → 7 | -0 / -3 / +0 | 0 | 93.2 ms | 23 ms | PASS（504 拍，0 误差） |
| L2 | `SyncRstLow` | 路线二 (pyslang) | 20 | 10 → 8 | -0 / -2 / +0 | **1** | 123.9 ms | 2 ms | PASS（504 拍，0 误差） |
| L2 | `AsyncRstLow` | 路线一 (sv2v+Yosys) | 29 | 15 → 7 | -0 / -4 / +0 | 0 | 83.8 ms | 23 ms | PASS（504 拍，0 误差） |
| L2 | `AsyncRstLow` | 路线二 (pyslang) | 20 | 11 → 7 | -0 / -2 / +0 | 0 | 134.4 ms | 22 ms | PASS（504 拍，0 误差） |
| L2 | `BusPack` | 路线一 (sv2v+Yosys) | 28 | 13 → 5 | -6 / -0 / +0 | 0 | 105.6 ms | 21 ms | PASS（500 拍，0 误差） |
| L2 | `BusPack` | 路线二 (pyslang) | 20 | 13 → 5 | -2 / -2 / +0 | 0 | 120.5 ms | 22 ms | PASS（500 拍，0 误差） |

说明：
- L1 字级 IR 审计均通过：`Alu` 包含 `add(` / `sub(` / `dshl(` / `dshr(` / `and(` / `or(` / `xor(` / `mux(`，`BitOps` 包含 `cat(` / `bits(` / `mux(` / `add(` / `sub(` / `xor(`，**未退化为门级网表**。
- 全部 14 组正向测试在 GSIM 中均两次输出 `NO Loop!`，`BusPack` 的整向量伪组合环被两条路线成功拆解。
- `Alu` 中的冗余连线 `unused_tmp`、`SyncFsm` 中的死寄存器 `dead_reg` 和别名 `alias_acc`、`BusPack` 中的 `unused_w` 和 `alias_w` 均被 GSIM 优化掉。

### 2.2 负向门禁（L-Neg）

| 用例 | 预期标签 | 路线一 (sv2v+Yosys) | 路线二 (pyslang) |
|---|---|---|---|
| `neg_latch.v` | `LATCH_ERROR`（含信号名 `q`） | PASS（检测 `$dlatch` 并反查 `netnames` 报 `'q'`） | PASS（路径敏感必须赋值分析报 `q`） |
| `neg_comb_loop.v` | `COMB_LOOP_ERROR` | PASS（在 `opt_expr` 前运行 `scc` 检出 1 个 SCC） | PASS（Tarjan SCC 检出自环 `a[0:0]`） |
| `neg_inout.v` | `INOUT_ERROR` | PASS（检查 JSON 端口 `direction == "inout"`） | PASS（检查 `ArgumentDirection.InOut`） |
| `neg_xz.v` | `FOUR_STATE_ERROR` | PASS（源码+JSON 检查拦截 `8'bx`） | PASS（`SVInt.hasUnknown` 拦截 `8'dx`） |
| `neg_blackbox.v` | `BLACKBOX_ERROR` | PASS（`hierarchy -check` 失败拦截） | PASS（`UnknownModule` + `UninstantiatedDefSymbol`） |
| `neg_multi_clk.v` | `MULTI_CLK_ERROR` | PASS（统计 FF `CLK` 集合：`clk_b, clk_a`） | PASS（统计时序块时钟集合：`clk_a, clk_b`） |
| `neg_negedge_clk.v` | `MULTI_CLK_ERROR` | PASS（检查 FF `CLK_POLARITY == 0`） | PASS（检查 `EdgeKind.NegEdge`） |

---

## 3. 核心技术发现（踩坑实录）

### 3.1 上游 GSIM（`master-2026-12-23-721428c`）内部复位语义与缺陷

1. **`SUPER_ASYNC_RESET` 对非 `extmodule` 异步复位存在两处上游缺陷**：
   - `src/cppEmitter.cpp:856` 的 `resetAll()` 显式跳过了 `SUPER_ASYNC_RESET`；对于顶层 `input arst : AsyncReset`，`set_arst()` 不会置位包含 `subReset0()` 的 supernode `activeFlags`，导致初始化后异步复位永不再次触发。
   - 对于派生异步复位节点（如 `node arst_hi_u = eq(arst_n, 0); node arst_hi = asAsyncReset(arst_hi_u)`），`replicationOpt` 会把 `arst_hi_u` 复制成另一 supernode 内的局部变量 `arst_hi_u$DUP_1`，导致 `subReset0()` 读取的原 `arst_hi_u` 恒为 `0`。
   - **当前规避方式（不修改上游 GSIM）**：两条路线均将异步复位降级为 2 态周期精确的 `reg q_reg` + `node q_eff = mux(arst_active, init, q_reg)`，并在 `when arst_active` 分支同步更新 `q_reg = init`，从而在不改动 GSIM C++ 的前提下与 Verilator 在初始复位、正常周期和运行中异步拉低复位上保持逐拍 0 误差。
2. **同步复位的 `resetAll()` 相位语义**：
   - `S<Top>::step()` 在 `subStep0()` **之前**调用 `resetAll()`。
   - 若将顶层 `input rst : UInt<1>` 直接喂给 `regreset`，`set_rst(1); step();` 会在**当拍**立刻将寄存器清零（比普通输入早 1 拍），若同拍有 `en=1` 还需额外 `when rst` 保护。
   - 若使用派生 `wire __rst_hi : UInt<1>; connect __rst_hi, eq(rst_n, UInt<1>(0))` 接 `regreset`（路线二 `SyncRstLow`），`__rst_hi` 在 `subStep0()` 更新并在下一拍 `resetAll()` 生效，**既真正触发 GSIM 的 `subReset0()` 统一复位优化，又与 Verilator 同步上升沿逐拍 0 误差对齐**。

### 3.2 Yosys 0.33 `write_firrtl` 实际限制（路线一）

1. **不支持 `$adff` / `$sdff` / `$dffe` 单元**：直接 `write_firrtl` 会报错 `Cell type not supported: $adff`。必须插入 `async2sync; dffunmap;` 才能保留字级结构导出（注：`async2sync` 恰好自动生成了 `mux(arst_n, q_reg, init)` 的周期精确异步复位结构）。
2. **空 RHS 语法缺陷**：若仅执行 `proc` 不执行 `opt_expr; opt_clean`，`Alu` 会生成非法行 `_14 <= `（`UInt<0>` 悬空线）。
3. **`opt_expr` 会折叠自环导致 `scc` 漏报**：`assign a = ~a` 经过 `opt_expr` 后会变为 `$not` 输出直接连回自身，`scc` 报告 `Found 0 SCCs`。因此**必须在 `opt_expr` 之前运行 `scc`**。
4. **隐藏 `full_case` `$mux`/`$pmux` 的内部 `'x'`**：`SyncFsm` 的完整 `case` 经 `proc_mux` 后会在端口 A 生成不可达的 `'x'`，需在门禁中区分“Yosys 内部 `full_case` 不可达分支”与“用户源码 4 态字面量 / `$tribuf` / 其他端口 `'x'/'z'`”。
5. **整向量 `cat` 伪组合环**：`BusPack` 在 Yosys 导出的 FIRRTL 中会生成 `bus <= cat(...)` 同时又在 RHS 读取 `bits(bus, 3, 0)`，清洗器需通过位片级 `cat` 展开替换打破伪环。
6. **IR 膨胀显著**：尽管 GSIM 最终压回了相同的 supernode 数量（如 `Alu` 13、`SyncFsm` 11），但路线一导出的 FIR 行数是路线二的 **2.3x–3.1x**（`Alu` 255L vs 81L、`SyncFsm` 161L vs 69L），初始 IR 节点数多 **1.7x–1.9x**，大量冗余节点需要 GSIM `aliasAnalysis` 消化（`Alu` 消除了 55 个 alias，而路线二仅 5 个）。

---

## 4. 两条路线的可行性评估与 L3–L5 建议

| 维度 | 路线一：`sv2v + Yosys 0.33 + 清洗` | 路线二：`pyslang 12.3 AST + 白名单` |
|---|---|---|
| L0–L2 最小可行性 | **高**（现成工具链即可快速跑通） | **高**（约数百行 Python 即可构建干净前端） |
| 中间 IR 紧致度 | 较臃肿（255L / 129 节点 @ `Alu`，依赖重度别名消除） | **极佳**（81L / 68 节点 @ `Alu`，语义贴近 Chisel FIRRTL） |
| 报错精准度 | 中等（需拼接源码检查、`netnames` 反查与 `scc` 时序控制） | **高**（直接基于 AST / 诊断码 / Tarjan SCC 定位信号与行号） |
| GSIM 特性贴合度 | 受限于 Yosys `write_firrtl` 后端版本（0.33 缺失 `$adff`/`$sdff`） | **高**（可精确控制 `regreset` 触发 `subReset0()`、字级算子与位片拆分） |
| 大规模性能/扩展性 | 前端经 `sv2v` + 多轮 Yosys 进程，大核（Rocket/BOOM）下易膨胀与受后端限制 | **最佳**（未来可直接迁至 C++ `slang` 库直建 GSIM Graph，零中间文本解析开销） |
| L3–L5 前期工作量 | 较低（层次/数组/SV 语法依赖 `sv2v`+Yosys） | 中等（需逐步补齐子模块展开、参数化、`mem`/数组、`generate`/`enum`/`struct`） |

### 推荐演进路线
- **主线选择路线二（`pyslang` → 稳定后迁回 C++ `slang`）**：L0–L2 已验证其 IR 干净度（体积减少 2x–3x）、诊断质量以及对 GSIM 复位/优化语义的掌控力均显著优于 Yosys 0.33 出口路线；后续推进 **L3（层次化+存储）→ L4（PicoRV32/Ibex）→ L5（stuCore/Rocket）** 时不会受限于 Yosys `write_firrtl` 的历史包袱。
- **保留路线一（`sv2v + Yosys`）作为交叉验证基线**：在新增 L3/L4 复杂语法（如 `generate`、多维数组、内存推断）时，可先用路线一对照生成参考结果，加速排错。
- **异步复位跟进**：若 L4（如 Ibex）重度依赖真实异步复位行为且需要触发 GSIM `subReset` 优化，可后续向 GSIM 提交针对 `SUPER_ASYNC_RESET`（`set_arst` 激活与 `replicationOpt` 跳过复位源）的最小修复补丁。

---

## 5. 路线二 L3 攻关实测（18/18 全绿）

聚焦路线二（[v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py)），在保持上游 `/home/antigravity/gsim` **零修改**的前提下完成了双边 IR 对齐规范（[IR_ALIGNMENT.md](file:///home/antigravity/gsim-verilog/IR_ALIGNMENT.md)）与 L3（层次化参数化特化 + 关键字清洗 + 跨层次单时钟门禁 + CHIRRTL `cmem`/`mport` 存储映射）。

`python3 /home/antigravity/gsim-verilog/run_route2.py` 实测结果：**Positive 10/10 PASS | Negative 8/8 PASS**（ASan + UBSan + Verilator 5.020 逐拍 0 误差）：

| Level | 模块 | FIR 行数 | GSIM IR（初始 → 最终） | 优化统计（dead / alias / split） | `subReset` / C++ 数组 | 前端耗时 | GSIM 耗时 | Verilator 比对 |
|---|---|---:|---:|---|---|---:|---:|---|
| L0 | `Counter` | 16 | 7 → 5 | -0 / -2 / +0 | 0 | 134.7 ms | 25 ms | PASS（358 拍，0 误差） |
| L1 | `Alu` | 82 | 69 → 13 | -1 / -6 / +0 | 0 | 137.4 ms | 24 ms | PASS（1003 拍，0 误差） |
| L1 | `BitOps` | 23 | 14 → 8 | -0 / -1 / +0 | 0 | 142.0 ms | 23 ms | PASS（1000 拍，0 误差） |
| L2 | `SyncFsm` | 70 | 49 → 11 | -3 / -10 / +0 | 0 | 131.0 ms | 23 ms | PASS（504 拍，0 误差） |
| L2 | `SyncRstLow` | 21 | 11 → 8 | -0 / -3 / +0 | **1** | 146.8 ms | 24 ms | PASS（504 拍，0 误差） |
| L2 | `AsyncRstLow` | 21 | 12 → 7 | -0 / -3 / +0 | 0 | 128.5 ms | 21 ms | PASS（504 拍，0 误差） |
| L2 | `BusPack` | 20 | 13 → 5 | -2 / -2 / +0 | 0 | 135.6 ms | 12 ms | PASS（500 拍，0 误差） |
| L3 | `HierParam` | 127 | 81 → 16 | -6 / -39 / +0 | 0 | 153.2 ms | 23 ms | PASS（1004 拍，0 误差） |
| L3 | `RegFile` | 30 | 20 → 13 | -0 / -4 / +0 | `uint32_t rf[16];` | 127.8 ms | 22 ms | PASS（1046 拍，0 误差） |
| L3 | `SyncRam` | 30 | 19 → 11 | -0 / -8 / +0 | `uint32_t v_mem[64];` | 125.1 ms | 22 ms | PASS（1261 拍，0 误差） |

新增负向门禁 `neg_sub_multi_clk.v`（顶层将 `clk_a`/`clk_b` 分别连入两个子模块）→ PASS（`[MULTI_CLK_ERROR] NegSubMultiClk: multiple clock domains detected: clk_a, clk_b`）。

L3 实测验证要点：
- **层次化与参数特化**：`HierParam` 按 `(definition, params)` 生成独立子模块（`LeafAlu__W8`/`LeafAlu__W16`、`MidStage__W8`/`MidStage__W16`），内部 FIRRTL 保留字线名（`read`/`node`）自动清洗，跨模块时钟传递与级联连线通过 `clockOptimize` 与 `NO Loop!`。
- **紧凑存储数组与 read-first 时序**：`RegFile`（组合读）与 `SyncRam`（寄存读，数组名 `mem` 自动清洗为 `v_mem`）均映射到 CHIRRTL `cmem` + `read mport` + `write mport`（`when` 内包裹以触发 `OP_WRITE_MEM`），生成紧凑 C++ 数组而非 mux 树；同拍同址读写、写 0 号寄存器无效、读使能保持、`rst` 仅清输出寄存器不清阵列全部与 Verilator 0 误差。

---

## 6. 产物索引

- 双边 IR 对齐规范：`/home/antigravity/gsim-verilog/IR_ALIGNMENT.md`
- 路线一前端：`/home/antigravity/gsim-verilog/route1_yosys/v2fir_yosys.py`
- 路线二前端（L0–L3）：`/home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py`
- 测试用例：`/home/antigravity/gsim-verilog/tests/{l0,l1,l2,l3,l_neg}/`
- Verilator 差分驱动：`/home/antigravity/gsim-verilog/harness/test_*.cpp`
- 矩阵运行脚本：`/home/antigravity/gsim-verilog/run_all.py`（L0–L2 双路线基线）、`/home/antigravity/gsim-verilog/run_route2.py`（L0–L3 路线二全量）
- 原始 JSON 结果：`/home/antigravity/gsim-verilog/build/matrix/results.json`、`/home/antigravity/gsim-verilog/build/route2_l3/results.json`

---

## 7. 上游 GSIM 缺陷档案与显式规避策略

为坚持“上游 `/home/antigravity/gsim` 零修改”原则，所有实锤缺陷与边界契约已独立归档至 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)（附源码行号与未来 PR 最小修复建议）：

| 编号 | 类别 | 上游位置 | 处理方式（零修改上游） | 状态 |
|---|---|---|---|---|
| **Bug #1** | 实锤 Bug | `src/cppEmitter.cpp:1307-1334` | `init()` 中 `memset` 指针相减少乘 `sizeof(uint32_t)`（仅清零前 1/4 字节）；全部 C++ 驱动改为 `static S<Top> dut;` 并严格先写后读 | PASS（18/18 + `ServSoc` 40 项 0 误差） |
| **Bug #2** | 实锤 Bug | `src/mergeNodes.cpp:261-269`、`src/cppEmitter.cpp:359-371,730-742,854-859` | 顶层 `AsyncReset` 仅首拍生效；前端统一降级为 `reg` + `mux(__arst_active, init, q_reg)` | PASS |
| **Bug #3** | 实锤 Bug | `src/main.cpp:436-438`、`src/replication.cpp:28-30,63-119` | 派生异步复位节点被 `replicationOpt` 误删；同 Bug #2 避开 `SUPER_ASYNC_RESET` | PASS |
| **边界 #4** | 输入契约 | `src/AST2Graph.cpp:973-986` vs `1156-1162` | 所有 `write mport` 赋值一律包在 `when en :` 分支内（无条件写包 `when UInt<1>(1) :`） | PASS |
| **语义 #5** | 设计语义 | `src/cppEmitter.cpp:862-875` | 高有效顶层 `rst` 用 `when rst`；低有效 `rst_n` 用派生 `wire __rst_hi` 接 `regreset`（同时命中 `subReset0()`） | PASS |

---

## 8. L3b 存储封口、L3.5 优化压测、耗时拆分与双覆盖率（28/28 全绿）

在完成 P0-1..9、`Parameter`/`EnumValue` 常量切片及 `lower_comb_block` `Block` 退出保留外层 `local_env` 修复后，执行 `python3 /home/antigravity/gsim-verilog/run_route2.py`：**Positive 18/18 PASS | Negative 10/10 PASS**（ASan + UBSan + Verilator 5.020 逐拍 0 误差，全部正向用例均两次输出 `NO Loop!`）。

### 8.1 正向用例矩阵与前端耗时拆分（冷启动 vs 纯解析转换）

| Level | 模块 | FIR 行数 | IR（初始 → 最终） | `dead` / `alias` / `split` / `p1` / `p2` | `subRst` / C++ 数组 | GSIM 耗时 | 总 `fe` ms | `import_pyslang` ms | `parse` ms | `lower` ms | `pure` ms | Verilator 差分 |
|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| L0 | `Counter` | 16 | 7 → 5 | -0 / -2 / +0 / 0 / 0 | 0 | 10 ms | 169.1 | 30.5 | 0.74 | 1.11 | 1.85 | PASS（358 拍） |
| L1 | `Alu` | 82 | 69 → 13 | -1 / -6 / +0 / 0 / 0 | 0 | 10 ms | 350.6 | 63.3 | 0.75 | 7.25 | 8.00 | PASS（1003 拍） |
| L1 | `BitOps` | 23 | 14 → 8 | -0 / -1 / +0 / 0 / 0 | 0 | 5 ms | 205.1 | 30.0 | 0.67 | 1.49 | 2.16 | PASS（1000 拍） |
| L2 | `SyncFsm` | 70 | 49 → 11 | -3 / -10 / +0 / 0 / 0 | 0 | 2 ms | 154.4 | 28.1 | 0.61 | 2.58 | 3.19 | PASS（504 拍） |
| L2 | `SyncRstLow` | 21 | 11 → 8 | -0 / -3 / +0 / 0 / 0 | **1** | 2 ms | 312.1 | 63.5 | 0.64 | 1.02 | 1.65 | PASS（504 拍） |
| L2 | `AsyncRstLow` | 21 | 12 → 7 | -0 / -3 / +0 / 0 / 0 | 0 | 2 ms | 181.4 | 46.8 | 0.68 | 1.04 | 1.73 | PASS（504 拍） |
| L2 | `BusPack` | 20 | 13 → 5 | -2 / -2 / +0 / 0 / 0 | 0 | 2 ms | 166.1 | 30.8 | 0.67 | 1.23 | 1.90 | PASS（500 拍） |
| L3 | `HierParam` | 127 | 81 → 16 | -6 / -39 / +0 / 0 / 0 | 0 | 11 ms | 166.4 | 29.4 | 0.93 | 2.82 | 3.75 | PASS（1004 拍） |
| L3 | `RegFile` | 32 | 22 → 13 | -1 / -5 / +0 / 0 / 0 | `rf[16]` | 19 ms | 158.3 | 29.1 | 0.75 | 1.48 | 2.23 | PASS（1046 拍） |
| L3 | `SyncRam` | 32 | 21 → 11 | -1 / -9 / +0 / 0 / 0 | `v_mem[64]` | 19 ms | 168.6 | 33.3 | 0.71 | 1.31 | 2.02 | PASS（1261 拍） |
| L3b | `ByteEnSram` | 64 | 53 → 14 | -3 / -9 / +0 / 0 / 0 | `v_mem[16]` | 3 ms | 164.2 | 29.1 | 0.74 | 2.35 | 3.09 | PASS（1051 拍） |
| L3b | `SharedPortSram` | 46 | 37 → 15 | -0 / -9 / +0 / 0 / 0 | `v_mem[16]` | 23 ms | 156.5 | 28.4 | 0.67 | 1.56 | 2.23 | PASS（1048 拍） |
| L3b | `RegFile3R1W` | 36 | 25 → 14 | -1 / -6 / +0 / 0 / 0 | `rf[16]` | 2 ms | 159.4 | 30.1 | 0.77 | 1.55 | 2.33 | PASS（1032 拍） |
| L3b | `SameAddrRw` | 37 | 26 → 15 | -1 / -9 / +0 / 0 / 0 | `v_mem[32]` | 20 ms | 162.5 | 29.4 | 0.66 | 1.42 | 2.07 | PASS（1128 拍） |
| L3.5 | `Crc32` | 58 | 48 → 8 | **-2** / **-5** / +0 / 0 / 0 | **1** | 20 ms | 159.9 | 28.5 | 0.77 | 3.39 | 4.16 | PASS（2014 拍，IEEE `0xcbf43926`） |
| L3.5 | `AesRound` | 12473 | 12461 → 106 | **-1** / **-72** / **+1** / 0 / 0 | **1** | 1543 ms | 521.7 | 30.7 | 1.58 | 352.42 | 354.00 | PASS（1006 拍，128-bit `_BitInt`） |
| L3.5 | `SyncFifo` | 63 | 42 → 21 | **-1** / **-13** / +0 / 0 / **1** | **1**, `v_mem[16]` | 20 ms | 161.3 | 28.8 | 0.73 | 2.48 | 3.21 | PASS（3040 拍） |
| L3.5 | `RrArbiter` | 121 | 105 → 27 | -0 / **-10** / +0 / **1** / **1** | **1** | 4 ms | 169.7 | 30.5 | 0.90 | 5.01 | 5.91 | PASS（3030 拍） |
| L4 | `ServSoc` | 1350 | 943 → 158 | **-162** / **-451** / +0 / 0 / 0 | `rf_mem[512]`, `sys_mem[4096]` | 26 ms | 209.2 | 29.4 | 4.87 | 38.01 | 42.88 | PASS（40 项 `rv32ui-p-*`，见 §10） |

> L3.5 优化审计结论：GSIM 六类核心优化均已实测真实触发——`splitNode`（`AesRound`: `split+1`）、`pattern1`（`RrArbiter`: `p1=1`）、`pattern2`（`SyncFifo`/`RrArbiter`: `p2=1`）、`removeDeadNodes`（`Crc32`/`AesRound`/`SyncFifo`）、`aliasAnalysis`（全部 4 项）、`subReset0`（全部 4 项 `subRst=1`）。且 `pure_ms` 在常规模块仅 **1.7–8.0 ms**、`ServSoc` 仅 **42.88 ms**，冷启动主要开销在 Python 解释器启动与 `import pyslang`（~28–63 ms），验证了迁回 C++ `slang` 的极高收益。

### 8.2 负向门禁（10/10 PASS）

在原有 8 项基础上新增 L3b `neg_multi_write_mem`（`[MULTI_WRITE_MEM_ERROR]`: 同拍多地址写）与 `neg_nested_blackbox`（`[BLACKBOX_ERROR]`: 嵌套未知模块 `MissingCell`），全部 10/10 精确拦截。

### 8.3 双覆盖率报告（`run_coverage.py`，全量 18 正向 + 10 负向）

- **前端 Python 语句覆盖率（`coverage.py`）**：**68%**（**2111 / 3111** 行，1000 行未覆盖）。
  - 注：相较 P0 改造前的 84%（1358 / 1625），语句总数近翻倍（新增 `generate`/`for`/纯函数内联/动态切片/拼接左值/平衡树归约等分支，主要由外部 SV 456 用例与 L4 `ServSoc` 覆盖；18 项 L0–L3.5 单元测试本身覆盖了约 68% 的转换器代码）。
- **激励覆盖率（`verilator --coverage-line --coverage-toggle`）**：15/18 模块 **line 100.0%**，17/18 模块 **toggle 100.0%**，**18/18 模块 branch 100.0%**：

| Level | 模块 | Line | Toggle | Branch |
|---|---|---:|---:|---:|
| L0 | `Counter` | 7/7 (100.0%) | 10/10 (100.0%) | 2/2 (100.0%) |
| L1 | `Alu` | 35/35 (100.0%) | 206/206 (100.0%) | 2/2 (100.0%) |
| L1 | `BitOps` | 9/9 (100.0%) | 101/101 (100.0%) | 0/0 (100.0%) |
| L2 | `SyncFsm` | 41/43 (95.3%) | 50/50 (100.0%) | 8/8 (100.0%) |
| L2 | `SyncRstLow` | 10/10 (100.0%) | 19/19 (100.0%) | 2/2 (100.0%) |
| L2 | `AsyncRstLow` | 10/10 (100.0%) | 19/19 (100.0%) | 2/2 (100.0%) |
| L2 | `BusPack` | 8/8 (100.0%) | 96/96 (100.0%) | 0/0 (100.0%) |
| L3 | `HierParam` | 26/28 (92.9%) | 287/295 (97.3%) | 4/4 (100.0%) |
| L3 | `RegFile` | 13/13 (100.0%) | 112/112 (100.0%) | 2/2 (100.0%) |
| L3 | `SyncRam` | 15/15 (100.0%) | 74/74 (100.0%) | 4/4 (100.0%) |
| L3b | `ByteEnSram` | 20/20 (100.0%) | 80/80 (100.0%) | 12/12 (100.0%) |
| L3b | `SharedPortSram` | 18/18 (100.0%) | 68/68 (100.0%) | 2/2 (100.0%) |
| L3b | `RegFile3R1W` | 13/13 (100.0%) | 146/146 (100.0%) | 2/2 (100.0%) |
| L3b | `SameAddrRw` | 16/16 (100.0%) | 109/109 (100.0%) | 6/6 (100.0%) |
| L3.5 | `Crc32` | 20/20 (100.0%) | 107/107 (100.0%) | 6/6 (100.0%) |
| L3.5 | `AesRound` | 117/118 (99.2%) | 1411/1411 (100.0%) | 4/4 (100.0%) |
| L3.5 | `SyncFifo` | 32/32 (100.0%) | 91/91 (100.0%) | 8/8 (100.0%) |
| L3.5 | `RrArbiter` | 57/57 (100.0%) | 80/80 (100.0%) | 6/6 (100.0%) |

---

## 9. P0 补齐与外部 SV 456 用例复测对比

详表与状态迁移明细见 [SV_SUPPORT_MATRIX.md](file:///home/antigravity/gsim-verilog/SV_SUPPORT_MATRIX.md) §6 与 [p0_diff.json](file:///home/antigravity/gsim-verilog/build/sv_audit/p0_diff.json)：

- **总 `PASS`**：`104 → 279`（**+175 net**；占全部 456 用例 **61.2%**，占剔除 `REJECT`(87)/`NO_TOP`(7) 后的有效子集 **77.1%**）。
- **分语料库**：`sv-tests` 16 → **153** (+137)、`yosys/simple` 37 → **55** (+18)、`yosys/memories` 13 → **14** (+1)、`verilator/t` 38 → **57** (+19)。
- **总 `TODO`**：`255 → 83`（**-67.5%**；剩余：`UNSUPPORTED`=51、`SLANG_DIAG`=15、`GSIM_IR`=10、`CRASH`=6、`TIMEOUT`=1）。
- **门禁一致性**：`TODO → PASS` 176，`REJECT → PASS` 9（误拒修正）；原 `PASS → TODO/REJECT` 10 项中 6 项为新启用的更严格门禁（多地址写内存、非 0 已驱动 `initializer`、空黑盒），其余 4 项为真实边界/并发超时；此前 `t_math_imm2.v` 已由 `Parameter` 切片补丁修复。

---

## 10. L4 CPU 核扫描、`ServSoc` `rv32ui-p-*` 验证与 `-O3` 吞吐

### 10.1 L4 候选核缺口扫描（[scan_l4_cores.py](file:///home/antigravity/gsim-verilog/scan_l4_cores.py)，不绕过 `'bx` 门禁）

| 候选核配置 | 顶层模块 | 结果 | 详情 |
|---|---|---|---|
| `serv_rf_top_default` | `serv_rf_top` | `FAIL_FE` | `[FOUR_STATE_ERROR] serv_rf_ram__width2_csr_regs4_depth576: 4-state literal '1'bx' is forbidden` |
| `serv_synth_wrapper_no_csr` | `serv_synth_wrapper` (`-P WITH_CSR=0`) | **`PASS`** | **零修改上游 RTL**，FIR 1,189 行，GSIM 126 节点 / 8 superNodes，`pure=40.981 ms`，`clang++-19 -fsyntax-only` PASS |
| `picorv32_synthesis` | `picorv32` (`-D SYNTHESIS`) | `FAIL_FE` | `[FOUR_STATE_ERROR] picorv32: 4-state literal '32'dx' is forbidden` |

### 10.2 `ServSoc` 运行 `rv32ui-p-*` 全量实测（[run_l4_riscv.py](file:///home/antigravity/gsim-verilog/run_l4_riscv.py)）

- **SoC 构造**：[serv_soc_top.v](file:///home/antigravity/gsim-verilog/tests/l4/serv_soc_top.v) 零修改例化 `serv_synth_wrapper #(.WITH_CSR(0), .RF_WIDTH(2), .RESET_STRATEGY("MINI"))`，外接 2 态 RF SRAM（512×2，复刻 `serv_rf_ram.v` 的 `x0` 归零掩码）、16 KB 统一字节使能 SRAM（4096×32，含复位期加载口）与 `0x8000_0000` `tohost` MMIO。
- **编译指标**：1,350 行 FIRRTL；前端 `pure=42.876 ms`（`import=29.429 ms`, `parse=4.871 ms`, `lower=38.005 ms`）；GSIM `943 → 158` 节点 / `10 superNodes`（`dead-162`, `alias-451`, 双 `NO Loop!`, `26 ms`）。
- **指令集测试结果**：**`PASS = 40 | SKIP = 3 | FAIL = 0 | TOTAL = 43`**（全部 40 项 `tohost == 1` 且 11 路总线/MMIO 端口与 Verilator 5.020 **逐拍 0 误差**，含 `ld_st` 51,105 拍与 `st_ld` 20,961 拍）。
  - 跳过 3 项：`fence`（需内存序语义）、`fence_i`（需 Zifencei 取指冲刷）、`ma_data`（需非对齐访存异常 CSR，而本配置 `WITH_CSR=0`）。

### 10.3 `-O3` 单线程吞吐对比（GSIM vs Verilator 5.020）

| 测试程序 | 重复次数 | GSIM `-O3` (KHz) | GSIM 耗时 | Verilator `-O3` (KHz) | Verilator 耗时 | 比值 (GSIM / Verilator) |
|---|---:|---:|---:|---:|---:|---:|
| `rv32ui-p-add` | 85 | **9,132.08** | 163.688 ms | 8,740.15 | 171.018 ms | **1.04×** |
| `rv32ui-p-sll` | 73 | **9,060.42** | 165.282 ms | 8,882.06 | 168.593 ms | **1.02×** |
| `rv32ui-p-lw` | 100 | **7,417.96** | 134.727 ms | 7,132.43 | 140.107 ms | **1.04×** |
| `rv32ui-p-ld_st` | 29 | 9,663.25 | 153.360 ms | **9,936.55** | 149.139 ms | 0.97× |

---

## 11. 完整产物索引

- **核心文档**
  - 上游 GSIM 缺陷与规避档案：[GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)
  - 双边 IR 生成与消费对齐规范：[IR_ALIGNMENT.md](file:///home/antigravity/gsim-verilog/IR_ALIGNMENT.md)
  - C++ `slang` 迁移规格蓝图：[CPP_PORT_SPEC.md](file:///home/antigravity/gsim-verilog/CPP_PORT_SPEC.md)
  - SV 语法特性支持矩阵与 P0 复测对比：[SV_SUPPORT_MATRIX.md](file:///home/antigravity/gsim-verilog/SV_SUPPORT_MATRIX.md)
- **前端与测试集**
  - 路线一前端（冻结基线）：[v2fir_yosys.py](file:///home/antigravity/gsim-verilog/route1_yosys/v2fir_yosys.py)
  - 路线二前端（L0–L4 全量）：[v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py)
  - 测试用例与驱动：`/home/antigravity/gsim-verilog/tests/{l0,l1,l2,l3,l3b,l3_5,l4,l_neg}/`、`/home/antigravity/gsim-verilog/harness/`
- **脚本与原始 JSON**
  - L0–L3.5 + L-Neg 回归：[run_route2.py](file:///home/antigravity/gsim-verilog/run_route2.py) → [results.json](file:///home/antigravity/gsim-verilog/build/route2_l3/results.json)
  - 双覆盖率脚本：[run_coverage.py](file:///home/antigravity/gsim-verilog/run_coverage.py) → [summary.json](file:///home/antigravity/gsim-verilog/build/coverage/summary.json)
  - SV 456 用例审计：[run_sv_audit.py](file:///home/antigravity/gsim-verilog/run_sv_audit.py) → [audit_results.json](file:///home/antigravity/gsim-verilog/build/sv_audit/audit_results.json)、[p0_diff.json](file:///home/antigravity/gsim-verilog/build/sv_audit/p0_diff.json)
  - L4 核扫描与 `rv32ui-p-*`：[scan_l4_cores.py](file:///home/antigravity/gsim-verilog/scan_l4_cores.py) → [core_scan.json](file:///home/antigravity/gsim-verilog/build/l4/core_scan.json)；[run_l4_riscv.py](file:///home/antigravity/gsim-verilog/run_l4_riscv.py) → [riscv_results.json](file:///home/antigravity/gsim-verilog/build/l4/riscv_results.json)
  - M1–M4 审计 diff 与 Ibex 产物：[m1_m3_diff.json](file:///home/antigravity/gsim-verilog/build/sv_audit/m1_m3_diff.json)、[ibex_scan.json](file:///home/antigravity/gsim-verilog/build/l4b/ibex_scan.json)、[ibex_riscv_results.json](file:///home/antigravity/gsim-verilog/build/l4b/ibex_riscv_results.json)、[run_l4b_ibex.py](file:///home/antigravity/gsim-verilog/run_l4b_ibex.py)

---

## 12. M1–M3 现代 SV 特性与 M4 Ibex 实战验证

在不修改上游 `/home/antigravity/gsim` 与 `ext_tests/ibex` 的前提下，完成了最小现代 SV 闭环（M1 类型底座 → M2 表达式/控制流/`--x-assign`/`UNDRIVEN_SIGNAL_ERROR` → M3 非压缩数组分层）及 lowRISC `IbexSoc` 实战验证（M4）。

### 12.1 核心增量能力（M1–M3）

- **M1 类型底座**：统一 `_canon_type` 解包 `TypeAliasType`；支持 `enum`、`struct packed` / 嵌套字段读写（`MemberAccess`）与 `typedef` 别名（新增 `SvTypesStructEnum` 2007 拍 0 误差）。
- **M2 表达式、控制流与门禁**：支持 `inside` 集合/区间、`unique case ... inside`、复合赋值（`LValueReference`）、`div`/`rem`、`pow` 常量折叠、`foreach` 展开；新增显式 `--x-assign={error,0}`（默认严格 `error`）与 `UNDRIVEN_SIGNAL_ERROR`（接管无驱动信号，消除原 `isAggr` 断言崩溃）；死分支剪枝接入 `check_stmt_4state` 与 `_const_sigs` 常量折叠（新增 `SvExprControl` 2010 拍 0 误差及负向 `neg_inside_xz`、`neg_undriven`）。
- **M3 非压缩数组分层**：`cmem` 与标量化（`ScalarArrayInfo`，`MAX_SCALAR_ARRAY = 256`）分层共存——仅同步写的大/中数组保留 `cmem`（7 项既有 memory 回归保持 `cmem`），无同步写的小数组与非压缩数组端口统一标量扁平化为 `<name>__e<i>`，支持 `localparam` 常量数组查表（新增 `SvUnpackedArrays` 2012 拍 0 误差）。

### 12.2 M4 排查修复的两大真实前端 Bug

1. **`UnbasedUnsizedIntegerLiteral` 字符串误判（`'0` ↔ `'1`）**：原 4 处检查（`check_expr_4state`、`try_eval_const_int`、`_lower_sarr_elem_rhs`、`lower_expr`）使用 `"1" in str(val)`，会把 `1'b0`（含字符 `'1'`）误判为全 1、把 `8'd255`/`32'd4294967295` 误判为 `'0`。新增 [`ModuleEmitter._unbased_lit_is_ones`](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py#L2680-L2687) 统一改用 `SVInt.hasUnknown` / `countZs()` / `countOnes()` 判定，修复后 `IbexSoc` 由 `0/40` 跃升至 `30/40 PASS`。
2. **多 `always_ff` 驱动同一 packed array 寄存器不重叠位段**：`ibex_fetch_fifo` 通过 `generate for` 生成 3 个 `always_ff` 分别驱动 `rdata_q[0..2]`（96-bit）与 `err_q[0..2]`（3-bit），原实现按过程块重复声明并触发 FIRRTL last-connect 丢弃前两项写入。新增 [`_prepare_split_seq_regs`](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py#L4346-L4478)、[`_remap_seq_targets`](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py#L4480-L4498)、[`_expand_split_reg_set`](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py#L4500-L4513) 与 [`_extract_const_assigns_ex`](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py#L2471-L2508)，在不重叠前提下自动拆分为 `<r>__bs<hi>_<lo>` 子寄存器并重建 `cat(...)` 有效值（重叠位段报 `MULTI_DRIVER_ERROR`），修复后 `IbexSoc` 达到 **`40/40 PASS`**。已在 [sv_expr_control.sv](file:///home/antigravity/gsim-verilog/tests/l3_sv/sv_expr_control.sv) 与 [sv_unpacked_arrays.sv](file:///home/antigravity/gsim-verilog/tests/l3_sv/sv_unpacked_arrays.sv) 补充永久回归。

### 12.3 Ibex 模块扫描与 `IbexSoc` 实测结果（零修改上游）

- **模块扫描**（[ibex_scan.json](file:///home/antigravity/gsim-verilog/build/l4b/ibex_scan.json)）：`ibex_alu`、`ibex_decoder`、`ibex_register_file_ff`、`ibex_controller`、`ibex_id_stage`、`ibex_core`（`RV32MSlow, RV32Zca`）在 `error` 与 `0` 两种模式下**全部 `PASS`**（双 `NO Loop!`）。`ibex_core`（`error`）：`8443L` FIR、`580 nodes / 64 superNodes`、`pure=376.9ms`、`gsim=377ms`。`ibex_core_no_m`（`RV32MNone`）触发真实 `UNDRIVEN_SIGNAL_ERROR`（`ibex_ex_block` 的 `multdiv_alu_operand_a` 无驱动），作为门禁样本保留。
- **`IbexSoc` 全量 `rv32ui-p-*` 严格模式（`--x-assign=error`）差分**（[ibex_riscv_results.json](file:///home/antigravity/gsim-verilog/build/l4b/ibex_riscv_results.json)）：
  - 构建：`9086L` FIR、`fe_wall=534.7ms`（`import=26.2ms`、`parse=36.9ms`、`lower=326.3ms`、`pure=363.1ms`）、`init_nodes=8044 -> final_nodes=630`、`super_nodes=64`、`dead-1473`、`alias-1573`、`gsim=645ms`、`NO Loop! × 2`。
  - 差分结果：**`PASS=40 SKIP=3 FAIL=0 TOTAL=43`**（`fence`/`fence_i`/`ma_data` 按极简无 CSR harness 跳过）。
- **`-O3` 独立吞吐对比**（GSIM vs Verilator，含每 rep 重载 4096 word）：

| 用例 | reps | GSIM (KHz) | GSIM 耗时 | Verilator (KHz) | Verilator 耗时 | 比值 (GSIM / Verilator) |
|---|---:|---:|---:|---:|---:|---:|
| `rv32ui-p-add` | 87 | **857.28** | 47.089 ms | 670.05 | 60.117 ms | **1.28×** |
| `rv32ui-p-sll` | 87 | **884.11** | 48.415 ms | 720.55 | 59.284 ms | **1.23×** |
| `rv32ui-p-lw` | 91 | **709.56** | 33.858 ms | 397.83 | 60.159 ms | **1.78×** |
| `rv32ui-p-ld_st` | 73 | 1116.24 | 86.195 ms | **1580.27** | 60.838 ms | 0.71× |

### 12.4 456 用例 SV 审计对比

- 与 P0 后快照相比：`PASS` **279 → 311**（`+32`、`lost_pass=0`），`REJECT` **87 → 77**，`TODO` **83 → 61**，`TODO(GSIM_IR)` **10 → 0**（修复 `emit_child_inputs` 词级伪环后，全语料库后端断言清零；详见 [SV_SUPPORT_MATRIX.md](file:///home/antigravity/gsim-verilog/SV_SUPPORT_MATRIX.md) §7）。
