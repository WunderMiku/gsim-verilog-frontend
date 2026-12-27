module SameAddrRw (
  input  wire        clk,
  input  wire        we,
  input  wire        re,
  input  wire [4:0]  wa,
  input  wire [4:0]  ra,
  input  wire [31:0] wd,
  output reg  [31:0] rd_old,
  output reg  [31:0] rd_fwd
);
  reg [31:0] mem [0:31];

  always @(posedge clk) begin
    if (we)
      mem[wa] <= wd;

    if (re) begin
      rd_old <= mem[ra];
      rd_fwd <= mem[ra];
      if (we && (ra == wa))
        rd_fwd <= wd;
    end
  end
endmodule
