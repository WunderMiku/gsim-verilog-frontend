#include <cstdint>
#include <cstdio>
#include <random>

#include "SameAddrRw.h"
#include "VSameAddrRw.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SSameAddrRw dut;
  VSameAddrRw ref(&ctx);
  std::mt19937 rng(0xdeadbeefu);

  int cycles = 0;
  auto tick = [&](uint8_t we, uint8_t re, uint8_t wa, uint8_t ra, uint32_t wd) {
    dut.set_we(we);
    dut.set_re(re);
    dut.set_wa(wa);
    dut.set_ra(ra);
    dut.set_wd(wd);

    ref.we = we;
    ref.re = re;
    ref.wa = wa;
    ref.ra = ra;
    ref.wd = wd;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rd_old() != ref.rd_old || dut.get_rd_fwd() != ref.rd_fwd) {
      std::fprintf(stderr,
                   "[SameAddrRw] MISMATCH c=%d we=%u re=%u wa=%u ra=%u wd=0x%x "
                   "gsim=(0x%x,0x%x) ref=(0x%x,0x%x)\n",
                   cycles, we, re, wa, ra, wd,
                   (unsigned)dut.get_rd_old(), (unsigned)dut.get_rd_fwd(),
                   (unsigned)ref.rd_old, (unsigned)ref.rd_fwd);
      return false;
    }
    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 32; ++i)
    if (!tick(1, 0, i, 0, 0x10000000u + i * 0x123u)) return 1;
  for (int i = 0; i < 32; ++i) {
    // Explicit same-address read-first vs write-first check, then re=0 hold
    if (!tick(1, 1, i, i, 0x20000000u + i * 0x456u)) return 1;
    if (!tick(0, 0, 0, i ^ 3, 0xffffffffu)) return 1;
    if (!tick(0, 1, 0, i, 0)) return 1;
  }

  for (int i = 0; i < 1000; ++i) {
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t re = static_cast<uint8_t>(rng() & 1);
    uint8_t wa = static_cast<uint8_t>(rng() & 0x1f);
    uint8_t ra = (i % 3 == 0) ? wa : static_cast<uint8_t>(rng() & 0x1f);
    uint32_t wd = rng();
    if (!tick(we, re, wa, ra, wd)) return 1;
  }

  std::printf("SameAddrRw difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
