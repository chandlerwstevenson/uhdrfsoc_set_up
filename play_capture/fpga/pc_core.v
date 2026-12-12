// pc_core.v -- play-and-capture core for the ZCU111 RF data converters.
//
// One start event plays a waveform from the TX memory to the DAC streams and,
// in the same clock cycle, starts writing the ADC stream into the RX memory,
// so the TX-to-RX delay is fixed for a given bitstream and converter setup.
//
// Memories: 2^AW words of 32*S bits (S complex samples per word and per
// fabric clock). With S = 4 and AW = 16: 128-bit words, 1 MiB per memory,
// 262144 samples. The PS reads and writes them through AXI BRAM controllers
// (port A, PS clock); this core uses port B on the converter fabric clock.
// The BRAM interface attributes below state MEM_SIZE/MEM_WIDTH for S = 4,
// AW = 16: change them with S or AW.
//
// Sample format in both memories: S complex samples per word, sample k in
// bits [32k +: 32] as {Q, I}, each signed 16 bit. In numpy: view the bytes as
// int16 and take I + jQ from consecutive pairs. This is the RF-DAC I/Q input
// format (I and Q interleaved, I first); the ADC I and Q streams (IP slices
// 0 = I and 1 = Q) are merged into the same layout.
//
// Control and status are AXI GPIO registers in the PS clock domain:
//   ctrl[0]    start: a rising edge starts a run
//   ctrl[1]    tx_loop: replay the waveform until the capture ends
//   ctrl[2]    abort (level): stop playing and capturing
//   ctrl[3]    tx_enable: 0 = the DACs get zeros
//   ctrl[7:4]  dac_mask: per DAC stream, 1 = play the waveform, 0 = zeros
//   ctrl[31]   mmcm_reset: passed out to reset the fabric-clock MMCM
//   tx_len, rx_len: run lengths in words (S samples each), 1 .. 2^AW
//              (larger values are clamped; 0 = that side idle)
//   status[0]  busy           status[1]  done (sticky until the next start)
//   status[2]  DAC tready now status[3]  ADC tvalid now (I and Q)
//   status[4]  a DAC stall (tready low) while playing, this run
//   status[5]  an ADC gap (tvalid low) while capturing, this run
//   status[15:8] run counter  status[16] fabric MMCM locked
//   status[17] tx_len clamped status[18] rx_len clamped
//   ts_lo, ts_hi: fabric-clock cycle count at the last start (64 bit)
//
// Timing: TX words reach the DAC stream RLAT + 1 cycles after the start; the
// first RX word is the ADC beat that arrived 1 cycle after the start. Both are
// fixed; software measures the total TX-to-RX delay, converters included.
`timescale 1ns / 1ps
`default_nettype none

