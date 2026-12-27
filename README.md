> **声明**：本仓库仅为技术路线探索与实验记录，不构成任何工程质量保证或生产可用性承诺。

# gsim-verilog-frontend

面向 [GSIM](https://github.com/OpenXiangShan/gsim)（`master-2026-12-23-721428c`）的 SystemVerilog / Verilog 前端研究与验证工程。  
在**零修改上游 GSIM 与上游处理器 RTL** 的前提下，验证并实现了主线 **路线二（`pyslang 12.3 → FIRRTL 3.3.0 → GSIM`）**，并与冻结基线 **路线一（`sv2v + Yosys 0.33`）** 进行全面量化对比。

## 核心里程碑

- **L0–L3SV 正向差分**：**21 / 21 PASS**（Verilator 5.020 逐拍 0 误差，7 项存储回归保持 `cmem`）
- **L-Neg 安全门禁**：**12 / 12 PASS**（锁存器 / 组合环 / `inout` / 4 态 & `inside` `x,z` / 黑盒 / 多时钟 / `negedge` / 多写口 / 无驱动信号）
- **L4a `ServSoc`**（零修改 `olofk/serv@f200eb2`, `WITH_CSR=0`）：`rv32ui-p-*` **40 PASS / 3 SKIP / 0 FAIL**，`-O3` 达 **7.42–9.66 MHz**（**0.97×–1.04×** Verilator）
- **L4b `IbexSoc`**（零修改 `lowRISC/ibex@35c95d7`, `RV32MSlow, RV32Zca`）：严格 `--x-assign=error` 下 `rv32ui-p-*` **40 PASS / 3 SKIP / 0 FAIL**，`-O3` 单跑 `add`/`sll`/`lw` 为 Verilator 的 **1.16×–1.87×**（`ld_st` 0.73×）
- **456 外部 SV 语料库审计**：`PASS` **104 → 279 → 311**（有效可综合子集 **311 / 372 = 83.6%**，`lost_pass=0`，**`TODO(GSIM_IR) = 0`**）

## 文档导航

| 文档 | 说明 |
|---|---|
| **[ROUTE2_ANALYSIS_REPORT.md](ROUTE2_ANALYSIS_REPORT.md)** | 路线二深度分析报告（优势、局限性、开发问题复盘、功能边界与演进路线） |
| **[docs/route2_analysis_dashboard.html](docs/route2_analysis_dashboard.html)** | 交互式可视化分析看板（下载后浏览器直接打开，支持亮/暗主题与 5 个交互视图） |
| [GSIM_UPSTREAM_BUGS.md](GSIM_UPSTREAM_BUGS.md) | 上游 GSIM 兼容性说明、已知问题（#1–#3）与前端/驱动适配记录 |
| [IR_ALIGNMENT.md](IR_ALIGNMENT.md) | 双边 FIRRTL 3.3.0 IR 生成与消费对齐规范（§1–§8） |
| [CPP_PORT_SPEC.md](CPP_PORT_SPEC.md) | 原生 C++ `slang` 迁移规格蓝图与不变量契约（§1–§5） |
| [SV_SUPPORT_MATRIX.md](SV_SUPPORT_MATRIX.md) | 456 用例 SV 特性支持矩阵与三阶段演进明细（§1–§7） |
| [REPORT.md](REPORT.md) | 阶段性全量实验记录（§1–§12） |

## 仓库目录

```text
gsim-verilog-frontend/
├── route1_yosys/                 # 路线一：sv2v + Yosys 0.33 + 清洗（冻结基线）
├── route2_pyslang/               # 路线二：v2fir_pyslang.py（pyslang 12.3 → FIRRTL 3.3.0）
├── tests/                        # L0–L3.5, L3SV, L4/L4b SoC 顶层与 L-Neg 负向用例
├── harness/                      # GSIM vs Verilator 5.020 C++20 差分驱动与吞吐基准
├── results/                      # 归档的轻量实测 JSON（回归、审计、SERV/Ibex、覆盖率）
├── docs/                         # 独立可浏览的可视化 HTML 分析看板
├── run_all.py                    # 双路线 L0–L2 回归脚本
├── run_route2.py                 # 路线二 L0–L3SV + L-Neg 全量回归
├── run_coverage.py               # Python 前端 + Verilator RTL 双覆盖率
├── run_sv_audit.py               # 外部 456 用例 SV 语法审计
├── scan_l4_cores.py / run_l4_riscv.py   # SERV/PicoRV32 扫描与 rv32ui-p-* 差分
└── scan_ibex.py / run_l4b_ibex.py       # Ibex 模块扫描与 rv32ui-p-* 差分
```

> 说明：本仓库**不包含**构建产物（`build/`）、外部克隆仓库（`ext_tests/`）或二进制工具（`tools/`）。

## 外部依赖与复现版本

| 依赖 | 建议路径 | 参考 commit | 仓库地址 |
|---|---|---|---|
| `gsim` | `/home/antigravity/gsim` | `721428c` | 上游 GSIM（保持零修改） |
| `ibex` | `ext_tests/ibex` | `35c95d7` | https://github.com/lowRISC/ibex |
| `serv` | `ext_tests/serv` | `f200eb2` | https://github.com/olofk/serv |
| `picorv32` | `ext_tests/picorv32` | `ef203c2` | https://github.com/YosysHQ/picorv32 |
| `riscv-tests` | `ext_tests/riscv-tests` | `d11abcf` | https://github.com/riscv-software-src/riscv-tests |
| `sv-tests` | `ext_tests/sv-tests` | `4e52bc4` | https://github.com/chipsalliance/sv-tests |
| `yosys` | `ext_tests/yosys` | `72cc9d9` | https://github.com/YosysHQ/yosys |
| `verilator` | `ext_tests/verilator` | `fd909f1` | https://github.com/verilator/verilator |

环境工具：`python3`（`pyslang 12.3`）、`clang++-19`、`verilator 5.020`、`riscv64-unknown-elf-gcc`。

## 快速复现命令

```bash
# 1. 路线二 L0–L3SV + L-Neg 全量回归（21 正向 + 12 负向）
python3 run_route2.py

# 2. L4a ServSoc rv32ui-p-* 差分 + -O3 吞吐对比
python3 run_l4_riscv.py

# 3. L4b IbexSoc 严格模式 rv32ui-p-* 差分 + -O3 吞吐对比
python3 run_l4b_ibex.py error

# 4. 外部 456 用例 SV 语料库审计
python3 run_sv_audit.py
```

## 许可证与第三方声明

- 本仓库原创代码与文档采用 **木兰宽松许可证，第 2 版（Mulan PSL v2）**，详见 [LICENSE](LICENSE)。
- 所有外部工具、依赖库与测试语料库的许可证及使用声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
