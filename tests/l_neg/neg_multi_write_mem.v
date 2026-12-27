module NegMultiWriteMem (
  input  wire       clk,
  input  wire       we1,
  input  wire       we2,
  input  wire [3:0] wa1,
  input  wire [3:0] wa2,
  input  wire [7:0] wd1,
  input  wire [7:0] wd2,
  input  wire [3:0] ra,
  output wire [7:0] rd
);
  reg [7:0] mem [0:15];

  always @(posedge clk) begin
    if (we1)
      mem[wa1] <= wd1;
    if (we2)
      mem[wa2] <= wd2;
  end

  assign rd = mem[ra];
endmodule
