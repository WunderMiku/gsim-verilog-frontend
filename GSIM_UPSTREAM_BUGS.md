# 上游 GSIM 已知缺陷与前端/驱动规避档案

> 适用上游版本：`/home/antigravity/gsim`（`master-2026-12-23-721428c`）  
> 策略声明：上游仓库保持 **零修改**（`git status` 干净），避免改动上游源码引入不可控回归。下列缺陷与未覆盖路径均在路线二前端（[v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py)）或外围 C++ 测试驱动侧用显式、可审计的方式规避；若未来上游修复或向其提交 PR，可直接以本文档行号与最小修复建议为据。

---

## 1. 汇总总表

| 编号 | 类别 | 上游源码位置 | 影响范围 | 前端 / 驱动处理方式 | 回归验证状态 |
|---|---|---|---|---|---|
| **Bug #1** | 实锤 Bug | `src/cppEmitter.cpp:1307-1334` | `init()` 的 `memset` 少乘 `sizeof(uint32_t)`，仅清零前 1/4 字节；栈上 DUT 靠后寄存器与 `memory[]` 含栈垃圾 | 所有差分驱动改用 `static S<Top> dut;`（BSS 零初始化）并附显式注释；内存激励严格先写后读 | PASS（`run_route2.py` 18/18 + `ServSoc` 40 项 `rv32ui-p-*` 全部 0 误差） |
| **Bug #2** | 实锤 Bug | `src/mergeNodes.cpp:261-269`、`src/cppEmitter.cpp:359-371,730-742,854-859,1091-1093` | 顶层 `input arst : AsyncReset` 仅首拍生效，运行期再拉高不再触发 `subResetN()` | 前端将异步复位降级为 2 态周期精确 `reg q_reg` + `node q_eff = mux(arst_active, init, q_reg)` + `when arst_active` | PASS（`AsyncRstLow` 504 拍 0 误差） |
| **Bug #3** | 实锤 Bug | `src/main.cpp:436-438`、`src/replication.cpp:28-30,63-119` | 派生异步复位节点被 `replicationOpt` 误删为 `$DUP_1`，导致 `subResetN()` 读取恒 0 死变量 | 同 Bug #2，彻底避开 `SUPER_ASYNC_RESET` | PASS（`AsyncRstLow` 504 拍 0 误差） |
| **边界 #4** | 未覆盖路径 / 输入契约 | `src/AST2Graph.cpp:973-986` vs `1156-1162` | 顶层 `visitConnect` 不为 `NODE_WRITER` 包装 `OP_WRITE_MEM`，仅 `whenConnect` 执行转换 | 前端发射的所有 `write mport` 写入一律包在 `when en : connect wmp, data` 内（无条件写包 `when UInt<1>(1) :`） | PASS（`RegFile`/`SyncRam`/L3b 全绿） |
| **语义 #5** | 设计语义对齐 | `src/cppEmitter.cpp:862-875` | `step()` 在 `subStep0()` **之前**调用 `resetAll()`，顶层 `input rst` 直连 `regreset` 会早 1 拍生效 | 同步高有效顶层 `input rst` 用 `when rst` 保持相位一致；同步低有效用派生 `wire __rst_hi` 接 `regreset` 以同时命中 `subReset0()` 与逐拍 0 误差 | PASS（`SyncFsm`/`SyncRstLow` 504 拍 0 误差） |

---

## 2. Bug #1：`S<Top>::init()` 中 `memset` 指针减法少乘 `sizeof(uint32_t)`

