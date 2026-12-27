module RegFile3R1W (
  input  wire        clk,
  input  wire        we,
  input  wire [3:0]  waddr,
  input  wire [31:0] wdata,
  input  wire [3:0]  raddr0,
  input  wire [3:0]  raddr1,
  input  wire [3:0]  raddr2,
  output wire [31:0] rdata0,
  output wire [31:0] rdata1,
  output wire [31:0] rdata2
);
  reg [31:0] rf [0:15];

  always @(posedge clk) begin
    if (we && (waddr != 4'd0))
      rf[waddr] <= wdata;
  end

  assign rdata0 = (raddr0 == 4'd0) ? 32'd0 : rf[raddr0];
  assign rdata1 = (raddr1 == 4'd0) ? 32'd0 : rf[raddr1];
  assign rdata2 = (raddr2 == 4'd0) ? 32'd0 : rf[raddr2];
endmodule
