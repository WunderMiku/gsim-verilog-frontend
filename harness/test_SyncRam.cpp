#include <cstdint>
#include <cstdio>
#include <random>

#include "SyncRam.h"
#include "VSyncRam.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SSyncRam dut;
  VSyncRam ref(&ctx);
  std::mt19937 rng(0x9abcdef0u);

  int cycles = 0;
  auto tick = [&](uint8_t rst, uint8_t we, uint8_t re, uint8_t addr, uint32_t wdata) {
    dut.set_rst(rst);
    dut.set_we(we);
    dut.set_re(re);
    dut.set_addr(addr);
    dut.set_wdata(wdata);

    ref.rst = rst;
    ref.we = we;
    ref.re = re;
    ref.addr = addr;
    ref.wdata = wdata;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rdata() != ref.rdata) {
      std::fprintf(stderr,
                   "[SyncRam] MISMATCH c=%d rst=%u we=%u re=%u addr=%u wd=0x%x gsim=0x%x ref=0x%x\n",
                   cycles, rst, we, re, addr, wdata,
                   (unsigned)dut.get_rdata(), (unsigned)ref.rdata);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  // Reset output register
  for (int i = 0; i < 3; ++i)
    if (!tick(1, 0, 0, 0, 0)) return 1;

  // Write then read back, including same-cycle we && re (read-first) and re=0 hold
  for (int i = 0; i < 64; ++i)
    if (!tick(0, 1, 0, i, 0xA0000000u + i * 0x13u)) return 1;
  for (int i = 0; i < 64; ++i) {
    if (!tick(0, 1, 1, i, 0xB0000000u + i * 0x17u)) return 1;
    if (!tick(0, 0, 0, i ^ 1, 0xdeadbeefu)) return 1;  // hold previous rdata
    if (!tick(0, 0, 1, i, 0)) return 1;                // verify new data written
  }
  // Mid-run reset clears rdata but preserves RAM contents
  if (!tick(1, 0, 1, 5, 0)) return 1;
  if (!tick(0, 0, 1, 5, 0)) return 1;

  for (int i = 0; i < 1000; ++i) {
    uint8_t rst = (i == 400 || i == 800) ? 1 : 0;
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t re = static_cast<uint8_t>(rng() & 1);
    uint8_t addr = static_cast<uint8_t>(rng() & 0x3f);
    uint32_t wdata = rng();
    if (!tick(rst, we, re, addr, wdata)) return 1;
  }

  std::printf("SyncRam difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
