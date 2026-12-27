# 第三方开源项目声明（Third-Party Notices）

本仓库（`gsim-verilog-frontend`）自身原创代码与文档采用 **木兰宽松许可证，第 2 版（Mulan PSL v2）** 发布，详见 [LICENSE](LICENSE)。

> **分发说明**：本仓库**不包含、不打包也不分发**下述任何第三方开源项目的源码或二进制文件（`ext_tests/`、`tools/` 与 `build/` 均在 `.gitignore` 中排除）。所有外部项目仅由用户在本地环境中自行安装或克隆，并通过命令行工具、Python 包或测试激励接口进行调用与验证。

---

## 1. 核心依赖与参考项目

| 项目 | 仓库 / 来源 | 参考版本 / commit | 许可证 | 本仓库使用方式 |
|---|---|---|---|---|
| **GSIM** | https://github.com/OpenXiangShan/gsim | `721428c` | 上游仓库当前未包含 `LICENSE` 文件（截至本次检出时 GitHub 元数据为 `null`） | 外部仿真后端可执行程序，仅通过命令行调用，保持零修改 |
| **pyslang / slang** | https://github.com/MikePopoloski/slang | `pyslang 12.3` | MIT License (`Copyright (c) 2015-2026 Michael Popoloski`) | 路线二前端通过 Python 包 `pyslang` 调用其解析与 Elaboration API |
| **Verilator** | https://github.com/verilator/verilator | `5.020` / `fd909f1` | LGPL-3.0 | 差分测试参考仿真器（外部 CLI 调用）；`ext_tests/verilator` 仅作只读语料库审计 |
| **Yosys** | https://github.com/YosysHQ/yosys | `0.33` / `72cc9d9` | ISC License (`Copyright (C) 2012 - 2026 Claire Xenia Wolf`) | 路线一基线工具（外部 CLI 调用）；`ext_tests/yosys` 仅作只读语料库审计 |

## 2. 外部测试与基准语料库（均未随本仓库分发）

| 项目 | 仓库 | 参考 commit | 许可证 | 用途 |
|---|---|---|---|---|
| **lowRISC Ibex** | https://github.com/lowRISC/ibex | `35c95d7` | Apache License 2.0 | L4b RISC-V 处理器只读测试对象（零修改） |
| **SERV** | https://github.com/olofk/serv | `f200eb2` | ISC License (`Copyright 2019, Olof Kindgren`) | L4a RISC-V 处理器只读测试对象（零修改） |
| **PicoRV32** | https://github.com/YosysHQ/picorv32 | `ef203c2` | ISC License (`Copyright (C) 2015 - 2021 Claire Xenia Wolf`) | L4 兼容性扫描对象（只读） |
| **riscv-tests** | https://github.com/riscv-software-src/riscv-tests | `d11abcf` | BSD-3-Clause (`Copyright (c) 2012-2015, The Regents of the University of California`) | `rv32ui-p-*` 指令集回归汇编测试（只读引用） |
| **sv-tests** | https://github.com/chipsalliance/sv-tests | `4e52bc4` | ISC License (`Copyright (C) 2020 The Symbiflow Authors`) | SystemVerilog 语法审计语料库（只读） |

## 3. 合规与注意事项

1. 本仓库仅向读者提供上述外部项目的链接与版本号，**请在使用或二次分发那些第三方项目时遵守其各自的原始许可证条款**。
2. 特别说明：上游 `OpenXiangShan/gsim` 在 `721428c` 检出版本中未附带显式 `LICENSE` 文件，其自身许可范围应以上游作者或仓库后续发布的正式许可证为准。
3. 本仓库中的 `tests/l4/riscv_test.h` 与 `tests/l4*/link*.ld` 为面向极简无 CSR 仿真环境的轻量宏与链接脚本，未拷贝 `riscv-tests` 正文。
4. `docs/route2_analysis_dashboard.html` 为自包含交互报告，页面中引用了静态样式脚本 `tailwindcss.min.js`，不涉及随仓库分发该脚本源码。
