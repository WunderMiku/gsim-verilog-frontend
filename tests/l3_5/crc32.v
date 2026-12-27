module Crc32 (
  input  wire        clk,
  input  wire        rst_n,
  input  wire        valid,
  input  wire [7:0]  data,
  output reg  [31:0] crc
);
  reg  [31:0] next_crc;
  wire [31:0] unused_inv = ~crc;

  always_comb begin
    logic [31:0] c;
    c = crc ^ {24'd0, data};
    for (int i = 0; i < 8; i = i + 1) begin
      if (c[0])
        c = (c >> 1) ^ 32'hEDB88320;
      else
        c = c >> 1;
    end
    next_crc = c;
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      crc <= 32'hFFFFFFFF;
    end else begin
      if (valid)
        crc <= next_crc;
    end
  end
endmodule
