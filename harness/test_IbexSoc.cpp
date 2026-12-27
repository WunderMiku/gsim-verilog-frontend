#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <vector>

#if !defined(BENCH_VERILATOR_ONLY)
#include "IbexSoc.h"
#endif

#if !defined(BENCH_GSIM_ONLY)
#include "VIbexSoc.h"
#include "verilated.h"
#endif

static std::vector<uint32_t> load_bin_words(const char* path) {
  std::ifstream f(path, std::ios::binary | std::ios::ate);
  if (!f) {
    std::fprintf(stderr, "Failed to open binary: %s\n", path);
    std::exit(2);
  }
  auto sz = f.tellg();
  if (sz < 0 || sz > 16384) {
    std::fprintf(stderr, "Binary size %lld out of 16KB SRAM bounds: %s\n", (long long)sz, path);
    std::exit(2);
  }
  f.seekg(0, std::ios::beg);
  std::vector<uint8_t> bytes(static_cast<size_t>(sz));
  if (sz > 0) f.read(reinterpret_cast<char*>(bytes.data()), sz);
  std::vector<uint32_t> words((bytes.size() + 3) / 4, 0u);
  for (size_t i = 0; i < bytes.size(); ++i) {
    words[i / 4] |= static_cast<uint32_t>(bytes[i]) << (8u * (i % 4));
  }
  return words;
}

