module Counter (
  input  wire       clk,
  input  wire       rst,
  output reg  [7:0] out
);
  always @(posedge clk) begin
    if (rst)
      out <= 8'd0;
    else
      out <= out + 8'd1;
  end
endmodule
