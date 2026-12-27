# C++ `slang` 迁移规格蓝图（`CPP_PORT_SPEC.md`）

本文档为将路线二原型（[v2fir_pyslang.py](file:///home/antigravity/gsim-verilog/route2_pyslang/v2fir_pyslang.py)）迁移至 C++ `slang`（直建 GSIM Graph 或输出 FIRRTL 3.3.0）的精简规格蓝图。所有签名与契约均对齐当前实测实现，不涉及尚未验证的扩展。

---

## §1 核心数据结构

以下结构直接对应 `v2fir_pyslang.py` 中的核心数据模型，迁移 C++ 时建议放入 `namespace gsim_sv` 并以 `Arena` / `std::vector` 托管生命周期：

```cpp
struct SigInfo {
  std::string name;       // 规范化层级键名（generate 作用域带 prefix.name）
  std::string fir_name;   // 清洗后标识符（顶层端口严格保留原名）
  uint32_t width;
  bool is_signed;
  int32_t left, right;    // 声明区间，支持升序/降序及负下界
  bool is_port = false;
  enum class Dir { None, Input, Output } port_dir = Dir::None;
  bool is_reg = false;
  bool is_clock = false;
  int32_t lo_idx() const { return std::min(left, right); }
  int32_t hi_idx() const { return std::max(left, right); }
};

struct MemInfo {
  std::string name;
  std::string fir_name;
  uint32_t elem_width;
  bool elem_signed;
  uint32_t depth;
  int32_t lo_idx;         // 数组索引下界（用于 0 基准平移）
  int32_t elem_lo_idx;    // 元素位域下界
  uint32_t addr_width() const; // max(1, ceil(log2(depth)))
};

struct Val {
  std::string expr;       // C++ 直建 GSIM 时替换为 ENode*
  uint32_t width;
  bool is_signed = false;
};

struct MemWriteTxn {
  Val en;
  Val addr_val;
  std::string addr_key;   // 同拍写地址唯一性判重键
  Val mask;               // 逐位写使能掩码（W 位）
  Val data;               // 新写入字（W 位）
  std::optional<uint64_t> static_mask_int; // 常量掩码快速路径
  bool full_when_en;      // mask 是否覆盖全字宽
};

struct LhsTarget {
  enum class Kind { SigSlice, SigDyn, LocalSlice, LocalDyn } kind;
  std::string key;
  const slang::ast::Symbol* sym;
  int32_t hi = 0, lo = 0; // 0 基准闭区间
  uint32_t width = 1;
  std::optional<slang::ast::RangeSelectionKind> sel_kind;
  const slang::ast::Expression* idx_expr = nullptr;
  uint32_t slice_width = 1;
};

struct SliceAssign {
  std::string sig;
  int32_t hi, lo;         // 0 基准闭区间
  const slang::ast::Expression* rhs_ast;
  std::optional<Val> lowered_val;
  std::vector<std::tuple<std::string, int32_t, int32_t>> deps;
  // 捕获 ("node" | "mport", name, stmt) 直到 SCC 拓扑排序后按序发射
  std::vector<std::tuple<std::string, std::string, std::string>> aux_stmts;
  std::optional<std::pair<int32_t, int32_t>> rhs_slice; // 拼接 LHS 切片范围
};

struct RegResetSpec {
  enum class Kind { None, SyncHigh, SyncLow, Async } kind = Kind::None;
  std::optional<std::string> rst_sig;
  bool rst_active_high = true;
  std::optional<Val> cond_val;
  std::vector<const slang::ast::Statement*> rst_stmts;
  std::vector<const slang::ast::Statement*> norm_stmts;
  std::unordered_map<std::string, Val> init_vals;
};

struct ChildInstRecord {
  const slang::ast::InstanceSymbol* inst_sym;
  std::string fir_inst, fir_mod;
  ModuleEmitter* child;
  std::vector<std::tuple<std::string, slang::ast::ArgumentDirection,
                         const slang::ast::Expression*>> port_conns;
};
```

全局上限常量：`MAX_FOR_UNROLL = 1024`、`MAX_FUNC_DEPTH = 32`。

---

## §2 核心遍历函数签名

### 2.1 层次调度器 `DesignEmitter`
```cpp
class DesignEmitter {
  static ParamSig param_signature(const slang::ast::InstanceSymbol& inst);
  std::string choose_mod_name(const slang::ast::InstanceSymbol& inst, bool is_top);
  ModuleEmitter& build_module(const slang::ast::InstanceSymbol& inst, bool is_top = false);
  std::string emit_circuit(); // C++ 版可直接按 emitted_order 建 GSIM Graph
};
```

### 2.2 单模块降级器 `ModuleEmitter`
```cpp
// 符号收集与门禁（全部使用显式工作栈防深层 AST 爆栈）
void collect_symbols(); // 递归 visit_scope：跳过未实例化 generate 块，登记 sym_to_key 与 subroutines
void check_expr_4state(const slang::ast::Expression& expr); // 显式栈
void check_stmt_4state(const slang::ast::Statement& stmt);  // 显式栈
void collect_assigned_vars(const slang::ast::Statement& stmt,
                           std::vector<Frame>& stack,
                           /* out */ std::unordered_set<std::string>& sigs,
                           /* out */ std::unordered_set<std::string>& mems);
void check_comb_latches(const slang::ast::Statement& stmt); // 位掩码粒度 must_bits

// 编译期求值与静态展开
std::optional<int64_t> try_eval_const_int(const slang::ast::Expression& expr,
                                          const LoopEnv* loop_env = nullptr,
                                          std::optional<int64_t> lval_int = std::nullopt);
std::pair<std::vector<LoopEnv>, LoopEnv> unroll_for_loop(const slang::ast::ForLoopStatement& stmt,
                                                         const LoopEnv* outer_env,
                                                         /* out */ SymSet& ind_syms);
bool is_statically_dead_stmt(const slang::ast::Statement& stmt);

// 位坐标、动态片选与左值展开
static int32_t norm_bit(int32_t left, int32_t right, int32_t idx);
static std::pair<int32_t, int32_t> norm_range(int32_t left, int32_t right,
                                              slang::ast::RangeSelectionKind sk,
                                              int32_t lv, int32_t rv);
std::vector<LhsTarget> parse_lhs_targets(const slang::ast::Expression& expr,
                                         const LoopEnv* loop_env,
                                         const SymSet* local_syms);
Val dyn_extract(Val bv, int32_t left, int32_t right, RangeSelectionKind sk,
                uint32_t width_w, Val idx_v, bool emit_mports);
Val splice_dynamic(Val cur, int32_t left, int32_t right, RangeSelectionKind sk,
                   uint32_t width_w, Val idx_v, Val rhs);

// 纯函数内联与表达式降级
SymSet check_subr_pure(const slang::ast::SubroutineSymbol& subr);
Val inline_function(const slang::ast::SubroutineSymbol& subr,
                    const std::vector<Val>& arg_vals,
                    const std::vector<std::optional<int64_t>>& arg_consts,
                    ReadFn read_fn, DepSet& deps, bool emit_mports, uint32_t fn_depth);
Val lower_expr(const slang::ast::Expression& expr, ReadFn read_fn, DepSet& deps,
               bool emit_mports, const LoopEnv* loop_env, const LocalEnv* local_env,
               std::optional<Val> lval_val, uint32_t fn_depth);
Val lower_assoc_chain(const slang::ast::Expression& expr, BinaryOperator op,
                      uint32_t tw, bool ts, /* ... */); // 平衡二叉树归约防深层递归

// 组合 SCC 与时序/存储发射
void lower_comb_block(const slang::ast::ProceduralBlockSymbol& blk);
void emit_combinational_dag(); // 原子位片分割 + Tarjan SCC 拓扑排序 + 占位符展开
void lower_seq_mem_stmts(const std::vector<const Statement*>& stmts, ...);
void merge_mem_txns(MemWriteTxn& dst, const MemWriteTxn& src, ...); // 单写口校验 + RMW 合并
void lower_seq_reg_env(const std::vector<const Statement*>& stmts, ...); // 局部片选/循环寄存器合并写
void analyze_and_generate(); // 统一主入口
```

---

## §3 不变量断言与 10 项门禁

### 3.1 必须保持的内部不变量
1. **无递归爆栈**：`check_expr_4state`、`check_stmt_4state`、`collect_assigned_vars` 使用显式堆栈；同构结合律长链（`LogicalOr`/`LogicalAnd`/`BinaryOr`/`BinaryAnd`/`BinaryXor`/`Add`）使用平衡二叉树归约并切分 `_chain` node。
2. **依赖探测零膨胀**：`emit_mports == false` 时，`inline_function` 内的 `maybe_node` **必须**截断为占位符 `Val("@@fn_probe@@", w, s)`，避免多分支函数指数级展开；最终发射 FIRRTL/Graph 中不得残留任何 `@@...@@` 占位符。
3. **无前向引用 / 伪组合环**：所有 `SliceAssign` 均先在原子区间粒度上经 Tarjan SCC 排序，再按拓扑顺序发射 `aux_stmts` 与组合 `node`，确保 GSIM 两次 `detectLoop()` 均报 `NO Loop!`。
4. **标识符唯一与顶层保真**：顶层模块端口名禁止加前缀或改写；其余标识符经 `sanitize_ident` 对齐 FIRRTL 保留字集并经 `used` 集合去重；子作用域符号经 `sym_to_key` 按 `Symbol*` 身份映射。
5. **位宽与 `pattern1` 对齐**：`add`/`sub` 结果统一 `tail(..., 1)` 回收；`dshl` 仅在 `base_const == 1` 且 `sh_u.width <= 12` 且 `(1 << sh_u.width) <= tw` 时发射纯 `dshl(UInt<1>(1), sh_node)`，以对齐 GSIM `checkPattern1`。
6. **单次连接语义**：`Variable.initializer` 延迟到 Pass 4 判定——无驱动者降为常量组合驱动；被驱动者仅允许常量 `0`。

### 3.2 Fail-Fast 错误标签与 10 项门禁契约
| 错误标签 | 拦截场景（对应 `tests/l_neg/`） |
|---|---|
| `LATCH_ERROR` | 组合块任一信号存在未覆盖路径（`neg_latch`） |
| `COMB_LOOP_ERROR` | 原子位片粒度 Tarjan SCC 存在自环或 size > 1 环（`neg_comb_loop`） |
| `INOUT_ERROR` | `ArgumentDirection::InOut` 双向端口（`neg_inout`） |
| `FOUR_STATE_ERROR` | `'x`/`'z` 字面量、`casex`/`casez`、`===`/`!==`、4 态常量（`neg_xz`） |
| `BLACKBOX_ERROR` | 未知模块、`UninstantiatedDefSymbol`、有输出但无内部驱动的空模块（`neg_blackbox`, `neg_nested_blackbox`） |
| `MULTI_CLK_ERROR` | 多时钟域（含子模块）、`negedge`/`edge`、时钟非顶层 `input` 端口、多事件非异步复位敏感表（`neg_multi_clk`, `neg_negedge_clk`, `neg_sub_multi_clk`） |
| `MULTI_WRITE_MEM_ERROR` | 同一 `cmem` 同拍存在多个不同写地址，或被多个过程块写入（`neg_multi_write_mem`） |
| `MULTI_DRIVER_ERROR` | 组合/连续赋值同一位片被多次驱动或存在 0 驱动切片 |
| `INITIAL_BLOCK` | 含可执行逻辑的非死分支 `initial` 块 |
| `UNSUPPORTED_ERROR` | 跨模块层次引用、`task`、非纯函数、非 `In` 函数形参、动态 `RangeSelect` 越界语法、非 0 已驱动 `Variable.initializer` 等 |

---

## §4 复位与存储契约

为兼容上游 GSIM（`master-2026-12-23-721428c`，详证见 [GSIM_UPSTREAM_BUGS.md](file:///home/antigravity/gsim-verilog/GSIM_UPSTREAM_BUGS.md)）：

1. **异步复位（Bug #2 & #3）**：禁止发射 `AsyncReset` 类型与原生异步 `regreset`；统一降级为 `reg q_reg : UInt<W>, clk` + `node q_eff = mux(__arst_active, init, q_reg)` + `when __arst_active : connect q_reg, init else : ...`，全部读路径读 `q_eff`。
2. **同步高有效复位（语义 #5）**：顶层 `input rst` 不直连 `regreset`，统一用普通 `reg` + `when rst : connect q_reg, init else : ...`，避免 `resetAll()` 早于 `subStep0()` 提前 1 拍生效。
3. **同步低有效复位（语义 #5）**：派生 `wire __rst_hi : UInt<1>` + `connect __rst_hi, eq(rst_n, UInt<1>(0))` 接 `regreset` 并保留 `when __rst_hi` 保护，既触发 `subReset0()` 统一复位优化又保持逐拍 0 误差。
4. **存储器（边界 #4 + L3b 契约）**：
   - 一律发射 CHIRRTL `cmem` + `read mport` + `write mport`，禁止旧式 `mem` 与 `smem`；组合读直连 `read mport`，寄存读接显式 `reg` 利用 GSIM 原生“先读后写”保证 read-first。
   - **所有 `write mport` 连接必须位于 `when en :` 分支内**（无条件写包 `when UInt<1>(1) :`），确保 `AST2Graph::whenConnect` 包装 `OP_WRITE_MEM`。
   - **单写口字节使能 RMW**：同一 `cmem` 同拍多条部分位片写（如 `mem[addr][hi:lo] <= data`）在 `addr_key` 一致时合并为单个 `MemWriteTxn`，按 `read mport __rmw_old` → 掩码拼装 `((old & ~mask) | (data & mask))` → 单个 `write mport` 发射；若同拍地址不同或跨块写则报 `MULTI_WRITE_MEM_ERROR`。
   - **C++ 驱动侧契约（Bug #1）**：上游 `cppEmitter.cpp:1330,1333` `memset` 少乘 `sizeof(uint32_t)`；所有测试驱动与未来 C++ 运行时包装器应确保 DUT 在 BSS 或零初始化堆上分配（如 `static S<Top> dut;` 或 `new S<Top>()`），并遵守内存先写后读约定。

---

## §5 现代 SV 与多过程块扩展（M1–M4 对齐要点）

在后续将前端迁移至原生 C++ `slang` 时，需同步对齐以下新增数据结构与契约：

| 机制 / 结构 | Python 原型参考 | C++ `slang` 迁移要点 |
|---|---|---|
| `ScalarArrayInfo` | 非压缩小数组与数组端口扁平化描述（`dims`, `elem_width`, `elem_keys`） | 使用 `std::vector<std::pair<int32_t, int32_t>> dims` 与 `elem_keys`，端口统一展开为 `<name>__e<i>`；无同步写小数组（`<= 256`）标量化，仅同步写且合规数组保留 `cmem`。 |
| `PackedPath` | `struct packed` / 嵌套 packed 字段与数组路径解析 | 基于 `slang::ast::Type::getCanonicalType()`（对应 `_canon_type`）统一解包 `TypeAliasType`，利用 `FieldSymbol::bitOffset` 计算静态位段偏移，支持读写两侧复用。 |
| `split_reg_slices` | `dict[reg -> [(hi, lo, sub_key, blk_idx)]]` + `split_reg_blk_keys` + `RegResetSpec::slice_inits` | 多 `always_ff` 驱动同一寄存器时用位掩码校验互斥性（重叠报 `MULTI_DRIVER_ERROR`，动态报 `UNSUPPORTED_ERROR`），按区间拆分子寄存器 `<r>__bs<hi>_<lo>`；接入 `lower_seq_stmts`、`find_partial_or_loop_regs`、`lower_seq_reg_env` 三个入口，最后按 MSB→LSB `cat(...)` 重建 `reg_effective[r]`。 |
| `--x-assign={error,0}` | CLI 参数透传至 `ModuleEmitter::x_assign` | 默认严格 `"error"`；`"0"` 仅允许普通场景 `x` 折叠为 `0`；`z`/`?`/`===`/`!==`/`casex`/`casez` 及 `inside` 集合内 `x` 仍保持严格 `FOUR_STATE_ERROR`。 |
| `UNDRIVEN_SIGNAL_ERROR` | `fir_ref` + `make_read_expr` 读时检查 | 对被引用但不在 `driven_keys`（含输入端口、reg、comb、const）中的信号 Fail-Fast 退出，避免触发 GSIM `isAggr` 断言。 |
| `_const_sigs` 折叠 | 常量信号表供 `try_eval_const_int` 与 `check_stmt_4state` 死分支剪枝 | 利用 `slang::SVInt` 做局部常量传播，剪除 `if (0)` / `if (Param == ...)` 死分支中的 `casex`/`casez` 等非综合语句（不削弱可达路径门禁）。 |
| `UnbasedUnsizedIntegerLiteral` | `_unbased_lit_is_ones(svint, strict_x)` | 严格使用 `SVInt::hasUnknown()`、`countZs()`、`countOnes()` 判定 `'0`/`'1`/`'x`/`'z`，**严禁**对格式化字符串做 `"1" in str` 类子串判定。 |

