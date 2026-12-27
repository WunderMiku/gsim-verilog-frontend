module NegMultiClk (
  input  wire       clk_a,
  input  wire       clk_b,
  input  wire [7:0] d,
  output reg  [7:0] qa,
  output reg  [7:0] qb
);
  always @(posedge clk_a)
    qa <= d;
  always @(posedge clk_b)
    qb <= d;
endmodule
