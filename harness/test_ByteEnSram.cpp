#include <cstdint>
#include <cstdio>
#include <random>

#include "ByteEnSram.h"
#include "VByteEnSram.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SByteEnSram dut;
  VByteEnSram ref(&ctx);
  std::mt19937 rng(0x13572468u);

  int cycles = 0;
  auto tick = [&](uint8_t rst, uint8_t we, uint8_t be, uint8_t wa, uint32_t wd, uint8_t re, uint8_t ra) {
    dut.set_rst(rst);
    dut.set_we(we);
    dut.set_be(be);
    dut.set_waddr(wa);
    dut.set_wdata(wd);
    dut.set_re(re);
    dut.set_raddr(ra);

    ref.rst = rst;
    ref.we = we;
    ref.be = be;
    ref.waddr = wa;
    ref.wdata = wd;
    ref.re = re;
    ref.raddr = ra;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rdata() != ref.rdata) {
      std::fprintf(stderr,
                   "[ByteEnSram] MISMATCH c=%d rst=%u we=%u be=0x%x wa=%u wd=0x%x re=%u ra=%u gsim=0x%x ref=0x%x\n",
                   cycles, rst, we, be, wa, wd, re, ra,
                   (unsigned)dut.get_rdata(), (unsigned)ref.rdata);
      return false;
    }
    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 3; ++i)
    if (!tick(1, 0, 0, 0, 0, 0, 0)) return 1;

  // Initialize every entry with full byte-enable
  for (int i = 0; i < 16; ++i)
    if (!tick(0, 1, 0xf, i, 0x11223344u ^ (i * 0x0507090bu), 0, 0)) return 1;

  // Exercise all 16 byte-enable masks + same-address read-first
  for (int m = 0; m < 16; ++m) {
    uint8_t a = static_cast<uint8_t>(m);
    if (!tick(0, 1, m, a, 0xaabbccddu + m * 0x01020304u, 1, a)) return 1;
    if (!tick(0, 0, 0, 0, 0, 1, a)) return 1;
  }

  for (int i = 0; i < 1000; ++i) {
    uint8_t rst = (i == 333 || i == 777) ? 1 : 0;
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t be = static_cast<uint8_t>(rng() & 0xf);
    uint8_t wa = static_cast<uint8_t>(rng() & 0xf);
    uint32_t wd = rng();
    uint8_t re = static_cast<uint8_t>(rng() & 1);
    uint8_t ra = (i % 5 == 0) ? wa : static_cast<uint8_t>(rng() & 0xf);
    if (!tick(rst, we, be, wa, wd, re, ra)) return 1;
  }

  std::printf("ByteEnSram difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
