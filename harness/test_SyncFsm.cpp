#include <cstdint>
#include <cstdio>
#include <random>

#include "SyncFsm.h"
#include "VSyncFsm.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SSyncFsm dut;
  VSyncFsm ref(&ctx);
  std::mt19937 rng(0x3456789au);

  int cycles = 0;
  auto tick = [&](uint8_t rst, uint8_t start, uint8_t data_in) {
    dut.set_rst(rst);
    dut.set_start(start);
    dut.set_data_in(data_in);

    ref.rst = rst;
    ref.start = start;
    ref.data_in = data_in;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_state_out() != ref.state_out ||
        dut.get_acc_out() != ref.acc_out ||
        dut.get_done() != ref.done) {
      std::fprintf(stderr,
                   "[SyncFsm] MISMATCH c=%d rst=%u start=%u d=0x%x "
                   "state=(%u,%u) acc=(0x%x,0x%x) done=(%u,%u)\n",
                   cycles, rst, start, data_in,
                   (unsigned)dut.get_state_out(), (unsigned)ref.state_out,
                   (unsigned)dut.get_acc_out(), (unsigned)ref.acc_out,
                   (unsigned)dut.get_done(), (unsigned)ref.done);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(1, 0, 0)) return 1;

  for (int i = 0; i < 500; ++i) {
    uint8_t rst = (i == 180 || i == 181 || i == 370) ? 1 : 0;
    uint8_t start = static_cast<uint8_t>((rng() % 3) == 0 ? 1 : 0);
    uint8_t d = static_cast<uint8_t>(rng() & 0xff);
    if (!tick(rst, start, d)) return 1;
  }

  std::printf("SyncFsm difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
