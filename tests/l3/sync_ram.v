module SyncRam (
  input  wire        clk,
  input  wire        rst,
  input  wire        we,
  input  wire        re,
  input  wire [5:0]  addr,
  input  wire [31:0] wdata,
  output reg  [31:0] rdata
);
  // Intentionally named `mem` (FIRRTL keyword) to verify sanitization.
  reg [31:0] mem [0:63];

  always @(posedge clk) begin
    if (we)
      mem[addr] <= wdata;
  end

  always @(posedge clk) begin
    if (rst)
      rdata <= 32'd0;
    else if (re)
      rdata <= mem[addr];
  end
endmodule
