module SyncRstLow (
  input  wire       clk,
  input  wire       rst_n,
  input  wire       en,
  input  wire [7:0] d,
  output reg  [7:0] q
);
  always @(posedge clk) begin
    if (!rst_n)
      q <= 8'hA5;
    else if (en)
      q <= q + d;
  end
endmodule
