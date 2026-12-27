#include <cstdint>
#include <cstdio>
#include <random>

#include "HierParam.h"
#include "VHierParam.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SHierParam dut;
  VHierParam ref(&ctx);
  std::mt19937 rng(0x789abcdeu);

  int cycles = 0;
  auto tick = [&](uint8_t rst, uint8_t a8, uint8_t b8, uint16_t a16, uint8_t sel) {
    dut.set_rst(rst);
    dut.set_a8(a8);
    dut.set_b8(b8);
    dut.set_a16(a16);
    dut.set_sel(sel);

    ref.rst = rst;
    ref.a8 = a8;
    ref.b8 = b8;
    ref.a16 = a16;
    ref.sel = sel;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_out8() != ref.out8 || dut.get_out16() != ref.out16) {
      std::fprintf(stderr,
                   "[HierParam] MISMATCH c=%d rst=%u sel=%u a8=0x%x b8=0x%x a16=0x%x "
                   "out8=(0x%x,0x%x) out16=(0x%x,0x%x)\n",
                   cycles, rst, sel, a8, b8, a16,
                   (unsigned)dut.get_out8(), (unsigned)ref.out8,
                   (unsigned)dut.get_out16(), (unsigned)ref.out16);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(1, 0, 0, 0, 0)) return 1;

  for (int i = 0; i < 1000; ++i) {
    uint8_t rst = (i == 300 || i == 301 || i == 750) ? 1 : 0;
    uint8_t a8 = static_cast<uint8_t>(rng() & 0xff);
    uint8_t b8 = static_cast<uint8_t>(rng() & 0xff);
    uint16_t a16 = static_cast<uint16_t>(rng() & 0xffff);
    uint8_t sel = static_cast<uint8_t>(rng() & 1);
    if (!tick(rst, a8, b8, a16, sel)) return 1;
  }

  std::printf("HierParam difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
