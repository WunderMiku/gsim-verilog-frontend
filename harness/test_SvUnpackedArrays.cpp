#include <cstdint>
#include <cstdio>
#include <random>

#include "SvUnpackedArrays.h"
#include "VSvUnpackedArrays.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  static SSvUnpackedArrays dut;
  VSvUnpackedArrays ref(&ctx);
  std::mt19937 rng(0x531c0303u);

  int cycles = 0;
  auto tick = [&](uint8_t rst_n, uint8_t we, uint8_t row, uint8_t idx, uint8_t din) {
    dut.set_rst_n(rst_n);
    dut.set_we(we);
    dut.set_row(row);
    dut.set_idx(idx);
    dut.set_din(din);

    ref.rst_n = rst_n;
    ref.we = we;
    ref.row = row;
    ref.idx = idx;
    ref.din = din;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (dut.get_lut_out() != ref.lut_out || dut.get_mat_out() != ref.mat_out ||
        dut.get_grid_out() != ref.grid_out || dut.get_sub_out() != ref.sub_out ||
        dut.get_init_out() != ref.init_out || dut.get_ff_out() != ref.ff_out) {
      std::fprintf(stderr,
                   "[SvUnpackedArrays] MISMATCH c=%d rst_n=%u we=%u row=%u idx=%u din=0x%02x "
                   "gsim=(lut=%02x mat=%02x grid=%02x sub=%02x init=%02x ff=%02x) "
                   "ref=(lut=%02x mat=%02x grid=%02x sub=%02x init=%02x ff=%02x)\n",
                   cycles, rst_n, we, row, idx, din,
                   (unsigned)dut.get_lut_out(), (unsigned)dut.get_mat_out(),
                   (unsigned)dut.get_grid_out(), (unsigned)dut.get_sub_out(),
                   (unsigned)dut.get_init_out(), (unsigned)dut.get_ff_out(),
                   (unsigned)ref.lut_out, (unsigned)ref.mat_out,
                   (unsigned)ref.grid_out, (unsigned)ref.sub_out,
                   (unsigned)ref.init_out, (unsigned)ref.ff_out);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 4; ++i)
    if (!tick(0, 0, 0, i & 3, 0)) return 1;
  for (int i = 0; i < 8; ++i)
    if (!tick(1, 1, (i >> 2) & 1, i & 3, static_cast<uint8_t>(0x21 + i * 17))) return 1;

  for (int i = 0; i < 2000; ++i) {
    uint8_t rst_n = (i % 359 == 140) ? 0 : 1;
    uint8_t we = static_cast<uint8_t>(rng() & 1);
    uint8_t row = static_cast<uint8_t>(rng() & 1);
    uint8_t idx = static_cast<uint8_t>(rng() & 3);
    uint8_t din = static_cast<uint8_t>(rng() & 0xffu);
    if (!tick(rst_n, we, row, idx, din)) return 1;
  }

  std::printf("SvUnpackedArrays difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
