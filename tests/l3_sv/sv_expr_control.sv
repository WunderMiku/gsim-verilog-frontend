module SvExprControl (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [7:0]  din,
  input  logic [2:0]  sel,
  input  logic [3:0]  div_in,
  output logic        in_hit,
  output logic [1:0]  cat_code,
  output logic [7:0]  pow_out,
  output logic [7:0]  div_out,
  output logic [7:0]  rem_out,
  output logic [31:0] lanes_out
);
  logic [3:0][7:0] lanes_q;
  logic [3:0][7:0] lanes_d;
  logic [7:0]      denom;
  logic [7:0]      bias;

  assign in_hit = din inside {8'h00, [8'h10:8'h1F], 8'hA5};
  assign denom  = (div_in == 4'd0) ? 8'd1 : {4'd0, div_in};
  assign pow_out = 8'd1 << sel;
  assign div_out = din / denom;
  assign rem_out = din % denom;

  always_comb begin
    unique case (din) inside
      [8'h00:8'h0F]: cat_code = 2'd0;
      [8'h10:8'h7F]: cat_code = 2'd1;
      8'h80, 8'hA5:  cat_code = 2'd2;
      default:       cat_code = 2'd3;
    endcase

    bias = 8'd0;
    bias += 8'(2 ** sel);
    bias ^= 8'(2 ** 3);
    bias &= 8'h3F;

    begin
      logic        lit_b0, lit_b1;
      logic [7:0]  lit_8_0, lit_8_1;
      logic [31:0] lit_32_0, lit_32_1;
      lit_b0   = '0;
      lit_b1   = '1;
      lit_8_0  = '0;
      lit_8_1  = '1;
      lit_32_0 = '0;
      lit_32_1 = '1;
      bias ^= {7'd0, lit_b0} ^ {7'd0, lit_b1};
      bias ^= lit_8_0 ^ (lit_8_1 & 8'h0F);
      bias ^= lit_32_0[7:0] ^ (lit_32_1[7:0] & 8'h10);
    end

    lanes_d = lanes_q;
    foreach (lanes_d[i]) begin
      lanes_d[i] += bias;
      lanes_d[i] ^= {6'd0, cat_code};
    end
  end

  always_ff @(posedge clk) begin
    if (!rst_n) begin
      lanes_q <= '0;
    end else begin
      lanes_q <= lanes_d;
    end
  end

  assign lanes_out = lanes_q;
endmodule
