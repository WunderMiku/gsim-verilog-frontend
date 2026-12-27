#include <cstdint>
#include <cstdio>
#include <random>

#include "Crc32.h"
#include "VCrc32.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SCrc32 dut;
  VCrc32 ref(&ctx);
  std::mt19937 rng(0xc0c32001u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t valid, uint8_t data) {
    dut.set_rst_n(rst_n);
    dut.set_valid(valid);
    dut.set_data(data);

    ref.rst_n = rst_n;
    ref.valid = valid;
    ref.data = data;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_crc() != ref.crc) {
      std::fprintf(stderr,
                   "[Crc32] MISMATCH c=%d rst_n=%u valid=%u data=0x%02x gsim=0x%08x ref=0x%08x\n",
                   cycles, rst_n, valid, data,
                   (unsigned)dut.get_crc(), (unsigned)ref.crc);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, 0)) return 1;

  // Standard IEEE CRC-32 check vector "123456789" -> ~crc == 0xCBF43926
  const char* check_str = "123456789";
  for (int i = 0; i < 9; ++i)
    if (!tick(1, 1, static_cast<uint8_t>(check_str[i]))) return 1;
  // Flush 1 cycle because tick() samples registered output prior to the rising edge.
  if (!tick(1, 0, 0)) return 1;
  uint32_t final_crc = ~dut.get_crc();
  if (final_crc != 0xCBF43926u) {
    std::fprintf(stderr, "[Crc32] IEEE check vector mismatch: got 0x%08x expect 0xCBF43926\n", final_crc);
    return 1;
  }

  for (int i = 0; i < 2000; ++i) {
    uint8_t rst_n = (i % 257 == 100) ? 0 : 1;
    uint8_t valid = static_cast<uint8_t>((rng() % 5) != 0);
    uint8_t data = static_cast<uint8_t>(rng() & 0xffu);
    if (!tick(rst_n, valid, data)) return 1;
  }

  std::printf("Crc32 difftest: PASS (%d cycles, 0 mismatches, check=0x%08x)\n", cycles, final_crc);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
