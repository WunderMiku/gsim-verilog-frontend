module BusPack (
  input  wire [3:0]  in_lo,
  input  wire [3:0]  in_mid,
  input  wire [7:0]  in_hi,
  output wire [15:0] bus_out,
  output wire [15:0] bus_alias
);
  wire [15:0] bus;
  // Pseudo combinational loop at whole-vector granularity; DAG at bit-slice granularity.
  assign bus[3:0]  = in_lo;
  assign bus[7:4]  = bus[3:0] + in_mid;
  assign bus[15:8] = {bus[7:4], bus[3:0]} ^ in_hi;

  wire [15:0] alias_w = bus;
  wire [15:0] unused_w = ~bus;

  assign bus_out   = bus;
  assign bus_alias = alias_w;
endmodule
