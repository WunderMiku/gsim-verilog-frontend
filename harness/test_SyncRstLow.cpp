#include <cstdint>
#include <cstdio>
#include <random>

#include "SyncRstLow.h"
#include "VSyncRstLow.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SSyncRstLow dut;
  VSyncRstLow ref(&ctx);
  std::mt19937 rng(0x456789abu);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t en, uint8_t d) {
    dut.set_rst_n(rst_n);
    dut.set_en(en);
    dut.set_d(d);

    ref.rst_n = rst_n;
    ref.en = en;
    ref.d = d;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_q() != ref.q) {
      std::fprintf(stderr,
                   "[SyncRstLow] MISMATCH c=%d rst_n=%u en=%u d=0x%x gsim=0x%x ref=0x%x\n",
                   cycles, rst_n, en, d, (unsigned)dut.get_q(), (unsigned)ref.q);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  // Active-low reset with en=1 fighting reset!
  for (int i = 0; i < 4; ++i)
    if (!tick(0, 1, 0x33)) return 1;

  for (int i = 0; i < 500; ++i) {
    uint8_t rst_n = 1;
    uint8_t en = static_cast<uint8_t>(rng() & 1);
    uint8_t d = static_cast<uint8_t>(rng() & 0xff);
    if (i == 150) { rst_n = 0; en = 1; d = 0x77; }
    if (i == 151) { rst_n = 0; en = 0; d = 0x11; }
    if (i == 350) { rst_n = 0; en = 1; d = 0xee; }
    if (!tick(rst_n, en, d)) return 1;
  }

  std::printf("SyncRstLow difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
