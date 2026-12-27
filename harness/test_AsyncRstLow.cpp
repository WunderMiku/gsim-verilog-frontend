#include <cstdint>
#include <cstdio>
#include <random>

#include "AsyncRstLow.h"
#include "VAsyncRstLow.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SAsyncRstLow dut;
  VAsyncRstLow ref(&ctx);
  std::mt19937 rng(0x56789abcu);

  int cycles = 0;
  auto tick = [&](uint8_t arst_n, uint8_t en, uint8_t d) {
    dut.set_arst_n(arst_n);
    dut.set_en(en);
    dut.set_d(d);

    ref.arst_n = arst_n;
    ref.en = en;
    ref.d = d;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_q() != ref.q) {
      std::fprintf(stderr,
                   "[AsyncRstLow] MISMATCH c=%d arst_n=%u en=%u d=0x%x gsim=0x%x ref=0x%x\n",
                   cycles, arst_n, en, d, (unsigned)dut.get_q(), (unsigned)ref.q);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  // Verilator defaults arst_n to 0 at startup; drive high first so c=0 creates a real 1->0 negedge.
  ref.arst_n = 1;
  ref.en = 0;
  ref.d = 0;
  ref.clk = 0;
  ref.eval();

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 1, 0xaa)) return 1;

  for (int i = 0; i < 500; ++i) {
    uint8_t arst_n = 1;
    uint8_t en = static_cast<uint8_t>(rng() & 1);
    uint8_t d = static_cast<uint8_t>(rng() & 0xff);
    // Mid-run async reset pulses: verify immediate same-cycle reset to 0x5A!
    if (i == 100 || i == 250 || i == 400 || i == 401) {
      arst_n = 0;
      en = 1;
      d = 0xfe;
    }
    if (!tick(arst_n, en, d)) return 1;
  }

  std::printf("AsyncRstLow difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
