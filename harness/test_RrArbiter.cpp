#include <cstdint>
#include <cstdio>
#include <random>

#include "RrArbiter.h"
#include "VRrArbiter.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SRrArbiter dut;
  VRrArbiter ref(&ctx);
  std::mt19937 rng(0xa7b17e20u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t en, uint8_t req) {
    dut.set_rst_n(rst_n);
    dut.set_en(en);
    dut.set_req(req);

    ref.rst_n = rst_n;
    ref.en = en;
    ref.req = req;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_grant() != ref.grant || dut.get_grant_idx() != ref.grant_idx ||
        dut.get_valid() != ref.valid || dut.get_is_slot0() != ref.is_slot0) {
      std::fprintf(stderr,
                   "[RrArbiter] MISMATCH c=%d rst_n=%u en=%u req=0x%02x "
                   "gsim=(g=0x%02x,idx=%u,v=%u,s0=%u) ref=(g=0x%02x,idx=%u,v=%u,s0=%u)\n",
                   cycles, rst_n, en, req,
                   (unsigned)dut.get_grant(), (unsigned)dut.get_grant_idx(),
                   (unsigned)dut.get_valid(), (unsigned)dut.get_is_slot0(),
                   (unsigned)ref.grant, (unsigned)ref.grant_idx,
                   (unsigned)ref.valid, (unsigned)ref.is_slot0);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, 0)) return 1;
  // Walk all 8 slots with all requests high
  for (int i = 0; i < 16; ++i)
    if (!tick(1, 1, 0xff)) return 1;
  // Idle and wrap-around checks
  if (!tick(1, 1, 0x00)) return 1;
  if (!tick(1, 0, 0xaa)) return 1;
  for (int b = 0; b < 8; ++b)
    if (!tick(1, 1, static_cast<uint8_t>(1u << b))) return 1;

  for (int i = 0; i < 3000; ++i) {
    uint8_t rst_n = (i % 389 == 150) ? 0 : 1;
    uint8_t en = static_cast<uint8_t>((rng() % 5) != 0);
    uint8_t req = static_cast<uint8_t>(rng() & 0xffu);
    if (!tick(rst_n, en, req)) return 1;
  }

  std::printf("RrArbiter difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