module pc_core #(
    parameter integer S  = 4,
    parameter integer AW = 16,
    // byte-address bits below the word address, log2(4*S): derived, keep
    parameter integer BW = (S == 1) ? 2 : (S == 2) ? 3 : (S == 4) ? 4 : (S == 8) ? 5 : 6
) (
    // ---- converter fabric clock domain
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 clk CLK" *)
    (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF m_axis_dac0:m_axis_dac1:m_axis_dac2:m_axis_dac3:s_axis_adc_i:s_axis_adc_q, ASSOCIATED_RESET rstn" *)
    input  wire              clk,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 rstn RST" *)
    (* X_INTERFACE_PARAMETER = "POLARITY ACTIVE_LOW" *)
    input  wire              rstn,

    output wire [32*S-1:0]   m_axis_dac0_tdata,
    output wire              m_axis_dac0_tvalid,
    input  wire              m_axis_dac0_tready,
    output wire [32*S-1:0]   m_axis_dac1_tdata,
    output wire              m_axis_dac1_tvalid,
    input  wire              m_axis_dac1_tready,
    output wire [32*S-1:0]   m_axis_dac2_tdata,
    output wire              m_axis_dac2_tvalid,
    input  wire              m_axis_dac2_tready,
    output wire [32*S-1:0]   m_axis_dac3_tdata,
    output wire              m_axis_dac3_tvalid,
    input  wire              m_axis_dac3_tready,

    input  wire [16*S-1:0]   s_axis_adc_i_tdata,
    input  wire              s_axis_adc_i_tvalid,
    output wire              s_axis_adc_i_tready,
    input  wire [16*S-1:0]   s_axis_adc_q_tdata,
    input  wire              s_axis_adc_q_tvalid,
    output wire              s_axis_adc_q_tready,

    // ---- control, PS clock domain
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 ctl_clk CLK" *)
    input  wire              ctl_clk,
    input  wire [31:0]       ctrl,
    input  wire [31:0]       tx_len,
    input  wire [31:0]       rx_len,
    output wire [31:0]       status,
    output wire [31:0]       ts_lo,
    output wire [31:0]       ts_hi,
    input  wire              mmcm_locked,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 mmcm_reset RST" *)
    (* X_INTERFACE_PARAMETER = "POLARITY ACTIVE_HIGH" *)
    output wire              mmcm_reset,

    // ---- TX memory, PS side (AXI BRAM controller, byte addresses)
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM CLK" *)
    (* X_INTERFACE_MODE = "Slave" *)
    (* X_INTERFACE_PARAMETER = "MASTER_TYPE BRAM_CTRL, MEM_ECC NONE, MEM_SIZE 1048576, MEM_WIDTH 128, READ_WRITE_MODE READ_WRITE, READ_LATENCY 2" *)
    input  wire              tx_bram_clk,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM RST" *)
    input  wire              tx_bram_rst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM EN" *)
    input  wire              tx_bram_en,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM WE" *)
    input  wire [4*S-1:0]    tx_bram_we,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM ADDR" *)
    input  wire [AW+BW-1:0]  tx_bram_addr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM DIN" *)
    input  wire [32*S-1:0]   tx_bram_din,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 TX_BRAM DOUT" *)
    output wire [32*S-1:0]   tx_bram_dout,

    // ---- RX memory, PS side (AXI BRAM controller, byte addresses)
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM CLK" *)
    (* X_INTERFACE_MODE = "Slave" *)
    (* X_INTERFACE_PARAMETER = "MASTER_TYPE BRAM_CTRL, MEM_ECC NONE, MEM_SIZE 1048576, MEM_WIDTH 128, READ_WRITE_MODE READ_WRITE, READ_LATENCY 2" *)
    input  wire              rx_bram_clk,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM RST" *)
    input  wire              rx_bram_rst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM EN" *)
    input  wire              rx_bram_en,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM WE" *)
    input  wire [4*S-1:0]    rx_bram_we,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM ADDR" *)
    input  wire [AW+BW-1:0]  rx_bram_addr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM DIN" *)
    input  wire [32*S-1:0]   rx_bram_din,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 RX_BRAM DOUT" *)
    output wire [32*S-1:0]   rx_bram_dout
);
    localparam integer DW   = 32 * S;
    localparam integer LW   = AW + 1;        // length counters hold 2^AW
    localparam integer RLAT = 3;             // TX memory port B read latency
    localparam [LW-1:0] NMAX = 1 << AW;

    assign mmcm_reset = ctrl[31];

    // ------------------------------------------------------------------
    // Control into the fabric clock. Software sets the lengths and mode bits
    // before the start edge and holds them during a run, so per-bit
    // synchronisers are enough.
    // ------------------------------------------------------------------
    localparam integer CW = 8 + 2 * LW;
    wire [CW-1:0] ctl_f;
    xpm_cdc_array_single #(
        .DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0),
        .SRC_INPUT_REG(1), .WIDTH(CW)
    ) u_ctl_sync (
        .src_clk(ctl_clk),
        .src_in({ctrl[7:0], tx_len[LW-1:0], rx_len[LW-1:0]}),
        .dest_clk(clk),
        .dest_out(ctl_f)
    );
    wire          start_lvl = ctl_f[2 * LW + 0];
    wire          tx_loop   = ctl_f[2 * LW + 1];
    wire          abort     = ctl_f[2 * LW + 2];
    wire          tx_enable = ctl_f[2 * LW + 3];
    wire [3:0]    dac_mask  = ctl_f[2 * LW + 7 : 2 * LW + 4];
    wire [LW-1:0] txl_in    = ctl_f[2 * LW - 1 : LW];
    wire [LW-1:0] rxl_in    = ctl_f[LW - 1 : 0];
    // lengths with bits above LW are reported (status[18:17]); software
    // must keep them within 2^AW
    wire          tx_big    = |tx_len[31:LW];
    wire          rx_big    = |rx_len[31:LW];
    reg  [LW-1:0] txl, rxl;
    always @(posedge clk) begin
        txl <= (txl_in > NMAX) ? NMAX : txl_in;
        rxl <= (rxl_in > NMAX) ? NMAX : rxl_in;
    end

    reg start_d;
    always @(posedge clk) start_d <= rstn ? start_lvl : 1'b1;
    wire start_p = start_lvl & ~start_d;

    // ------------------------------------------------------------------
    // Run state
    // ------------------------------------------------------------------
    reg [AW-1:0] tx_addr, rx_addr;
    reg [LW-1:0] tx_left, rx_left;    // words left after this one
    reg          tx_on, rx_on, done, busy_d;
    reg [7:0]    runs;
    reg [3:0]    mask_r;
    reg [63:0]   cycles, ts;
    wire         busy    = tx_on | rx_on;
    wire         rx_last = rx_on && (rx_left == 0);

    always @(posedge clk) begin
        if (!rstn) begin
            tx_on <= 1'b0; rx_on <= 1'b0; done <= 1'b0; busy_d <= 1'b0;
            runs <= 8'd0; mask_r <= 4'd0; cycles <= 64'd0; ts <= 64'd0;
            tx_addr <= 0; rx_addr <= 0; tx_left <= 0; rx_left <= 0;
        end else begin
            cycles <= cycles + 1'b1;
            busy_d <= busy;
            if (busy_d && !busy) done <= 1'b1;

            // TX: read the memory sequentially; loop while the capture runs
            if (tx_on) begin
                if (tx_left == 0) begin
                    if (tx_loop && rx_on && !rx_last) begin
                        tx_addr <= 0;
                        tx_left <= txl - 1'b1;
                    end else begin
                        tx_on <= 1'b0;
                    end
                end else begin
                    tx_addr <= tx_addr + 1'b1;
                    tx_left <= tx_left - 1'b1;
                end
            end

            // RX: one word every fabric cycle until rx_len words are in
            if (rx_on) begin
                if (rx_left == 0) begin
                    rx_on <= 1'b0;
                end else begin
                    rx_addr <= rx_addr + 1'b1;
                    rx_left <= rx_left - 1'b1;
                end
            end

            if (abort) begin
                tx_on <= 1'b0;
                rx_on <= 1'b0;
            end else if (start_p) begin
                tx_addr <= 0;
                rx_addr <= 0;
                tx_left <= txl - 1'b1;
                rx_left <= rxl - 1'b1;
                tx_on   <= tx_enable && (txl != 0);
                rx_on   <= (rxl != 0);
                mask_r  <= dac_mask;
                done    <= 1'b0;
                busy_d  <= 1'b0;
                runs    <= runs + 1'b1;
                ts      <= cycles;
            end
        end
    end

    // ------------------------------------------------------------------
    // TX memory: port A = PS, port B = sequential reads
    // ------------------------------------------------------------------
    wire [DW-1:0] tx_rd;
    xpm_memory_tdpram #(
        .ADDR_WIDTH_A(AW), .ADDR_WIDTH_B(AW),
        .AUTO_SLEEP_TIME(0),
        .BYTE_WRITE_WIDTH_A(8), .BYTE_WRITE_WIDTH_B(DW),
        .CASCADE_HEIGHT(0),
        .CLOCKING_MODE("independent_clock"),
        .ECC_MODE("no_ecc"),
        .MEMORY_INIT_FILE("none"), .MEMORY_INIT_PARAM("0"),
        .MEMORY_OPTIMIZATION("true"),
        .MEMORY_PRIMITIVE("block"),
        .MEMORY_SIZE(DW * (1 << AW)),
        .MESSAGE_CONTROL(0),
        .READ_DATA_WIDTH_A(DW), .READ_DATA_WIDTH_B(DW),
        .READ_LATENCY_A(2), .READ_LATENCY_B(RLAT),
        .READ_RESET_VALUE_A("0"), .READ_RESET_VALUE_B("0"),
        .RST_MODE_A("SYNC"), .RST_MODE_B("SYNC"),
        .SIM_ASSERT_CHK(0),
        .USE_EMBEDDED_CONSTRAINT(0),
        .USE_MEM_INIT(0),
        .WAKEUP_TIME("disable_sleep"),
        .WRITE_DATA_WIDTH_A(DW), .WRITE_DATA_WIDTH_B(DW),
        .WRITE_MODE_A("no_change"), .WRITE_MODE_B("no_change")
    ) u_tx_mem (
        .clka(tx_bram_clk), .rsta(tx_bram_rst), .ena(tx_bram_en), .regcea(1'b1),
        .wea(tx_bram_we), .addra(tx_bram_addr[AW + BW - 1 : BW]), .dina(tx_bram_din),
        .douta(tx_bram_dout),
        .clkb(clk), .rstb(1'b0), .enb(1'b1), .regceb(1'b1),
        .web(1'b0), .addrb(tx_addr), .dinb({DW{1'b0}}), .doutb(tx_rd),
        .injectsbiterra(1'b0), .injectdbiterra(1'b0),
        .injectsbiterrb(1'b0), .injectdbiterrb(1'b0),
        .sbiterra(), .dbiterra(), .sbiterrb(), .dbiterrb(),
        .sleep(1'b0)
    );

    // valid pipeline matching the read latency, then one output register
    reg [RLAT-1:0] tx_v;
    reg [DW-1:0]   dac_r [0:3];
    reg            dac_v;
    integer k;
    always @(posedge clk) begin
        if (!rstn) begin
            tx_v  <= 0;
            dac_v <= 1'b0;
            for (k = 0; k < 4; k = k + 1) dac_r[k] <= {DW{1'b0}};
        end else begin
            tx_v  <= {tx_v[RLAT-2:0], tx_on};
            dac_v <= tx_v[RLAT-1];
            for (k = 0; k < 4; k = k + 1)
                dac_r[k] <= (tx_v[RLAT-1] && mask_r[k]) ? tx_rd : {DW{1'b0}};
        end
    end
    assign m_axis_dac0_tdata  = dac_r[0];
    assign m_axis_dac1_tdata  = dac_r[1];
    assign m_axis_dac2_tdata  = dac_r[2];
    assign m_axis_dac3_tdata  = dac_r[3];
    assign m_axis_dac0_tvalid = 1'b1;
    assign m_axis_dac1_tvalid = 1'b1;
    assign m_axis_dac2_tvalid = 1'b1;
    assign m_axis_dac3_tvalid = 1'b1;

    // ------------------------------------------------------------------
    // RX: merge I and Q into {Q, I} per sample, write port B
    // ------------------------------------------------------------------
    wire [DW-1:0] adc_w;
    genvar g;
    generate
        for (g = 0; g < S; g = g + 1) begin : g_merge
            assign adc_w[32 * g +: 32] = {s_axis_adc_q_tdata[16 * g +: 16],
                                          s_axis_adc_i_tdata[16 * g +: 16]};
        end
    endgenerate
    reg [DW-1:0] adc_r, rx_din;
    reg [AW-1:0] rx_waddr;
    reg          rx_we;
    always @(posedge clk) begin
        adc_r    <= adc_w;
        rx_din   <= adc_r;
        rx_waddr <= rx_addr;
        rx_we    <= rx_on && rstn;
    end
    assign s_axis_adc_i_tready = 1'b1;
    assign s_axis_adc_q_tready = 1'b1;

    xpm_memory_tdpram #(
        .ADDR_WIDTH_A(AW), .ADDR_WIDTH_B(AW),
        .AUTO_SLEEP_TIME(0),
        .BYTE_WRITE_WIDTH_A(8), .BYTE_WRITE_WIDTH_B(DW),
        .CASCADE_HEIGHT(0),
        .CLOCKING_MODE("independent_clock"),
        .ECC_MODE("no_ecc"),
        .MEMORY_INIT_FILE("none"), .MEMORY_INIT_PARAM("0"),
        .MEMORY_OPTIMIZATION("true"),
        .MEMORY_PRIMITIVE("block"),
        .MEMORY_SIZE(DW * (1 << AW)),
        .MESSAGE_CONTROL(0),
        .READ_DATA_WIDTH_A(DW), .READ_DATA_WIDTH_B(DW),
        .READ_LATENCY_A(2), .READ_LATENCY_B(1),
        .READ_RESET_VALUE_A("0"), .READ_RESET_VALUE_B("0"),
        .RST_MODE_A("SYNC"), .RST_MODE_B("SYNC"),
        .SIM_ASSERT_CHK(0),
        .USE_EMBEDDED_CONSTRAINT(0),
        .USE_MEM_INIT(0),
        .WAKEUP_TIME("disable_sleep"),
        .WRITE_DATA_WIDTH_A(DW), .WRITE_DATA_WIDTH_B(DW),
        .WRITE_MODE_A("no_change"), .WRITE_MODE_B("no_change")
    ) u_rx_mem (
        .clka(rx_bram_clk), .rsta(rx_bram_rst), .ena(rx_bram_en), .regcea(1'b1),
        .wea(rx_bram_we), .addra(rx_bram_addr[AW + BW - 1 : BW]), .dina(rx_bram_din),
        .douta(rx_bram_dout),
        .clkb(clk), .rstb(1'b0), .enb(rx_we), .regceb(1'b1),
        .web(rx_we), .addrb(rx_waddr), .dinb(rx_din), .doutb(),
        .injectsbiterra(1'b0), .injectdbiterra(1'b0),
        .injectsbiterrb(1'b0), .injectdbiterrb(1'b0),
        .sbiterra(), .dbiterra(), .sbiterrb(), .dbiterrb(),
        .sleep(1'b0)
    );

    // ------------------------------------------------------------------
    // Status and timestamp, back to the PS clock. The timestamp is latched
    // at the start and static afterwards; read it once done is set.
    // ------------------------------------------------------------------
    reg dac_stall, adc_gap;
    always @(posedge clk) begin
        if (!rstn || start_p) begin
            dac_stall <= 1'b0;
            adc_gap   <= 1'b0;
        end else begin
            if (dac_v && !m_axis_dac0_tready) dac_stall <= 1'b1;
            if (rx_on && !(s_axis_adc_i_tvalid && s_axis_adc_q_tvalid)) adc_gap <= 1'b1;
        end
    end
    wire [15:0] st_f = {runs, 2'b00, adc_gap, dac_stall,
                        s_axis_adc_i_tvalid & s_axis_adc_q_tvalid,
                        m_axis_dac0_tready, done, busy};
    wire [15:0] st_c;
    xpm_cdc_array_single #(
        .DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0),
        .SRC_INPUT_REG(1), .WIDTH(16)
    ) u_st_sync (
        .src_clk(clk), .src_in(st_f), .dest_clk(ctl_clk), .dest_out(st_c)
    );
    wire [63:0] ts_c;
    xpm_cdc_array_single #(
        .DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0),
        .SRC_INPUT_REG(1), .WIDTH(64)
    ) u_ts_sync (
        .src_clk(clk), .src_in(ts), .dest_clk(ctl_clk), .dest_out(ts_c)
    );
    wire locked_c;
    xpm_cdc_single #(
        .DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(0)
    ) u_lock_sync (
        .src_clk(1'b0), .src_in(mmcm_locked), .dest_clk(ctl_clk), .dest_out(locked_c)
    );
    assign status = {13'd0, rx_big, tx_big, locked_c, st_c};
    assign ts_lo  = ts_c[31:0];
    assign ts_hi  = ts_c[63:32];
endmodule

`default_nettype wire