- **源码证据**：`src/cppEmitter.cpp:1307-1334`
  - 第 1315、1327 行声明哨兵成员为 `uint32_t _var_start;` 与 `uint32_t _var_end;`，中间放置全部信号、寄存器以及排在末尾的 `memory[]` 数组。
  - 第 1309 行 `#ifdef RANDOMIZE_INIT` 中的循环 `for (uint32_t *p = &_var_start; p != &_var_end; p ++)` 按 4 字节步进遍历，写法正确。
  - 但第 1330、1333 行生成的代码为：
    ```cpp
    memset(&_var_start, 0, &_var_end - &_var_start);
    ```
  - **根因**：`uint32_t* - uint32_t*` 得到的是 `uint32_t` **元素个数**而非字节数，而 `memset` 第 3 参数要求字节数。因此 `init()` 实际只清零了 `[&_var_start, &_var_end)` 区间的前 **1/4** 字节，后 3/4 字节（靠后寄存器和末尾 `v_mem[]` 数组）完全未清零。
  - **次生问题**：第 1330 行落在 `#ifdef RANDOMIZE_INIT` 分支内，原注释意图“覆写零复位寄存器”，实际无差别清零了前 1/4 刚被 `rand()` 初始化的字段。
- **复现现象**：`SameAddrRw` 在覆盖率构建（无 ASan、`-O1`）下使用栈对象 `SSameAddrRw dut;`，总状态区约 176 字节，末尾 128 字节为 `v_mem[32]`；叠加驱动首轮循环读了未写地址，第 1 拍即暴露 `gsim rd_old=0x3` vs `ref=0x0`。
- **上游为何未踩到**：
  - `emu/emu.cpp:321` 使用 `new DUT_NAME()` 在堆上分配，OS 新映射匿名页碰巧全 0；
  - `test/` 下 22 个原生测试不含大尺寸 `cmem`/`smem` 数组。
- **当前处理方式（零修改上游）**：
  - 所有差分与覆盖率 C++ 驱动将 DUT 改为 `static S<Top> dut;`（利用 C++ 静态存储期 BSS 段在构造函数前整对象零初始化），并在代码注释中显式标注本缺陷。
  - 所有内存测试驱动严格遵守“先写后读”激励契约，避免依赖未初始化地址取值。
- **上游最小参考修复（仅供未来提 PR）**：
  - 将第 1330、1333 行的 `&_var_end - &_var_start` 改为 `(char*)&_var_end - (char*)&_var_start`（或 `(&_var_end - &_var_start) * sizeof(uint32_t)`），并审视 `#ifdef RANDOMIZE_INIT` 下第 1330 行是否应改为仅清零带零复位的寄存器。

---

## 3. Bug #2：顶层 `input arst : AsyncReset` 初始化后永不再次触发

- **源码证据**：
  - `src/mergeNodes.cpp:261-269`：将异步复位源节点所在的 supernode 标记为 `SUPER_ASYNC_RESET`。
  - `src/cppEmitter.cpp:854-859`：`resetAll()` 显式跳过 `if (resetSuper[i]->superType == SUPER_ASYNC_RESET) continue;`，因此在 `step()` 开头不调用异步 `subResetN()`。
  - `src/cppEmitter.cpp:730-742`：异步 `subResetN()` 仅在该 `SUPER_ASYNC_RESET` supernode 被 `activeFlags` 激活、进入 `subStep0()` 时执行。
  - `src/cppEmitter.cpp:359-371`（`genInterfaceInput`）：`set_arst(val)` 只激活 `input->next` 后继所在的 supernode，**未激活 `input` 自身所在的 `SUPER_ASYNC_RESET` supernode**；且 `src/cppEmitter.cpp:1091-1093` 仅将 `SUPER_EXTMOD` 纳入 `alwaysActive`。
- **结果**：仅首拍因 `init()` 调用 `activateAll()` 触发过一次，运行期再次拉高 `set_arst(1)` 异步复位完全不生效。
- **前端处理方式（零修改上游）**：
  - 不发射 `AsyncReset` 类型与原生异步 `regreset`，统一降级为 2 态周期精确模式：
    ```firrtl
    node __arst_active_N = eq(arst_n, UInt<1>(0))
    reg q_reg : UInt<W>, clk
    node q_eff = mux(__arst_active_N, init, q_reg)
    when __arst_active_N :
      connect q_reg, init
    else :
      ...
    ```
  - 组合/时序读路径一律读 `q_eff`，写路径写 `q_reg`，在初始复位、正常周期和运行中异步拉低复位上均与 Verilator 逐拍 0 误差。
