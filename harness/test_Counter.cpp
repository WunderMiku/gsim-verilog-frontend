#include <cstdint>
#include <cstdio>
#include <memory>

#include "Counter.h"
#include "VCounter.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SCounter dut;
  VCounter ref(&ctx);

  int cycles = 0;
  auto tick = [&](uint8_t rst) {
    dut.set_rst(rst);
    ref.rst = rst;
    ref.clk = 0;
    ref.eval();
    dut.step();
    if (dut.get_out() != ref.out) {
      std::fprintf(stderr, "[Counter] MISMATCH cycle=%d rst=%u gsim=%u verilator=%u\n",
                   cycles, rst, (unsigned)dut.get_out(), (unsigned)ref.out);
      return false;
    }
    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 5; ++i)
    if (!tick(1)) return 1;
  for (int i = 0; i < 300; ++i)
    if (!tick(0)) return 1;
  for (int i = 0; i < 3; ++i)
    if (!tick(1)) return 1;
  for (int i = 0; i < 50; ++i)
    if (!tick(0)) return 1;

  std::printf("Counter difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
