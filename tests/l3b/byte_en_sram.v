module ByteEnSram (
  input  wire        clk,
  input  wire        rst,
  input  wire        we,
  input  wire [3:0]  be,
  input  wire [3:0]  waddr,
  input  wire [31:0] wdata,
  input  wire        re,
  input  wire [3:0]  raddr,
  output reg  [31:0] rdata
);
  reg [31:0] mem [0:15];

  always @(posedge clk) begin
    if (we) begin
      if (be[0]) mem[waddr][7:0]   <= wdata[7:0];
      if (be[1]) mem[waddr][15:8]  <= wdata[15:8];
      if (be[2]) mem[waddr][23:16] <= wdata[23:16];
      if (be[3]) mem[waddr][31:24] <= wdata[31:24];
    end
  end

  always @(posedge clk) begin
    if (rst)
      rdata <= 32'd0;
    else if (re)
      rdata <= mem[raddr];
  end
endmodule
