module IbexSoc (
  input  logic        clk,
  input  logic        i_rst,
  input  logic        load_we,
  input  logic [11:0] load_addr,
  input  logic [31:0] load_data,
  output logic        o_instr_req,
  output logic [31:0] o_instr_addr,
  output logic        o_instr_rvalid,
  output logic        o_data_req,
  output logic        o_data_we,
  output logic [3:0]  o_data_be,
  output logic [31:0] o_data_addr,
  output logic [31:0] o_data_wdata,
  output logic        o_data_rvalid,
  output logic [31:0] o_tohost,
  output logic        o_tohost_valid
);
  import ibex_pkg::*;

  logic rst_ni;
  assign rst_ni = !i_rst;

  // Instruction OBI bus
  logic        instr_req;
  logic        instr_gnt;
  logic        instr_rvalid;
  logic [31:0] instr_addr;
  logic [31:0] instr_rdata;

  // Data OBI bus
  logic        data_req;
  logic        data_gnt;
  logic        data_rvalid;
  logic        data_we;
  logic [3:0]  data_be;
  logic [31:0] data_addr;
  logic [31:0] data_wdata;
  logic [31:0] data_rdata;

  // Register file signals
  logic        dummy_instr_id;
  logic        dummy_instr_wb;
  logic [4:0]  rf_raddr_a;
  logic [4:0]  rf_raddr_b;
  logic [4:0]  rf_waddr_wb;
  logic        rf_we_wb;
  logic [31:0] rf_wdata_wb;
  logic [31:0] rf_rdata_a;
  logic [31:0] rf_rdata_b;
  logic [ibex_cheriot_pkg::REGCAP_W-1:0] rf_wcap_unused;
  logic [ibex_cheriot_pkg::REGCAP_W-1:0] rf_rcap_a_unused;
  logic [ibex_cheriot_pkg::REGCAP_W-1:0] rf_rcap_b_unused;

  // Unused outputs from core
  logic [IC_NUM_WAYS-1:0] unused_ic_tag_req;
  logic                   unused_ic_tag_write;
  logic [IC_INDEX_W-1:0]  unused_ic_tag_addr;
  logic [IC_TAG_SIZE-1:0] unused_ic_tag_wdata;
  logic [IC_NUM_WAYS-1:0] unused_ic_data_req;
  logic                   unused_ic_data_write;
  logic [IC_INDEX_W-1:0]  unused_ic_data_addr;
  logic [IC_LINE_SIZE-1:0] unused_ic_data_wdata;
  logic                   unused_ic_scr_key_req;
  logic                   unused_data_tag;
  logic                   unused_irq_pending;
  crash_dump_t            unused_crash_dump;
  logic                   unused_double_fault;
  logic                   unused_alert_minor;
  logic                   unused_alert_major_int;
  logic                   unused_alert_major_bus;
  ibex_mubi_t             unused_core_busy;

  // Zero-modified upstream ibex_core (minimal RV32I configuration)
  ibex_core #(
    .BaseIsa         (BaseIsaRV32I),
    .PMPEnable       (1'b0),
    .RV32E           (1'b0),
    .RV32M           (RV32MSlow),
    .RV32B           (RV32BNone),
    .RV32ZC          (RV32Zca),
    .BranchTargetALU (1'b0),
    .WritebackStage  (1'b0),
    .ICache          (1'b0),
    .ICacheECC       (1'b0),
    .BranchPredictor (1'b0),
    .DbgTriggerEn    (1'b0),
    .SecureIbex      (1'b0),
    .DummyInstructions(1'b0),
    .RegFileECC      (1'b0),
    .MemECC          (1'b0)
  ) u_core (
    .clk_i                  (clk),
    .rst_ni                 (rst_ni),
    .hart_id_i              (32'd0),
    .boot_addr_i            (32'h0000_0000),
    .cheriot_enable_i       (IbexMuBiOff),

    .instr_req_o            (instr_req),
    .instr_gnt_i            (instr_gnt),
    .instr_rvalid_i         (instr_rvalid),
    .instr_addr_o           (instr_addr),
    .instr_rdata_i          (instr_rdata),
    .instr_err_i            (1'b0),

    .data_req_o             (data_req),
    .data_gnt_i             (data_gnt),
    .data_rvalid_i          (data_rvalid),
    .data_we_o              (data_we),
    .data_be_o              (data_be),
    .data_addr_o            (data_addr),
    .data_wdata_o           (data_wdata),
    .data_tag_o             (unused_data_tag),
    .data_rdata_i           (data_rdata),
    .data_tag_i             (1'b0),
    .data_err_i             (1'b0),

    .dummy_instr_id_o       (dummy_instr_id),
    .dummy_instr_wb_o       (dummy_instr_wb),
    .rf_raddr_a_o           (rf_raddr_a),
    .rf_raddr_b_o           (rf_raddr_b),
    .rf_waddr_wb_o          (rf_waddr_wb),
    .rf_we_wb_o             (rf_we_wb),
    .rf_wdata_wb_ecc_o      (rf_wdata_wb),
    .rf_rdata_a_ecc_i       (rf_rdata_a),
    .rf_rdata_b_ecc_i       (rf_rdata_b),
    .rf_wcap_ecc_wb_o       (rf_wcap_unused),
    .rf_rcap_a_ecc_i        ('0),
    .rf_rcap_b_ecc_i        ('0),

    .ic_tag_req_o           (unused_ic_tag_req),
    .ic_tag_write_o         (unused_ic_tag_write),
    .ic_tag_addr_o          (unused_ic_tag_addr),
    .ic_tag_wdata_o         (unused_ic_tag_wdata),
    .ic_tag_rdata_i         ('{default: '0}),
    .ic_data_req_o          (unused_ic_data_req),
    .ic_data_write_o        (unused_ic_data_write),
    .ic_data_addr_o         (unused_ic_data_addr),
    .ic_data_wdata_o        (unused_ic_data_wdata),
    .ic_data_rdata_i        ('{default: '0}),
    .ic_scr_key_valid_i     (1'b0),
    .ic_scr_key_req_o       (unused_ic_scr_key_req),

    .irq_software_i         (1'b0),
    .irq_timer_i            (1'b0),
    .irq_external_i         (1'b0),
    .irq_fast_i             (15'd0),
    .irq_nm_i               (1'b0),
    .irq_pending_o          (unused_irq_pending),

    .debug_req_i            (1'b0),
    .crash_dump_o           (unused_crash_dump),
    .double_fault_seen_o    (unused_double_fault),

    .fetch_enable_i         (IbexMuBiOn),
    .mcounteren_writable_i  (IbexMuBiOff),
    .alert_minor_o          (unused_alert_minor),
    .alert_major_internal_o (unused_alert_major_int),
    .alert_major_bus_o      (unused_alert_major_bus),
    .core_busy_o            (unused_core_busy)
  );

  ibex_register_file_ff #(
    .BaseIsa           (BaseIsaRV32I),
    .RV32E             (1'b0),
    .DataWidth         (32),
    .DummyInstructions (1'b0)
  ) u_regfile (
    .clk_i            (clk),
    .rst_ni           (rst_ni),
    .test_en_i        (1'b0),
    .dummy_instr_id_i (dummy_instr_id),
    .dummy_instr_wb_i (dummy_instr_wb),
    .cheriot_enable_i (IbexMuBiOff),
    .raddr_a_i        (rf_raddr_a),
    .rdata_a_o        (rf_rdata_a),
    .rcap_a_o         (rf_rcap_a_unused),
    .raddr_b_i        (rf_raddr_b),
    .rdata_b_o        (rf_rdata_b),
    .rcap_b_o         (rf_rcap_b_unused),
    .waddr_a_i        (rf_waddr_wb),
    .wdata_a_i        (rf_wdata_wb),
    .wcap_a_i         ('0),
    .we_a_i           (rf_we_wb)
  );

  // 16KB unified OBI SRAM (4096 x 32-bit) + 0x8000_0000 tohost MMIO
  logic [31:0] sys_mem [0:4095];

  logic        is_tohost;
  logic        mem_we;
  logic [11:0] mem_waddr;
  logic [31:0] mem_wdata;
  logic [3:0]  mem_wsel;

  assign instr_gnt = instr_req && (!i_rst);
  assign data_gnt  = data_req  && (!i_rst);
  assign is_tohost = (data_addr == 32'h8000_0000);
  assign mem_we    = i_rst ? load_we   : (data_req && data_we && !is_tohost);
  assign mem_waddr = i_rst ? load_addr : data_addr[13:2];
  assign mem_wdata = i_rst ? load_data : data_wdata;
  assign mem_wsel  = i_rst ? 4'b1111   : data_be;

  always_ff @(posedge clk) begin
    if (mem_we) begin
      if (mem_wsel[0]) sys_mem[mem_waddr][7:0]   <= mem_wdata[7:0];
      if (mem_wsel[1]) sys_mem[mem_waddr][15:8]  <= mem_wdata[15:8];
      if (mem_wsel[2]) sys_mem[mem_waddr][23:16] <= mem_wdata[23:16];
      if (mem_wsel[3]) sys_mem[mem_waddr][31:24] <= mem_wdata[31:24];
    end

    if (i_rst) begin
      instr_rvalid   <= 1'b0;
      instr_rdata    <= 32'd0;
      data_rvalid    <= 1'b0;
      data_rdata     <= 32'd0;
      o_tohost       <= 32'd0;
      o_tohost_valid <= 1'b0;
    end else begin
      instr_rvalid <= instr_req;
      if (instr_req)
        instr_rdata <= sys_mem[instr_addr[13:2]];

      data_rvalid <= data_req;
      if (data_req) begin
        if (data_we && is_tohost) begin
          o_tohost       <= data_wdata;
          o_tohost_valid <= 1'b1;
        end else if (!data_we) begin
          data_rdata <= is_tohost ? o_tohost : sys_mem[data_addr[13:2]];
        end
      end
    end
  end

  assign o_instr_req    = instr_req;
  assign o_instr_addr   = instr_addr;
  assign o_instr_rvalid = instr_rvalid;
  assign o_data_req     = data_req;
  assign o_data_we      = data_we;
  assign o_data_be      = data_be;
  assign o_data_addr    = data_addr;
  assign o_data_wdata   = data_wdata;
  assign o_data_rvalid  = data_rvalid;
endmodule
