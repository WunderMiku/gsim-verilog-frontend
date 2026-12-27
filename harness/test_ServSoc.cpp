#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>

#if !defined(BENCH_VERILATOR_ONLY)
#include "ServSoc.h"
#endif

#if !defined(BENCH_GSIM_ONLY)
#include "VServSoc.h"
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
  uint64_t max_cycles = 200000;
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
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SServSoc dut;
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
      dut.set_rf_clr_we(i < 512 ? 1 : 0);
      dut.set_rf_clr_addr(static_cast<uint16_t>(i & 0x1ffu));
      dut.step();
    }
    dut.set_load_we(0);
    dut.set_rf_clr_we(0);
    for (int i = 0; i < 4; ++i) dut.step();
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
  VServSoc ref(&ctx);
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
      ref.rf_clr_we = i < 512 ? 1 : 0;
      ref.rf_clr_addr = static_cast<uint16_t>(i & 0x1ffu);
      step_ref();
    }
    ref.load_we = 0;
    ref.rf_clr_we = 0;
    for (int i = 0; i < 4; ++i) step_ref();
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
  // Static storage zero-inits BSS before ctor, working around upstream GSIM
  // cppEmitter.cpp:1330,1333 memset pointer-diff bug (see GSIM_UPSTREAM_BUGS.md Bug #1).
  static SServSoc dut;
  VServSoc ref(&ctx);

  uint64_t cycle = 0;
  auto tick = [&](uint8_t i_rst, uint8_t load_we, uint16_t load_addr, uint32_t load_data,
                  uint8_t rf_clr_we, uint16_t rf_clr_addr) {
    dut.set_i_rst(i_rst);
    dut.set_load_we(load_we);
    dut.set_load_addr(load_addr);
    dut.set_load_data(load_data);
    dut.set_rf_clr_we(rf_clr_we);
    dut.set_rf_clr_addr(rf_clr_addr);

    ref.i_rst = i_rst;
    ref.load_we = load_we;
    ref.load_addr = load_addr;
    ref.load_data = load_data;
    ref.rf_clr_we = rf_clr_we;
    ref.rf_clr_addr = rf_clr_addr;
    ref.clk = 0;
    ref.eval();

    dut.step();

    bool mismatch =
        (dut.get_o_ibus_adr() != ref.o_ibus_adr) ||
        (dut.get_o_ibus_cyc() != ref.o_ibus_cyc) ||
        (dut.get_o_ibus_ack() != ref.o_ibus_ack) ||
        (dut.get_o_dbus_adr() != ref.o_dbus_adr) ||
        (dut.get_o_dbus_dat() != ref.o_dbus_dat) ||
        (dut.get_o_dbus_sel() != ref.o_dbus_sel) ||
        (dut.get_o_dbus_we() != ref.o_dbus_we) ||
        (dut.get_o_dbus_cyc() != ref.o_dbus_cyc) ||
        (dut.get_o_dbus_ack() != ref.o_dbus_ack) ||
        (dut.get_o_tohost() != ref.o_tohost) ||
        (dut.get_o_tohost_valid() != ref.o_tohost_valid);
    if (mismatch) {
      std::fprintf(
          stderr,
          "[ServSoc] MISMATCH c=%llu rst=%u | "
          "ibus g=(0x%08x,%u,%u) r=(0x%08x,%u,%u) | "
          "dbus g=(0x%08x,0x%08x,0x%x,%u,%u,%u) r=(0x%08x,0x%08x,0x%x,%u,%u,%u) | "
          "tohost g=(%u,0x%08x) r=(%u,0x%08x)\n",
          (unsigned long long)cycle, (unsigned)i_rst,
          (unsigned)dut.get_o_ibus_adr(), (unsigned)dut.get_o_ibus_cyc(), (unsigned)dut.get_o_ibus_ack(),
          (unsigned)ref.o_ibus_adr, (unsigned)ref.o_ibus_cyc, (unsigned)ref.o_ibus_ack,
          (unsigned)dut.get_o_dbus_adr(), (unsigned)dut.get_o_dbus_dat(), (unsigned)dut.get_o_dbus_sel(),
          (unsigned)dut.get_o_dbus_we(), (unsigned)dut.get_o_dbus_cyc(), (unsigned)dut.get_o_dbus_ack(),
          (unsigned)ref.o_dbus_adr, (unsigned)ref.o_dbus_dat, (unsigned)ref.o_dbus_sel,
          (unsigned)ref.o_dbus_we, (unsigned)ref.o_dbus_cyc, (unsigned)ref.o_dbus_ack,
          (unsigned)dut.get_o_tohost_valid(), (unsigned)dut.get_o_tohost(),
          (unsigned)ref.o_tohost_valid, (unsigned)ref.o_tohost);
      return false;
    }

    ref.clk = 1;
    ref.eval();
    ++cycle;
    return true;
  };

  for (uint32_t i = 0; i < 4096; ++i) {
    if (!tick(1, 1, static_cast<uint16_t>(i), i < words.size() ? words[i] : 0u,
              i < 512 ? 1 : 0, static_cast<uint16_t>(i & 0x1ffu))) {
      return 3;
    }
  }
  for (int i = 0; i < 4; ++i) {
    if (!tick(1, 0, 0, 0, 0, 0)) return 3;
  }

  uint64_t run_cycles = 0;
  int post = -1;
  for (; run_cycles < max_cycles; ++run_cycles) {
    if (!tick(0, 0, 0, 0, 0, 0)) return 3;
    if (dut.get_o_tohost_valid()) {
      if (post < 0) post = 4;
      else if (--post == 0) break;
    }
  }

  if (!dut.get_o_tohost_valid()) {
    std::fprintf(stderr, "TIMEOUT cycles=%llu ibus=0x%08x\n",
                 (unsigned long long)run_cycles, (unsigned)dut.get_o_ibus_adr());
    return 4;
  }
  uint32_t th = dut.get_o_tohost();
  if (th != 1u) {
    std::fprintf(stderr, "FAIL tohost=0x%08x (testnum=%u) cycles=%llu\n",
                 (unsigned)th, (unsigned)(th >> 1), (unsigned long long)run_cycles);
    return 1;
  }
  std::printf("PASS cycles=%llu total_ticks=%llu tohost=1 mismatches=0 words=%zu\n",
              (unsigned long long)run_cycles, (unsigned long long)cycle, words.size());
  return 0;
#endif
}
