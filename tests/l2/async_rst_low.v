module AsyncRstLow (
  input  wire       clk,
  input  wire       arst_n,
  input  wire       en,
  input  wire [7:0] d,
  output reg  [7:0] q
);
  always @(posedge clk or negedge arst_n) begin
    if (!arst_n)
      q <= 8'h5A;
    else if (en)
      q <= q ^ d;
  end
endmodule
