module RrArbiter (
  input  wire       clk,
  input  wire       rst_n,
  input  wire       en,
  input  wire [7:0] req,
  output reg  [7:0] grant,
  output reg  [2:0] grant_idx,
  output reg        valid,
  output wire       is_slot0
);
  reg  [2:0] ptr;
  wire [7:0] ptr_oh = 8'd1 << ptr;

  // Individual bit nodes keep ptr_oh consumers as OP_BITS(ptr_oh, i, i),
  // matching GSIM checkPattern1 (dshl(1, ptr) -> ptr == i).
  wire p0 = ptr_oh[0];
  wire p1 = ptr_oh[1];
  wire p2 = ptr_oh[2];
  wire p3 = ptr_oh[3];
  wire p4 = ptr_oh[4];
  wire p5 = ptr_oh[5];
  wire p6 = ptr_oh[6];
  wire p7 = ptr_oh[7];

  wire [7:0] mask = {
    p0 | p1 | p2 | p3 | p4 | p5 | p6 | p7,
    p0 | p1 | p2 | p3 | p4 | p5 | p6,
    p0 | p1 | p2 | p3 | p4 | p5,
    p0 | p1 | p2 | p3 | p4,
    p0 | p1 | p2 | p3,
    p0 | p1 | p2,
    p0 | p1,
    p0
  };

  wire [7:0] req_hi = req & mask;
  wire       any_hi = |req_hi;
  wire [7:0] req_sel = any_hi ? req_hi : req;

  reg [7:0] next_grant;
  reg [2:0] next_idx;
  reg       next_valid;

  always_comb begin
    next_grant = 8'd0;
    next_idx   = 3'd0;
    next_valid = 1'b0;
    if (req_sel[0]) begin
      next_grant = 8'b0000_0001; next_idx = 3'd0; next_valid = 1'b1;
    end else if (req_sel[1]) begin
      next_grant = 8'b0000_0010; next_idx = 3'd1; next_valid = 1'b1;
    end else if (req_sel[2]) begin
      next_grant = 8'b0000_0100; next_idx = 3'd2; next_valid = 1'b1;
    end else if (req_sel[3]) begin
      next_grant = 8'b0000_1000; next_idx = 3'd3; next_valid = 1'b1;
    end else if (req_sel[4]) begin
      next_grant = 8'b0001_0000; next_idx = 3'd4; next_valid = 1'b1;
    end else if (req_sel[5]) begin
      next_grant = 8'b0010_0000; next_idx = 3'd5; next_valid = 1'b1;
    end else if (req_sel[6]) begin
      next_grant = 8'b0100_0000; next_idx = 3'd6; next_valid = 1'b1;
    end else if (req_sel[7]) begin
      next_grant = 8'b1000_0000; next_idx = 3'd7; next_valid = 1'b1;
    end
  end

  // Concatenation equality matches GSIM checkPattern2.
  assign is_slot0 = ({valid, grant_idx} == 4'b1000);

  always @(posedge clk) begin
    if (!rst_n) begin
      ptr       <= 3'd0;
      grant     <= 8'd0;
      grant_idx <= 3'd0;
      valid     <= 1'b0;
    end else if (en) begin
      grant     <= next_grant;
      grant_idx <= next_idx;
      valid     <= next_valid;
      if (next_valid)
        ptr <= next_idx + 3'd1;
    end
  end
endmodule
