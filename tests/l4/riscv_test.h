#ifndef _SERV_RISCV_TEST_H
#define _SERV_RISCV_TEST_H

#define RVTEST_RV32U
#define RVTEST_RV64U

#define TOHOST_ADDR 0x80000000

#define TESTNUM gp

#define RVTEST_CODE_BEGIN \
  .section .text.init; \
  .align 2; \
  .globl _start; \
_start: \
  li TESTNUM, 0;

#define RVTEST_CODE_END \
  unimp;

#define RVTEST_PASS \
  li a0, TOHOST_ADDR; \
  li a1, 1; \
  sw a1, 0(a0); \
1: j 1b;

#define RVTEST_FAIL \
  li a0, TOHOST_ADDR; \
  bnez TESTNUM, 2f; \
  li a1, 3; \
  j 3f; \
2: slli a1, TESTNUM, 1; \
  ori a1, a1, 1; \
3: sw a1, 0(a0); \
1: j 1b;

#define RVTEST_DATA_BEGIN \
  .align 4; \
  .global begin_signature; \
begin_signature:

#define RVTEST_DATA_END \
  .align 4; \
  .global end_signature; \
end_signature:

#define RVTEST_FP_ENABLE
#define RVTEST_ENABLE_SUPERVISOR
#define RVTEST_ENABLE_MACHINE
#define RVTEST_ENABLE_USER

#endif
