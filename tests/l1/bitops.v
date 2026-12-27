module BitOps (
  input  wire [15:0] x,
  input  wire [7:0]  y,
  input  wire [3:0]  z,
  input  wire        sel,
  output wire [23:0] packed_out,
  output wire [7:0]  hi_out,
  output wire [7:0]  lo_out,
  output wire [15:0] rep_out
);
  wire [15:0] split_vec;
  assign split_vec = sel ? {x[15:8] + 8'd3, x[7:0] ^ y} : {x[15:8] - 8'd5, x[7:0] + y};

  assign packed_out = {x[7:0], y, z, x[15:12]};
  assign hi_out     = split_vec[15:8] ^ {7'd0, x[3]};
  assign lo_out     = split_vec[7:0];
  assign rep_out    = {4{z}};
endmodule