int main(int argc, char** argv) {
  if (argc < 2) {
    std::fprintf(stderr, "Usage: %s <prog.bin> [--max-cycles N] [--reps N]\n", argv[0]);
    return 2;
  }
  const char* bin_path = argv[1];
  uint64_t max_cycles = 50000;
  int reps = 1;
  for (int i = 2; i < argc; ++i) {
    if (std::strcmp(argv[i], "--max-cycles") == 0 && i + 1 < argc) {
      max_cycles = std::strtoull(argv[++i], nullptr, 10);
    } else if (std::strcmp(argv[i], "--reps") == 0 && i + 1 < argc) {
      reps = std::atoi(argv[++i]);
      if (reps < 1) reps = 1;
    }
  }
  auto words = load_bin_words(bin_path);

#if defined(BENCH_GSIM_ONLY)
  static SIbexSoc dut;
  uint64_t total_cycles = 0;
  uint32_t last_tohost = 0;
  uint8_t last_valid = 0;
  auto t0 = std::chrono::steady_clock::now();
  for (int r = 0; r < reps; ++r) {
    dut.set_i_rst(1);
    for (uint32_t i = 0; i < 4096; ++i) {
      dut.set_load_we(1);
      dut.set_load_addr(static_cast<uint16_t>(i));
      dut.set_load_data(i < words.size() ? words[i] : 0u);
      dut.step();
    }
    dut.set_load_we(0);
    for (int i = 0; i < 6; ++i) dut.step();
    dut.set_i_rst(0);
    uint64_t c = 0;
    for (; c < max_cycles; ++c) {
      dut.step();
      if (dut.get_o_tohost_valid()) break;
    }
    total_cycles += c + 1;
    last_valid = dut.get_o_tohost_valid();
    last_tohost = dut.get_o_tohost();
  }
  auto t1 = std::chrono::steady_clock::now();
  double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
  double khz = (ms > 0.0) ? (static_cast<double>(total_cycles) / ms) : 0.0;
  std::printf("BENCH_GSIM cycles=%llu reps=%d ms=%.3f khz=%.2f valid=%u tohost=%u\n",
              (unsigned long long)total_cycles, reps, ms, khz, (unsigned)last_valid, (unsigned)last_tohost);
  return (last_valid && last_tohost == 1) ? 0 : 1;

#elif defined(BENCH_VERILATOR_ONLY)
  VerilatedContext ctx;
  VIbexSoc ref(&ctx);
  uint64_t total_cycles = 0;
  uint32_t last_tohost = 0;
  uint8_t last_valid = 0;
  auto step_ref = [&]() {
    ref.clk = 0;
    ref.eval();
    ref.clk = 1;
    ref.eval();
  };
  auto t0 = std::chrono::steady_clock::now();
  for (int r = 0; r < reps; ++r) {
    ref.i_rst = 1;
    for (uint32_t i = 0; i < 4096; ++i) {
      ref.load_we = 1;
      ref.load_addr = static_cast<uint16_t>(i);
      ref.load_data = i < words.size() ? words[i] : 0u;
      step_ref();
    }
    ref.load_we = 0;
    for (int i = 0; i < 6; ++i) step_ref();
    ref.i_rst = 0;
    uint64_t c = 0;
    for (; c < max_cycles; ++c) {
      step_ref();
      if (ref.o_tohost_valid) break;
    }
    total_cycles += c + 1;
    last_valid = ref.o_tohost_valid;
    last_tohost = ref.o_tohost;
  }
  auto t1 = std::chrono::steady_clock::now();
  double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
  double khz = (ms > 0.0) ? (static_cast<double>(total_cycles) / ms) : 0.0;
  std::printf("BENCH_VERILATOR cycles=%llu reps=%d ms=%.3f khz=%.2f valid=%u tohost=%u\n",
              (unsigned long long)total_cycles, reps, ms, khz, (unsigned)last_valid, (unsigned)last_tohost);
  return (last_valid && last_tohost == 1) ? 0 : 1;

#else
  VerilatedContext ctx;
  static SIbexSoc dut;
  VIbexSoc ref(&ctx);

  auto tick = [&](uint8_t i_rst, uint8_t load_we, uint16_t load_addr, uint32_t load_data,
                  uint64_t cyc, bool check) {
    dut.set_i_rst(i_rst);
    dut.set_load_we(load_we);
    dut.set_load_addr(load_addr);
    dut.set_load_data(load_data);

    ref.i_rst = i_rst;
    ref.load_we = load_we;
    ref.load_addr = load_addr;
    ref.load_data = load_data;
    ref.clk = 0;
    ref.eval();

    dut.step();

    if (check) {
      bool ok =
          (dut.get_o_instr_req() == ref.o_instr_req) &&
          (dut.get_o_instr_addr() == ref.o_instr_addr) &&
          (dut.get_o_instr_rvalid() == ref.o_instr_rvalid) &&
          (dut.get_o_data_req() == ref.o_data_req) &&
          (dut.get_o_data_we() == ref.o_data_we) &&
          (dut.get_o_data_be() == ref.o_data_be) &&
          (dut.get_o_data_addr() == ref.o_data_addr) &&
          (dut.get_o_data_wdata() == ref.o_data_wdata) &&
          (dut.get_o_data_rvalid() == ref.o_data_rvalid) &&
          (dut.get_o_tohost() == ref.o_tohost) &&
          (dut.get_o_tohost_valid() == ref.o_tohost_valid);
      if (!ok) {
        std::fprintf(stderr,
                     "DIFF_MISMATCH cyc=%llu "
                     "gsim=(ir=%u ia=0x%08x irv=%u dr=%u dw=%u dbe=%x da=0x%08x dd=0x%08x drv=%u th=0x%x/%u) "
                     "ref=(ir=%u ia=0x%08x irv=%u dr=%u dw=%u dbe=%x da=0x%08x dd=0x%08x drv=%u th=0x%x/%u)\n",
                     (unsigned long long)cyc,
                     (unsigned)dut.get_o_instr_req(), (unsigned)dut.get_o_instr_addr(), (unsigned)dut.get_o_instr_rvalid(),
                     (unsigned)dut.get_o_data_req(), (unsigned)dut.get_o_data_we(), (unsigned)dut.get_o_data_be(),
                     (unsigned)dut.get_o_data_addr(), (unsigned)dut.get_o_data_wdata(), (unsigned)dut.get_o_data_rvalid(),
                     (unsigned)dut.get_o_tohost(), (unsigned)dut.get_o_tohost_valid(),
                     (unsigned)ref.o_instr_req, (unsigned)ref.o_instr_addr, (unsigned)ref.o_instr_rvalid,
                     (unsigned)ref.o_data_req, (unsigned)ref.o_data_we, (unsigned)ref.o_data_be,
                     (unsigned)ref.o_data_addr, (unsigned)ref.o_data_wdata, (unsigned)ref.o_data_rvalid,
                     (unsigned)ref.o_tohost, (unsigned)ref.o_tohost_valid);
        return false;
      }
    }

    ref.clk = 1;
    ref.eval();
    return true;
  };

  for (uint32_t i = 0; i < 4096; ++i) {
    tick(1, 1, static_cast<uint16_t>(i), i < words.size() ? words[i] : 0u, 0, false);
  }
  for (int i = 0; i < 6; ++i) {
    tick(1, 0, 0, 0, 0, false);
  }

  for (uint64_t c = 0; c < max_cycles; ++c) {
    if (!tick(0, 0, 0, 0, c, true)) {
      return 3;
    }
    if (dut.get_o_tohost_valid()) {
      uint32_t th = dut.get_o_tohost();
      std::printf("DIFF_DONE cycles=%llu tohost=%u words=%zu mismatches=0\n",
                  (unsigned long long)(c + 1), (unsigned)th, words.size());
      return (th == 1) ? 0 : 1;
    }
  }
  std::fprintf(stderr, "DIFF_TIMEOUT cycles=%llu words=%zu\n", (unsigned long long)max_cycles, words.size());
  return 4;
#endif
}