- **上游最小参考修复（仅供未来提 PR）**：在 `genInterfaceInput` 中对 `input->isAsyncReset()` 额外激活 `input->super->cppId`（或将其所在 supernode 纳入 `alwaysActive` / `resetAll()`）。

---

## 4. Bug #3：派生异步复位节点被 `replicationOpt` 误删

- **源码证据**：
  - `src/main.cpp:436-438`：`graphPartition()`（内部调用 `mergeResetAll()`）排在 `replicationOpt()` **之前**。
  - `src/replication.cpp:28-30, 63-119`：`mustNodes` 仅保护了数组索引依赖节点，未保护 `isReset()` / `SUPER_ASYNC_RESET` 引用的 `resetNode`。
- **结果**：低有效异步复位取反生成的派生节点（如 `arst_hi_u = eq(arst_n, 0)`，算子数 `op = 1 < 3`）会被 `replicationOpt` 复制为消费者 supernode 内的局部量 `$DUP_1`，同时原节点被标记为 `REPLICATION_NODE` 并从 `sortedSuper` 删除；而 `subReset0()` 仍读取原成员变量 `arst_hi_u`（恒为 0），导致异步复位彻底失效。
- **上游为何未踩到**：`test/` 下 **0 条 `AsyncReset` 测试**；Chisel 生成的大型设计中异步复位多源自 `extmodule`（走 `SUPER_EXTMOD` 常活路径）或高扇出节点（超过 `op * next.size() < 3` 阈值）。
- **前端处理方式**：同 Bug #2，完全避开 `SUPER_ASYNC_RESET`。
- **上游最小参考修复（仅供未来提 PR）**：在 `replicationOpt()` 中将所有 `allReset` 中的 `super->resetNode`（及 `member->isReset()`）加入 `mustNodes`。

---

## 5. 边界 #4 与语义 #5（非 Defect，但须严格对齐）

### 5.1 边界 #4：顶层 `visitConnect` 不为 `NODE_WRITER` 包装 `OP_WRITE_MEM`
- **源码证据**：`src/AST2Graph.cpp:973-986`（`visitConnect`）直接构造普通赋值；只有 `src/AST2Graph.cpp:1156-1162`（`whenConnect`）会将 `NODE_WRITER`/`NODE_INFER`/`NODE_READWRITER` 的 RHS 包装为 `OP_WRITE_MEM` 并调用 `node->set_writer()`。
- **前端处理方式**：路线二发射的所有 `write mport` 连接语句**一律包在 `when en :` 内**（即使无条件写也显式包 `when UInt<1>(1) :`）。

### 5.2 语义 #5：`resetAll()` 位于 `subStep0()` 之前的相位差异
- **源码证据**：`src/cppEmitter.cpp:862-875` 中 `step()` 顺序为 `resetAll(); -> 更新 reset 快照 -> subStep0(); -> cycles++;`。
- **前端处理方式**：
  - 顶层 `input rst` 高有效同步复位：使用普通 `reg` + `when rst : connect q_reg, init else : ...`，避免 `resetAll()` 比数据输入早 1 拍生效。
  - 顶层 `input rst_n` 低有效同步复位：通过派生 `wire __rst_hi : UInt<1>; connect __rst_hi, eq(rst_n, UInt<1>(0))` 接 `regreset` 并保留 `when __rst_hi` 保护，`__rst_hi` 在当拍 `subStep0()` 更新并在下一拍 `resetAll()` 生效，**既真实命中 GSIM `subReset0()` 统一复位优化，又与 Verilator 逐拍 0 误差**。
