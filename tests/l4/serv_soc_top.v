module ServSoc (
  input  wire        clk,
  input  wire        i_rst,
  input  wire        load_we,
  input  wire [11:0] load_addr,
  input  wire [31:0] load_data,
  input  wire        rf_clr_we,
  input  wire [8:0]  rf_clr_addr,
  output wire [31:0] o_ibus_adr,
  output wire        o_ibus_cyc,
  output wire        o_ibus_ack,
  output wire [31:0] o_dbus_adr,
  output wire [31:0] o_dbus_dat,
  output wire [3:0]  o_dbus_sel,
  output wire        o_dbus_we,
  output wire        o_dbus_cyc,
  output wire        o_dbus_ack,
  output reg  [31:0] o_tohost,
  output reg         o_tohost_valid
);
  // Zero-modified upstream serv_synth_wrapper (WITH_CSR=0, RF_WIDTH=2, RESET_STRATEGY="MINI")
  wire [31:0] ibus_adr;
  wire        ibus_cyc;
  reg  [31:0] ibus_rdt;
  reg         ibus_ack;

  wire [31:0] dbus_adr;
  wire [31:0] dbus_dat;
  wire [3:0]  dbus_sel;
  wire        dbus_we;
  wire        dbus_cyc;
  reg  [31:0] dbus_rdt;
  reg         dbus_ack;

  wire [8:0]  rf_waddr;
  wire [1:0]  rf_wdata;
  wire        rf_wen;
  wire [8:0]  rf_raddr;
  wire [1:0]  rf_rdata;

  serv_synth_wrapper #(
    .PRE_REGISTER(1),
    .RESET_STRATEGY("MINI"),
    .WITH_CSR(0),
    .RF_WIDTH(2)
  ) u_cpu (
    .clk         (clk),
    .i_rst       (i_rst),
    .i_timer_irq (1'b0),
    .o_ibus_adr  (ibus_adr),
    .o_ibus_cyc  (ibus_cyc),
    .i_ibus_rdt  (ibus_rdt),
    .i_ibus_ack  (ibus_ack),
    .o_dbus_adr  (dbus_adr),
    .o_dbus_dat  (dbus_dat),
    .o_dbus_sel  (dbus_sel),
    .o_dbus_we   (dbus_we),
    .o_dbus_cyc  (dbus_cyc),
    .i_dbus_rdt  (dbus_rdt),
    .i_dbus_ack  (dbus_ack),
    .o_waddr     (rf_waddr),
    .o_wdata     (rf_wdata),
    .o_wen       (rf_wen),
    .o_raddr     (rf_raddr),
    .i_rdata     (rf_rdata)
  );

  // 2-state register file SRAM (512 x 2-bit), matching serv_rf_ram.v x0 gating
  reg [1:0] rf_mem [0:511];
  reg [1:0] rf_rd_q;
  reg       rf_zero_q;

  wire [8:0] rf_waddr_mux = i_rst ? rf_clr_addr : rf_waddr;
  wire [1:0] rf_wdata_mux = i_rst ? 2'b00       : rf_wdata;
  wire       rf_wen_mux   = i_rst ? rf_clr_we   : rf_wen;

  always @(posedge clk) begin
    if (rf_wen_mux)
      rf_mem[rf_waddr_mux] <= rf_wdata_mux;
    rf_rd_q   <= rf_mem[rf_raddr];
    rf_zero_q <= !(|rf_raddr[8:4]);
  end
  assign rf_rdata = rf_rd_q & ~{2{rf_zero_q}};

  // 16KB unified Wishbone SRAM (4096 x 32-bit) + 0x8000_0000 tohost MMIO
  reg [31:0] sys_mem [0:4095];

  wire        is_tohost  = (dbus_adr == 32'h8000_0000);
  wire        dbus_fire  = (!i_rst) && dbus_cyc && (!dbus_ack);
  wire        ibus_fire  = (!i_rst) && ibus_cyc && (!ibus_ack);
  wire        mem_we     = i_rst ? load_we   : (dbus_fire && dbus_we && !is_tohost);
  wire [11:0] mem_waddr  = i_rst ? load_addr : dbus_adr[13:2];
  wire [31:0] mem_wdata  = i_rst ? load_data : dbus_dat;
  wire [3:0]  mem_wsel   = i_rst ? 4'b1111   : dbus_sel;

  always @(posedge clk) begin
    if (mem_we) begin
      if (mem_wsel[0]) sys_mem[mem_waddr][7:0]   <= mem_wdata[7:0];
      if (mem_wsel[1]) sys_mem[mem_waddr][15:8]  <= mem_wdata[15:8];
      if (mem_wsel[2]) sys_mem[mem_waddr][23:16] <= mem_wdata[23:16];
      if (mem_wsel[3]) sys_mem[mem_waddr][31:24] <= mem_wdata[31:24];
    end

    if (i_rst) begin
      ibus_ack       <= 1'b0;
      ibus_rdt       <= 32'd0;
      dbus_ack       <= 1'b0;
      dbus_rdt       <= 32'd0;
      o_tohost       <= 32'd0;
      o_tohost_valid <= 1'b0;
    end else begin
      ibus_ack <= ibus_fire;
      if (ibus_fire)
        ibus_rdt <= sys_mem[ibus_adr[13:2]];

      dbus_ack <= dbus_fire;
      if (dbus_fire) begin
        if (dbus_we && is_tohost) begin
          o_tohost       <= dbus_dat;
          o_tohost_valid <= 1'b1;
        end else if (!dbus_we) begin
          dbus_rdt <= is_tohost ? o_tohost : sys_mem[dbus_adr[13:2]];
        end
      end
    end
  end

  assign o_ibus_adr = ibus_adr;
  assign o_ibus_cyc = ibus_cyc;
  assign o_ibus_ack = ibus_ack;
  assign o_dbus_adr = dbus_adr;
  assign o_dbus_dat = dbus_dat;
  assign o_dbus_sel = dbus_sel;
  assign o_dbus_we  = dbus_we;
  assign o_dbus_cyc = dbus_cyc;
  assign o_dbus_ack = dbus_ack;
endmodule
