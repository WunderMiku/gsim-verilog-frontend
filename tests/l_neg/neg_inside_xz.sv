module NegInsideXz (
  input  logic [3:0] a,
  output logic       y
);
  assign y = (a inside {4'b10x?});
endmodule
