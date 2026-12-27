#include <cstdint>
#include <cstdio>
#include <random>

#include "SvTypesStructEnum.h"
#include "VSvTypesStructEnum.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SSvTypesStructEnum dut;
  VSvTypesStructEnum ref(&ctx);
  std::mt19937 rng(0x511a0101u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t en, uint8_t idx, uint8_t op_sel, uint8_t din) {
    dut.set_rst_n(rst_n);
    dut.set_en(en);
    dut.set_idx(idx);
    dut.set_op_sel(op_sel);
    dut.set_din(din);

    ref.rst_n = rst_n;
    ref.en = en;
    ref.idx = idx;
    ref.op_sel = op_sel;
    ref.din = din;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_out_byte() != ref.out_byte || dut.get_out_vec() != ref.out_vec ||
        dut.get_out_state() != ref.out_state || dut.get_out_valid() != ref.out_valid) {
      std::fprintf(stderr,
                   "[SvTypesStructEnum] MISMATCH c=%d rst_n=%u en=%u idx=%u op=%u din=0x%02x "
                   "gsim=(b=0x%02x,v=0x%08x,s=%u,ok=%u) ref=(b=0x%02x,v=0x%08x,s=%u,ok=%u)\n",
                   cycles, rst_n, en, idx, op_sel, din,
                   (unsigned)dut.get_out_byte(), (unsigned)dut.get_out_vec(),
                   (unsigned)dut.get_out_state(), (unsigned)dut.get_out_valid(),
                   (unsigned)ref.out_byte, (unsigned)ref.out_vec,
                   (unsigned)ref.out_state, (unsigned)ref.out_valid);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, 0, 0, 0)) return 1;
  // Hit replicated pattern '{4{din}}
  if (!tick(1, 0, 2, 0, 0x3c)) return 1;
  if (!tick(1, 1, 0, 1, 0x1e)) return 1;
  if (!tick(1, 1, 3, 2, 0xf9)) return 1;

  for (int i = 0; i < 2000; ++i) {
    uint8_t rst_n = (i % 331 == 100) ? 0 : 1;
    uint8_t en = static_cast<uint8_t>(rng() & 1);
    uint8_t idx = static_cast<uint8_t>(rng() & 3);
    uint8_t op_sel = static_cast<uint8_t>(rng() & 3);
    uint8_t din = static_cast<uint8_t>(rng() & 0xffu);
    if (!tick(rst_n, en, idx, op_sel, din)) return 1;
  }

  std::printf("SvTypesStructEnum difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
