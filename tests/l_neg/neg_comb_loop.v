module NegCombLoop (
  input  wire in_a,
  output wire a
);
  assign a = ~a;
endmodule
