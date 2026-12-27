module SubReg (
  input  wire       clk,
  input  wire [7:0] d,
  output reg  [7:0] q
);
  always @(posedge clk)
    q <= d;
endmodule

module NegSubMultiClk (
  input  wire       clk_a,
  input  wire       clk_b,
  input  wire [7:0] d,
  output wire [7:0] qa,
  output wire [7:0] qb
);
  SubReg u0 (.clk(clk_a), .d(d), .q(qa));
  SubReg u1 (.clk(clk_b), .d(d), .q(qb));
endmodule
