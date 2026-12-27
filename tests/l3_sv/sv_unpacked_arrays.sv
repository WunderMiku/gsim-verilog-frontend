module ArrXformSub (
  input  logic [7:0] in_arr  [0:3],
  output logic [7:0] out_arr [0:3]
);
  always_comb begin
    for (int i = 0; i < 4; i++) begin
      out_arr[i] = in_arr[3 - i] ^ 8'h3C;
    end
  end
endmodule

module SvUnpackedArrays (
  input  logic       clk,
  input  logic       rst_n,
  input  logic       we,
  input  logic       row,
  input  logic [1:0] idx,
  input  logic [7:0] din,
  output logic [7:0] lut_out,
  output logic [7:0] mat_out,
  output logic [7:0] grid_out,
  output logic [7:0] sub_out,
  output logic [7:0] init_out,
  output logic [7:0] ff_out
);
  localparam logic [7:0] LUT [0:3] = '{8'h10, 8'h25, 8'h4A, 8'h9F};
  localparam logic [7:0] MAT [0:1][0:3] = '{
    '{8'h01, 8'h02, 8'h03, 8'h04},
    '{8'hA0, 8'hB1, 8'hC2, 8'hD3}
  };

  logic [7:0] init_arr [0:3] = '{8'h11, 8'h22, 8'h33, 8'h44};
  logic [7:0] ff_arr   [0:3];
  logic [7:0] comb_arr [0:3];
  logic [7:0] copy_arr [0:3];
  logic [7:0] sub_arr  [0:3];
  logic [7:0] grid     [0:1][0:3];

  always_comb begin
    comb_arr = '{din, din + 8'd1, din ^ 8'h55, LUT[2]};
    if (we) begin
      comb_arr[idx] += MAT[1][3][7:0];
    end
    copy_arr = comb_arr;
    foreach (grid[r, c]) begin
      grid[r][c] = copy_arr[c] ^ MAT[r][c];
    end
    if (we) begin
      grid[row][idx] ^= ff_arr[idx];
    end
  end

  ArrXformSub u_sub (
    .in_arr  (copy_arr),
    .out_arr (sub_arr)
  );

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      ff_arr <= '{default: 8'h00};
    end else if (we) begin
      ff_arr[idx] <= din ^ sub_arr[idx];
    end
  end

  logic [2:0][7:0] split_q;
  for (genvar g = 0; g < 3; g++) begin : g_split_regs
    always_ff @(posedge clk) begin
      if (!rst_n) begin
        split_q[g] <= 8'h00;
      end else if (we && (idx == g[1:0])) begin
        split_q[g] <= din ^ (8'hA5 + 8'(g));
      end
    end
  end

  assign lut_out  = LUT[idx];
  assign mat_out  = MAT[row][idx];
  assign grid_out = grid[row][idx];
  assign sub_out  = sub_arr[idx];
  assign init_out = init_arr[idx];
  assign ff_out   = ff_arr[idx] ^ ((idx < 2'd3) ? split_q[idx] : 8'h00);
endmodule
