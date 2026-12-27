module MidWrap (
  input  wire       clk,
  input  wire [7:0] a,
  output wire [7:0] y
);
  MissingCell u_miss (
    .clk(clk),
    .a(a),
    .y(y)
  );
endmodule

module NegNestedBlackbox (
  input  wire       clk,
  input  wire [7:0] a,
  output wire [7:0] y
);
  MidWrap u_mid (
    .clk(clk),
    .a(a),
    .y(y)
  );
endmodule
