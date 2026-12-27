#include <cstdint>
#include <cstdio>
#include <random>

#include "RegFile3R1W.h"
#include "VRegFile3R1W.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SRegFile3R1W dut;
  VRegFile3R1W ref(&ctx);
  std::mt19937 rng(0x55aa33ccu);

  int cycles = 0;
  auto tick = [&](uint8_t we, uint8_t wa, uint32_t wd,
                  uint8_t ra0, uint8_t ra1, uint8_t ra2) {
    dut.set_we(we);
    dut.set_waddr(wa);
    dut.set_wdata(wd);
    dut.set_raddr0(ra0);
    dut.set_raddr1(ra1);
    dut.set_raddr2(ra2);

    ref.we = we;
    ref.waddr = wa;
    ref.wdata = wd;
    ref.raddr0 = ra0;
    ref.raddr1 = ra1;
    ref.raddr2 = ra2;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rdata0() != ref.rdata0 ||
        dut.get_rdata1() != ref.rdata1 ||
        dut.get_rdata2() != ref.rdata2) {
      std::fprintf(stderr,
                   "[RegFile3R1W] MISMATCH c=%d we=%u wa=%u wd=0x%x ra=%u,%u,%u "
                   "gsim=(0x%x,0x%x,0x%x) ref=(0x%x,0x%x,0x%x)\n",
                   cycles, we, wa, wd, ra0, ra1, ra2,
                   (unsigned)dut.get_rdata0(), (unsigned)dut.get_rdata1(), (unsigned)dut.get_rdata2(),
                   (unsigned)ref.rdata0, (unsigned)ref.rdata1, (unsigned)ref.rdata2);
      return false;
    }
    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 16; ++i)
    if (!tick(1, i, 0xcafe0000u + i * 0x101u, 0, 0, 0)) return 1;
  for (int i = 0; i < 16; ++i)
    if (!tick(0, 0, 0, i, (i + 1) & 0xf, (i + 2) & 0xf)) return 1;

  for (int i = 0; i < 1000; ++i) {
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t wa = static_cast<uint8_t>(rng() & 0xf);
    uint32_t wd = rng();
    uint8_t ra0 = (i % 5 == 0) ? wa : static_cast<uint8_t>(rng() & 0xf);
    uint8_t ra1 = (i % 6 == 0) ? wa : static_cast<uint8_t>(rng() & 0xf);
    uint8_t ra2 = (i % 7 == 0) ? 0  : static_cast<uint8_t>(rng() & 0xf);
    if (!tick(we, wa, wd, ra0, ra1, ra2)) return 1;
  }

  std::printf("RegFile3R1W difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
