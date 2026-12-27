module LeafAlu #(parameter W = 8) (
  input  wire         clk,
  input  wire         rst,
  input  wire [W-1:0] a,
  input  wire [W-1:0] b,
  input  wire         op,
  output reg  [W-1:0] y
);
  // Intentional FIRRTL keyword identifiers (valid Verilog-2005) to verify non-top sanitization.
  wire [W-1:0] read = a + b;
  wire [W-1:0] node = a ^ b;

  always @(posedge clk) begin
    if (rst)
      y <= {W{1'b0}};
    else
      y <= op ? read : node;
  end
endmodule

module MidStage #(parameter W = 8) (
  input  wire         clk,
  input  wire         rst,
  input  wire [W-1:0] x,
  input  wire [W-1:0] y,
  input  wire         sel,
  output wire [W-1:0] out
);
  wire [W-1:0] t0;
  LeafAlu #(.W(W)) u_a (
    .clk(clk), .rst(rst), .a(x), .b(y), .op(sel), .y(t0)
  );
  LeafAlu #(.W(W)) u_b (
    .clk(clk), .rst(rst), .a(t0), .b({{(W-1){1'b0}}, sel}), .op(~sel), .y(out)
  );
endmodule

module HierParam (
  input  wire        clk,
  input  wire        rst,
  input  wire [7:0]  a8,
  input  wire [7:0]  b8,
  input  wire [15:0] a16,
  input  wire        sel,
  output wire [7:0]  out8,
  output wire [15:0] out16
);
  wire [7:0] lo_res;
  MidStage #(.W(8)) u_lo (
    .clk(clk), .rst(rst), .x(a8), .y(b8), .sel(sel), .out(lo_res)
  );
  MidStage #(.W(16)) u_hi (
    .clk(clk), .rst(rst), .x(a16), .y({8'hA5, lo_res}), .sel(~sel), .out(out16)
  );
  assign out8 = lo_res;
endmodule
