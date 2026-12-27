module NegInout (
  input  wire       oe,
  input  wire [7:0] d_out,
  inout  wire [7:0] io_bus,
  output wire [7:0] d_in
);
  assign io_bus = oe ? d_out : 8'h00;
  assign d_in   = io_bus;
endmodule
