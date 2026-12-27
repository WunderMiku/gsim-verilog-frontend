#include <cstdint>
#include <cstdio>
#include <random>

#include "RegFile.h"
#include "VRegFile.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SRegFile dut;
  VRegFile ref(&ctx);
  std::mt19937 rng(0x89abcdefu);

  int cycles = 0;
  auto tick = [&](uint8_t we, uint8_t waddr, uint32_t wdata,
                  uint8_t re1, uint8_t raddr1, uint8_t re2, uint8_t raddr2) {
    dut.set_we(we);
    dut.set_waddr(waddr);
    dut.set_wdata(wdata);
    dut.set_re1(re1);
    dut.set_raddr1(raddr1);
    dut.set_re2(re2);
    dut.set_raddr2(raddr2);

    ref.we = we;
    ref.waddr = waddr;
    ref.wdata = wdata;
    ref.re1 = re1;
    ref.raddr1 = raddr1;
    ref.re2 = re2;
    ref.raddr2 = raddr2;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rdata1() != ref.rdata1 || dut.get_rdata2() != ref.rdata2) {
      std::fprintf(stderr,
                   "[RegFile] MISMATCH c=%d we=%u wa=%u wd=0x%x re1=%u ra1=%u re2=%u ra2=%u "
                   "rd1=(0x%x,0x%x) rd2=(0x%x,0x%x)\n",
                   cycles, we, waddr, wdata, re1, raddr1, re2, raddr2,
                   (unsigned)dut.get_rdata1(), (unsigned)ref.rdata1,
                   (unsigned)dut.get_rdata2(), (unsigned)ref.rdata2);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  // Pre-seed registers 0..15 (including verifying r0 stays 0)
  for (int i = 0; i < 16; ++i) {
    if (!tick(1, i, 0x11110000u + i * 0x101u, 0, 0, 0, 0)) return 1;
  }
  // Same-cycle same-address read/write corner test (read-first combinational read)
  for (int i = 1; i < 16; ++i) {
    if (!tick(1, i, 0xCAFE0000u + i, 1, i, 1, i)) return 1;
    if (!tick(0, 0, 0, 1, i, 0, i)) return 1;
  }
  // 1000 randomized cycles with frequent same-address collisions
  for (int i = 0; i < 1000; ++i) {
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t wa = static_cast<uint8_t>(rng() & 0xf);
    uint32_t wd = rng();
    uint8_t re1 = static_cast<uint8_t>((rng() % 5) != 0);
    uint8_t ra1 = (i % 4 == 0) ? wa : static_cast<uint8_t>(rng() & 0xf);
    uint8_t re2 = static_cast<uint8_t>((rng() % 5) != 0);
    uint8_t ra2 = (i % 7 == 0) ? wa : static_cast<uint8_t>(rng() & 0xf);
    if (!tick(we, wa, wd, re1, ra1, re2, ra2)) return 1;
  }

  std::printf("RegFile difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
