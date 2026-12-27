#include <cstdint>
#include <cstdio>
#include <random>

#include "BitOps.h"
#include "VBitOps.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SBitOps dut;
  VBitOps ref(&ctx);
  std::mt19937 rng(0x23456789u);

  int cycles = 0;
  for (int i = 0; i < 1000; ++i) {
    uint16_t x = static_cast<uint16_t>(rng());
    uint8_t y = static_cast<uint8_t>(rng());
    uint8_t z = static_cast<uint8_t>(rng() & 0xf);
    uint8_t sel = static_cast<uint8_t>(rng() & 1);
    if (i == 0) { x = 0; y = 0; z = 0; sel = 0; }
    if (i == 1) { x = 0xffff; y = 0xff; z = 0xf; sel = 1; }

    dut.set_x(x);
    dut.set_y(y);
    dut.set_z(z);
    dut.set_sel(sel);
    dut.step();

    ref.x = x;
    ref.y = y;
    ref.z = z;
    ref.sel = sel;
    ref.eval();

    if (dut.get_packed_out() != ref.packed_out ||
        dut.get_hi_out() != ref.hi_out ||
        dut.get_lo_out() != ref.lo_out ||
        dut.get_rep_out() != ref.rep_out) {
      std::fprintf(stderr,
                   "[BitOps] MISMATCH c=%d x=0x%x y=0x%x z=0x%x sel=%u "
                   "packed=(%x,%x) hi=(%x,%x) lo=(%x,%x) rep=(%x,%x)\n",
                   cycles, x, y, z, sel,
                   (unsigned)dut.get_packed_out(), (unsigned)ref.packed_out,
                   (unsigned)dut.get_hi_out(), (unsigned)ref.hi_out,
                   (unsigned)dut.get_lo_out(), (unsigned)ref.lo_out,
                   (unsigned)dut.get_rep_out(), (unsigned)ref.rep_out);
      return 1;
    }
    ++cycles;
  }

  std::printf("BitOps difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
