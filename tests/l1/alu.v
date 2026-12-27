module Alu (
  input  wire        clk,
  input  wire        rst,
  input  wire [3:0]  op,
  input  wire [31:0] a,
  input  wire [31:0] b,
  input  wire [4:0]  shamt,
  output reg  [31:0] comb_out,
  output reg  [31:0] reg_out,
  output wire        zero_flag,
  output wire        lt_signed,
  output wire        lt_unsigned
);
  // Intentionally redundant wire to verify dead-node elimination in GSIM.
  wire [31:0] unused_tmp = a ^ b;
  wire [31:0] mux_ab = op[0] ? a : b;

  always @(*) begin
    case (op)
      4'd0:    comb_out = a + b;
      4'd1:    comb_out = a - b;
      4'd2:    comb_out = a & b;
      4'd3:    comb_out = a | b;
      4'd4:    comb_out = a ^ b;
      4'd5:    comb_out = ~a;
      4'd6:    comb_out = a << shamt;
      4'd7:    comb_out = a >> shamt;
      4'd8:    comb_out = $signed(a) >>> shamt;
      4'd9:    comb_out = mux_ab;
      4'd10:   comb_out = {31'd0, (a == b)};
      4'd11:   comb_out = {31'd0, ($signed(a) < $signed(b))};
      4'd12:   comb_out = {31'd0, (a < b)};
      4'd13:   comb_out = a + (b << 2);
      4'd14:   comb_out = a - (b >> 1);
      default: comb_out = mux_ab ^ 32'hA5A5_5A5A;
    endcase
  end

  assign zero_flag   = (comb_out == 32'd0);
  assign lt_signed   = ($signed(a) < $signed(b));
  assign lt_unsigned = (a < b);

  always @(posedge clk) begin
    if (rst)
      reg_out <= 32'd0;
    else
      reg_out <= comb_out;
  end
endmodule
