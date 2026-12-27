module NegUndriven (
  input  logic a,
  output logic y
);
  reg u;
  assign y = u & a;
endmodule
