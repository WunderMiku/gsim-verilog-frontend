#include <cstdint>
#include <cstdio>
#include <random>

#include "AesRound.h"
#include "VAesRound.h"
#include "cov_helper.h"
#include "verilated.h"

static unsigned _BitInt(128) pack128(const uint32_t w[4]) {
  unsigned _BitInt(128) v = 0;
  for (int i = 3; i >= 0; --i) {
    v = (v << 32) | static_cast<unsigned _BitInt(128)>(w[i]);
  }
  return v;
}

static void unpack128(unsigned _BitInt(128) v, uint32_t w[4]) {
  for (int i = 0; i < 4; ++i) {
    w[i] = static_cast<uint32_t>(v & 0xffffffffu);
    v >>= 32;
  }
}

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SAesRound dut;
  VAesRound ref(&ctx);
  std::mt19937 rng(0xae520261u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t en, const uint32_t st[4], const uint32_t rk[4]) {
    unsigned _BitInt(128) st_v = pack128(st);
    unsigned _BitInt(128) rk_v = pack128(rk);
    dut.set_rst_n(rst_n);
    dut.set_en(en);
    dut.set_state_in(st_v);
    dut.set_round_key(rk_v);

    ref.rst_n = rst_n;
    ref.en = en;
    for (int i = 0; i < 4; ++i) {
      ref.state_in[i] = st[i];
      ref.round_key[i] = rk[i];
    }
    ref.clk = 0;
    ref.eval();

    dut.step();

    uint32_t got[4];
    unpack128(dut.get_state_out(), got);
    for (int i = 0; i < 4; ++i) {
      if (got[i] != ref.state_out[i]) {
        std::fprintf(stderr,
                     "[AesRound] MISMATCH c=%d rst_n=%u en=%u word=%d gsim=0x%08x ref=0x%08x\n",
                     cycles, rst_n, en, i, got[i], ref.state_out[i]);
        return false;
      }
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  uint32_t z[4] = {0, 0, 0, 0};
  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, z, z)) return 1;

  // Deterministic FIPS-197-like pattern
  uint32_t st0[4] = {0x66554433u, 0x221100ffu, 0xeeddccbbu, 0xaa998877u};
  uint32_t rk0[4] = {0x0f0e0d0cu, 0x0b0a0908u, 0x07060504u, 0x03020100u};
  if (!tick(1, 1, st0, rk0)) return 1;
  if (!tick(1, 0, z, z)) return 1;

  for (int i = 0; i < 1000; ++i) {
    uint8_t rst_n = (i % 199 == 90) ? 0 : 1;
    uint8_t en = static_cast<uint8_t>((rng() % 3) != 0);
    uint32_t st[4] = {static_cast<uint32_t>(rng()), static_cast<uint32_t>(rng()),
                      static_cast<uint32_t>(rng()), static_cast<uint32_t>(rng())};
    uint32_t rk[4] = {static_cast<uint32_t>(rng()), static_cast<uint32_t>(rng()),
                      static_cast<uint32_t>(rng()), static_cast<uint32_t>(rng())};
    if (!tick(rst_n, en, st, rk)) return 1;
  }

  std::printf("AesRound difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
