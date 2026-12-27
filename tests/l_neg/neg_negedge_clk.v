module NegNegedgeClk (
  input  wire       clk,
  input  wire [7:0] d,
  output reg  [7:0] qp,
  output reg  [7:0] qn
);
  always @(posedge clk)
    qp <= d;
  always @(negedge clk)
    qn <= d;
endmodule
