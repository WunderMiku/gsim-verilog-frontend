module SyncFifo #(
  parameter DEPTH = 16,
  parameter WIDTH = 32,
  parameter AW = 4
) (
  input  wire             clk,
  input  wire             rst_n,
  input  wire             push,
  input  wire             pop,
  input  wire [WIDTH-1:0] din,
  output reg  [WIDTH-1:0] dout,
  output wire [AW:0]      count_out,
  output wire             full,
  output wire             empty,
  output wire             mid_state
);
  reg [WIDTH-1:0] mem [0:DEPTH-1];
  reg [AW-1:0]    wptr;
  reg [AW-1:0]    rptr;
  reg [AW:0]      cnt;

  assign full      = (cnt == DEPTH[AW:0]);
  assign empty     = (cnt == 0);
  assign count_out = cnt;
  assign mid_state = ({full, empty} == 2'b00);

  wire do_push = push && (!full || pop);
  wire do_pop  = pop && !empty;

  always @(posedge clk) begin
    if (!rst_n) begin
      wptr <= 0;
      rptr <= 0;
      cnt  <= 0;
      dout <= 0;
    end else begin
      if (do_push) begin
        mem[wptr] <= din;
        wptr <= wptr + 1'b1;
      end
      if (do_pop) begin
        dout <= mem[rptr];
        rptr <= rptr + 1'b1;
      end
      if (do_push && !do_pop)
        cnt <= cnt + 1'b1;
      else if (!do_push && do_pop)
        cnt <= cnt - 1'b1;
    end
  end
endmodule
