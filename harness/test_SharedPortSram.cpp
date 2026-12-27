#include <cstdint>
#include <cstdio>
#include <random>

#include "SharedPortSram.h"
#include "VSharedPortSram.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SSharedPortSram dut;
  VSharedPortSram ref(&ctx);
  std::mt19937 rng(0x2468ace0u);

  int cycles = 0;
  auto tick = [&](uint8_t e1, uint8_t e2, uint8_t e3,
                  uint8_t a1, uint8_t a2, uint8_t a3,
                  uint16_t wd, uint8_t ra) {
    dut.set_wr_en1(e1);
    dut.set_wr_en2(e2);
    dut.set_wr_en3(e3);
    dut.set_wr_addr1(a1);
    dut.set_wr_addr2(a2);
    dut.set_wr_addr3(a3);
    dut.set_wr_data(wd);
    dut.set_rd_addr(ra);

    ref.wr_en1 = e1;
    ref.wr_en2 = e2;
    ref.wr_en3 = e3;
    ref.wr_addr1 = a1;
    ref.wr_addr2 = a2;
    ref.wr_addr3 = a3;
    ref.wr_data = wd;
    ref.rd_addr = ra;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_rd_data() != ref.rd_data) {
      std::fprintf(stderr,
                   "[SharedPortSram] MISMATCH c=%d e=%u%u%u a=%u,%u,%u wd=0x%x ra=%u gsim=0x%x ref=0x%x\n",
                   cycles, e1, e2, e3, a1, a2, a3, wd, ra,
                   (unsigned)dut.get_rd_data(), (unsigned)ref.rd_data);
      return false;
    }
    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  // Seed addresses via each overlapping slice lane + priority contention
  for (int i = 0; i < 16; ++i) {
    if (!tick(1, 0, 0, i, 0, 0, 0x1000u + i * 0x11u, i)) return 1;
    if (!tick(0, 1, 0, 0, i, 0, 0x2000u + i * 0x23u, i)) return 1;
    if (!tick(0, 0, 1, 0, 0, i, 0x3000u + i * 0x37u, i)) return 1;
  }

  // Test simultaneous enables (priority wr_en1 > wr_en2 > wr_en3)
  for (int i = 0; i < 1000; ++i) {
    uint8_t e1 = static_cast<uint8_t>(rng() & 1);
    uint8_t e2 = static_cast<uint8_t>(rng() & 1);
    uint8_t e3 = static_cast<uint8_t>(rng() & 1);
    uint8_t a1 = static_cast<uint8_t>(rng() & 0xf);
    uint8_t a2 = static_cast<uint8_t>(rng() & 0xf);
    uint8_t a3 = static_cast<uint8_t>(rng() & 0xf);
    uint16_t wd = static_cast<uint16_t>(rng() & 0xffff);
    uint8_t ra = (i % 4 == 0) ? a1 : ((i % 4 == 1) ? a2 : static_cast<uint8_t>(rng() & 0xf));
    if (!tick(e1, e2, e3, a1, a2, a3, wd, ra)) return 1;
  }

  std::printf("SharedPortSram difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
