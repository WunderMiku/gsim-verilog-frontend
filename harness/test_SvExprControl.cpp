#include <cstdint>
#include <cstdio>
#include <random>

#include "SvExprControl.h"
#include "VSvExprControl.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  static SSvExprControl dut;
  VSvExprControl ref(&ctx);
  std::mt19937 rng(0x521b0202u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t din, uint8_t sel, uint8_t div_in) {
    dut.set_rst_n(rst_n);
    dut.set_din(din);
    dut.set_sel(sel);
    dut.set_div_in(div_in);

    ref.rst_n = rst_n;
    ref.din = din;
    ref.sel = sel;
    ref.div_in = div_in;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_in_hit() != ref.in_hit || dut.get_cat_code() != ref.cat_code ||
        dut.get_pow_out() != ref.pow_out || dut.get_div_out() != ref.div_out ||
        dut.get_rem_out() != ref.rem_out || dut.get_lanes_out() != ref.lanes_out) {
      std::fprintf(stderr,
                   "[SvExprControl] MISMATCH c=%d rst_n=%u din=0x%02x sel=%u div_in=%u "
                   "gsim=(hit=%u,cat=%u,pow=%u,div=%u,rem=%u,lanes=0x%08x) "
                   "ref=(hit=%u,cat=%u,pow=%u,div=%u,rem=%u,lanes=0x%08x)\n",
                   cycles, rst_n, din, sel, div_in,
                   (unsigned)dut.get_in_hit(), (unsigned)dut.get_cat_code(),
                   (unsigned)dut.get_pow_out(), (unsigned)dut.get_div_out(),
                   (unsigned)dut.get_rem_out(), (unsigned)dut.get_lanes_out(),
                   (unsigned)ref.in_hit, (unsigned)ref.cat_code,
                   (unsigned)ref.pow_out, (unsigned)ref.div_out,
                   (unsigned)ref.rem_out, (unsigned)ref.lanes_out);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0x00, 0, 1)) return 1;
  // Hit edge cases for inside, case inside, div_in==0 guard, sel==7
  if (!tick(1, 0x00, 0, 0)) return 1;
  if (!tick(1, 0x10, 3, 5)) return 1;
  if (!tick(1, 0x1F, 7, 15)) return 1;
  if (!tick(1, 0x80, 2, 7)) return 1;
  if (!tick(1, 0xA5, 4, 3)) return 1;
  if (!tick(1, 0xFF, 6, 9)) return 1;

  for (int i = 0; i < 2000; ++i) {
    uint8_t rst_n = (i % 347 == 120) ? 0 : 1;
    uint8_t din = static_cast<uint8_t>(rng() & 0xffu);
    uint8_t sel = static_cast<uint8_t>(rng() & 0x7u);
    uint8_t div_in = static_cast<uint8_t>(rng() & 0xfu);
    if (!tick(rst_n, din, sel, div_in)) return 1;
  }

  std::printf("SvExprControl difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
