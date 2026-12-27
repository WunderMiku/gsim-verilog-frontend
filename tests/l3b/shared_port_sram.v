module SharedPortSram (
  input  wire        clk,
  input  wire        wr_en1,
  input  wire        wr_en2,
  input  wire        wr_en3,
  input  wire [3:0]  wr_addr1,
  input  wire [3:0]  wr_addr2,
  input  wire [3:0]  wr_addr3,
  input  wire [15:0] wr_data,
  input  wire [3:0]  rd_addr,
  output reg  [31:0] rd_data
);
  // Matches Yosys tests/memories/shared_ports.v mutually exclusive overlapping partial writes
  reg [31:0] mem [0:15];

  always @(posedge clk) begin
    if (wr_en1)
      mem[wr_addr1][15:0] <= wr_data;
    else if (wr_en2)
      mem[wr_addr2][23:8] <= wr_data;
    else if (wr_en3)
      mem[wr_addr3][31:16] <= wr_data;
    rd_data <= mem[rd_addr];
  end
endmodule
