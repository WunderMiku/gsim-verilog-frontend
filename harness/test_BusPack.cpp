#include <cstdint>
#include <cstdio>
#include <random>

#include "BusPack.h"
#include "VBusPack.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SBusPack dut;
  VBusPack ref(&ctx);
  std::mt19937 rng(0x6789abcd);

  int cycles = 0;
  for (int i = 0; i < 500; ++i) {
    uint8_t in_lo = static_cast<uint8_t>(rng() & 0xf);
    uint8_t in_mid = static_cast<uint8_t>(rng() & 0xf);
    uint8_t in_hi = static_cast<uint8_t>(rng() & 0xff);
    if (i == 0) { in_lo = 0; in_mid = 0; in_hi = 0; }
    if (i == 1) { in_lo = 0xf; in_mid = 0xf; in_hi = 0xff; }

    dut.set_in_lo(in_lo);
    dut.set_in_mid(in_mid);
    dut.set_in_hi(in_hi);
    dut.step();

    ref.in_lo = in_lo;
    ref.in_mid = in_mid;
    ref.in_hi = in_hi;
    ref.eval();

    if (dut.get_bus_out() != ref.bus_out || dut.get_bus_alias() != ref.bus_alias) {
      std::fprintf(stderr,
                   "[BusPack] MISMATCH c=%d lo=%x mid=%x hi=%x bus_out=(0x%x,0x%x) alias=(0x%x,0x%x)\n",
                   cycles, in_lo, in_mid, in_hi,
                   (unsigned)dut.get_bus_out(), (unsigned)ref.bus_out,
                   (unsigned)dut.get_bus_alias(), (unsigned)ref.bus_alias);
      return 1;
    }
    ++cycles;
  }

  std::printf("BusPack difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
