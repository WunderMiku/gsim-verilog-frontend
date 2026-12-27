#pragma once
#include "verilated.h"
#if VM_COVERAGE
#include "verilated_cov.h"
#include <cstdlib>
#include <string>
inline void gsim_write_verilator_cov(VerilatedContext& ctx, const char* default_name) {
  const char* env_p = std::getenv("VERILATOR_COV_OUT");
  std::string out = (env_p && env_p[0]) ? env_p : default_name;
  ctx.coveragep()->write(out.c_str());
}
#else
inline void gsim_write_verilator_cov(VerilatedContext&, const char*) {}
#endif
