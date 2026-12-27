#include <cstdint>
#include <cstdio>
#include <random>

#include "Alu.h"
#include "VAlu.h"
#include "cov_helper.h"
#include "verilated.h"

int main() {
  VerilatedContext ctx;
  SAlu dut;
  VAlu ref(&ctx);
  std::mt19937 rng(0x12345678u);

  const uint32_t corners[] = {0u, 1u, 2u, 0x7fffffffu, 0x80000000u, 0xfffffffeu, 0xffffffffu};
  const uint8_t shamt_corners[] = {0, 1, 2, 15, 16, 30, 31};

  int cycles = 0;
  auto tick = [&](uint8_t rst, uint8_t op, uint32_t a, uint32_t b, uint8_t shamt) {
    dut.set_rst(rst);
    dut.set_op(op);
    dut.set_a(a);
    dut.set_b(b);
    dut.set_shamt(shamt);

    ref.rst = rst;
    ref.op = op;
    ref.a = a;
    ref.b = b;
    ref.shamt = shamt;
    ref.clk = 0;
    ref.eval();

    dut.step();

    bool ok = true;
    if (dut.get_comb_out() != ref.comb_out) {
      std::fprintf(stderr, "[Alu] comb_out MISMATCH c=%d op=%u a=0x%x b=0x%x sh=%u gsim=0x%x ref=0x%x\n",
                   cycles, op, a, b, shamt, (unsigned)dut.get_comb_out(), (unsigned)ref.comb_out);
      ok = false;
    }
    if (dut.get_reg_out() != ref.reg_out) {
      std::fprintf(stderr, "[Alu] reg_out MISMATCH c=%d rst=%u gsim=0x%x ref=0x%x\n",
                   cycles, rst, (unsigned)dut.get_reg_out(), (unsigned)ref.reg_out);
      ok = false;
    }
    if (dut.get_zero_flag() != ref.zero_flag) {
      std::fprintf(stderr, "[Alu] zero_flag MISMATCH c=%d gsim=%u ref=%u\n",
                   cycles, (unsigned)dut.get_zero_flag(), (unsigned)ref.zero_flag);
      ok = false;
    }
    if (dut.get_lt_signed() != ref.lt_signed) {
      std::fprintf(stderr, "[Alu] lt_signed MISMATCH c=%d a=0x%x b=0x%x gsim=%u ref=%u\n",
                   cycles, a, b, (unsigned)dut.get_lt_signed(), (unsigned)ref.lt_signed);
      ok = false;
    }
    if (dut.get_lt_unsigned() != ref.lt_unsigned) {
      std::fprintf(stderr, "[Alu] lt_unsigned MISMATCH c=%d a=0x%x b=0x%x gsim=%u ref=%u\n",
                   cycles, a, b, (unsigned)dut.get_lt_unsigned(), (unsigned)ref.lt_unsigned);
      ok = false;
    }
    if (!ok) return false;

    ref.clk = 1;
    ref.eval();
    ++cycles;
    return true;
  };

  for (int i = 0; i < 3; ++i)
    if (!tick(1, 0, 0, 0, 0)) return 1;

  for (int i = 0; i < 1000; ++i) {
    uint8_t rst = (i == 500 || i == 501) ? 1 : 0;
    uint8_t op = static_cast<uint8_t>(i < 16 ? i : (rng() & 0xf));
    uint32_t a = (i < 100) ? corners[rng() % 7] : rng();
    uint32_t b = (i < 100) ? corners[rng() % 7] : rng();
    uint8_t sh = (i < 100) ? shamt_corners[rng() % 7] : static_cast<uint8_t>(rng() & 0x1f);
    if (!tick(rst, op, a, b, sh)) return 1;
  }

  std::printf("Alu difftest: PASS (%d cycles, 0 mismatches)\n", cycles);
  gsim_write_verilator_cov(ctx, "coverage.dat");
  return 0;
}
