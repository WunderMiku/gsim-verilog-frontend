module NegXz (
  input  wire       sel,
  input  wire [7:0] a,
  output wire [7:0] y
);
  assign y = sel ? a : 8'bx;
endmodule
