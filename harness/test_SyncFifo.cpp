#include <cstdint>
#include <cstdio>
#include <random>

#include "SyncFifo.h"
#include "VSyncFifo.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SSyncFifo dut;
  VSyncFifo ref(&ctx);
  std::mt19937 rng(0xf1f05a5au);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t push, uint8_t pop, uint32_t din) {
    dut.set_rst_n(rst_n);
    dut.set_push(push);
    dut.set_pop(pop);
    dut.set_din(din);

    ref.rst_n = rst_n;
    ref.push = push;
    ref.pop = pop;
    ref.din = din;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_dout() != ref.dout || dut.get_count_out() != ref.count_out ||
        dut.get_full() != ref.full || dut.get_empty() != ref.empty ||
        dut.get_mid_state() != ref.mid_state) {
      std::fprintf(stderr,
                   "[SyncFifo] MISMATCH c=%d rst_n=%u push=%u pop=%u din=0x%08x "
                   "gsim=(dout=0x%x,cnt=%u,f=%u,e=%u,m=%u) ref=(dout=0x%x,cnt=%u,f=%u,e=%u,m=%u)\n",
                   cycles, rst_n, push, pop, din,
                   (unsigned)dut.get_dout(), (unsigned)dut.get_count_out(),
                   (unsigned)dut.get_full(), (unsigned)dut.get_empty(), (unsigned)dut.get_mid_state(),
                   (unsigned)ref.dout, (unsigned)ref.count_out,
                   (unsigned)ref.full, (unsigned)ref.empty, (unsigned)ref.mid_state);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, 0, 0)) return 1;
  // Pop while empty
  if (!tick(1, 0, 1, 0xaaaaaaaa)) return 1;
  // Fill completely (16 entries) + push while full + simultaneous push/pop when full
  for (int i = 0; i < 16; ++i)
    if (!tick(1, 1, 0, 0x1000u + i)) return 1;
  if (!tick(1, 1, 0, 0xdeadbeefu)) return 1;
  if (!tick(1, 1, 1, 0xcafebabeu)) return 1;
  // Drain completely
  for (int i = 0; i < 17; ++i)
    if (!tick(1, 0, 1, 0)) return 1;

  for (int i = 0; i < 3000; ++i) {
    uint8_t rst_n = (i % 401 == 200) ? 0 : 1;
    uint8_t push = static_cast<uint8_t>(rng() & 1);
    uint8_t pop = static_cast<uint8_t>(rng() & 1);
    uint32_t din = rng();
    if (!tick(rst_n, push, pop, din)) return 1;
  }

  std::printf("SyncFifo difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
