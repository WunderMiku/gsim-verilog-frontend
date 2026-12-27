package sv_m1_pkg;
  typedef enum logic [1:0] {
    ST_IDLE = 2'd0,
    ST_LOAD = 2'd1,
    ST_ADD  = 2'd2,
    ST_DONE = 2'd3
  } state_e;

  typedef struct packed {
    logic [3:0] hi;
    logic [3:0] lo;
  } nib_t;

  typedef union packed {
    logic [7:0] raw;
    nib_t       nib;
  } byte_u;

  typedef struct packed {
    state_e     st;
    byte_u      val;
    logic       valid;
  } pkt_t;

  typedef logic [3:0][7:0] vec4x8_t;
endpackage

module SvTypesStructEnum (
  input  logic            clk,
  input  logic            rst_n,
  input  logic            en,
  input  logic [1:0]      idx,
  input  logic [1:0]      op_sel,
  input  logic [7:0]      din,
  output logic [7:0]      out_byte,
  output logic [31:0]     out_vec,
  output logic [1:0]      out_state,
  output logic            out_valid
);
  import sv_m1_pkg::*;

  pkt_t    pkt_q;
  vec4x8_t vec_q;

  // Packed struct/union assignment pattern + nested compound assign + packed 2D array dynamic read/write
  pkt_t    pkt_d;
  vec4x8_t vec_d;

  always_comb begin
    pkt_d = '{st: state_e'(op_sel), val: byte_u'(din), valid: en};
    if (en) begin
      pkt_d.val.nib.lo += 4'd3;
      pkt_d.val.nib.hi ^= 4'h5;
    end
    vec_d = vec_q;
    vec_d[idx][7:4] = pkt_d.val.nib.hi;
    vec_d[idx][3:0] = pkt_d.val.nib.lo;
    // Also exercise replicated assignment pattern when op_sel == ST_IDLE and !en
    if (!en && state_e'(op_sel) == ST_IDLE) begin
      vec_d = '{4{din}};
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      pkt_q <= '{st: ST_IDLE, val: byte_u'(8'h00), valid: 1'b0};
      vec_q <= '{default: 8'hA5};
    end else begin
      pkt_q <= pkt_d;
      vec_q <= vec_d;
    end
  end

  // Packed 2D dynamic element read + union/struct field reads
  assign out_byte  = vec_q[idx];
  assign out_vec   = vec_q;
  assign out_state = pkt_q.st;
  assign out_valid = pkt_q.valid;
endmodule
