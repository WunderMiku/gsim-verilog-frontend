module SyncFsm (
  input  wire       clk,
  input  wire       rst,
  input  wire       start,
  input  wire [7:0] data_in,
  output wire [1:0] state_out,
  output wire [7:0] acc_out,
  output wire       done
);
  localparam [1:0] S_IDLE = 2'd0;
  localparam [1:0] S_LOAD = 2'd1;
  localparam [1:0] S_RUN  = 2'd2;
  localparam [1:0] S_DONE = 2'd3;

  reg [1:0] state;
  reg [1:0] next_state;
  reg [7:0] acc;
  // Intentionally unused register and alias wire to test GSIM optimization passes.
  reg [7:0] dead_reg;
  wire [7:0] alias_acc;

  always @(*) begin
    next_state = state;
    case (state)
      S_IDLE: begin
        if (start)
          next_state = S_LOAD;
        else
          next_state = S_IDLE;
      end
      S_LOAD: next_state = S_RUN;
      S_RUN: begin
        if (acc >= 8'd200)
          next_state = S_DONE;
        else
          next_state = S_RUN;
      end
      S_DONE: begin
        if (start)
          next_state = S_LOAD;
        else
          next_state = S_IDLE;
      end
      default: next_state = S_IDLE;
    endcase
  end

  always @(posedge clk) begin
    if (rst) begin
      state    <= S_IDLE;
      acc      <= 8'd0;
      dead_reg <= 8'hFF;
    end else begin
      state    <= next_state;
      dead_reg <= dead_reg + 8'd3;
      case (state)
        S_IDLE: acc <= 8'd0;
        S_LOAD: acc <= data_in;
        S_RUN:  acc <= acc + data_in + 8'd17;
        S_DONE: acc <= acc;
        default: acc <= 8'd0;
      endcase
    end
  end

  assign alias_acc = acc;
  assign state_out = state;
  assign acc_out   = alias_acc;
  assign done      = (state == S_DONE);
endmodule
