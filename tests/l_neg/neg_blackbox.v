module NegBlackbox (
  input  wire [7:0] a,
  output wire [7:0] y
);
  ext_blackbox u0 (
    .a(a),
    .y(y)
  );
endmodule
