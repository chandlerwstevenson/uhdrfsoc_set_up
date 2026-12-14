// replay_src.v -- plays a waveform from on-chip memory, in a loop, into
// udp_player's spare s_axis_dma input (selected with the player's CTRL
// dac_src = 0). This lets uhd-rfsoc on the ZCU111 transmit without a 100G
// link: the board's processor loads the samples, and UHD / the daemon still
// set the frequency, gain and rate. Local addition (zcu111/replay), not part
// of upstream uhd-rfsoc.
//
// Memory: 2^AW words of 32*S bits. Word w holds samples S*w .. S*w+S-1,
// sample k of the word in bits [32k +: 32] as {Q, I}, each signed 16 bit: the
// player's sc16 slot order (int16 I, Q interleaved, little-endian, as a .iq
// file). The PS writes it through an AXI BRAM controller (port A, PS clock);
// this core reads port B on the converter clock. The BRAM attributes state
// MEM_SIZE / MEM_WIDTH for S = 8, AW = 13: change them with S or AW.
//
// Control and status are AXI GPIO registers in the PS clock domain:
//   ctrl[0]       enable. 0 -> 1: starts at word 0, 4 converter clocks after
//                 the rise (the length must be written already, or in the
//                 same write); 1 -> 0: stops at once, the output is zeros
//                 (a reset of the converter clock domain with enable still
//                 1 counts as a rise: playing resumes from word 0)
//   ctrl[31:16]   loop length in words, 1 .. 2^AW (0 or more: 2^AW)
//   status[0]     playing             status[1]  output tready now
//   status[2]     underflow seen since the last start (the output wanted a
//                 word and had none; should never happen)
//   status[15:8]  0x52 ('R'): this core is in the bitstream
//   status[31:16] completed passes through the loop since the last start
//                 (mod 65536)
//
// Output: tvalid while playing and a word is ready; tdata is zero whenever
// tvalid is low, because the RF-DAC takes data whether or not tvalid is set.
// Reads are issued only when the 4-word output FIFO is sure to have room, so
// back-pressure (tready low) never loses or repeats a word, and with tready
// held high the output is one word per clock without gaps.
`timescale 1ns / 1ps
`default_nettype none

module replay_src #(
    parameter integer S  = 8,
    parameter integer AW = 13,
    parameter integer BW = (S == 1) ? 2 : (S == 2) ? 3 : (S == 4) ? 4 : (S == 8) ? 5 : 6
) (
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 adc_clk CLK" *)
    (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF m_axis, ASSOCIATED_RESET adc_aresetn" *)
    input  wire              adc_clk,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 adc_aresetn RST" *)
    (* X_INTERFACE_PARAMETER = "POLARITY ACTIVE_LOW" *)
    input  wire              adc_aresetn,
    output wire [32*S-1:0]   m_axis_tdata,
    output wire              m_axis_tvalid,
    input  wire              m_axis_tready,

    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 ctl_clk CLK" *)
    input  wire              ctl_clk,
    input  wire [31:0]       ctrl,
    output wire [31:0]       status,

    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM CLK" *)
    (* X_INTERFACE_MODE = "Slave" *)
    (* X_INTERFACE_PARAMETER = "MASTER_TYPE BRAM_CTRL, MEM_ECC NONE, MEM_SIZE 262144, MEM_WIDTH 256, READ_WRITE_MODE READ_WRITE, READ_LATENCY 2" *)
    input  wire              bram_clk,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM RST" *)
    input  wire              bram_rst,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM EN" *)
    input  wire              bram_en,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM WE" *)
    input  wire [4*S-1:0]    bram_we,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM ADDR" *)
    input  wire [AW+BW-1:0]  bram_addr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM DIN" *)
    input  wire [32*S-1:0]   bram_din,
    (* X_INTERFACE_INFO = "xilinx.com:interface:bram:1.0 BRAM DOUT" *)
    output wire [32*S-1:0]   bram_dout
);
    localparam integer DW   = 32 * S;
    localparam integer RLAT = 2;            // port B read latency (2 stages below)
    localparam integer FD   = 4;            // output FIFO depth, >= RLAT + 2

    // ------------------------------------------------------------------
    // control into the converter clock domain
    // ------------------------------------------------------------------
    wire        en_s;
    wire [15:0] len_s;
    xpm_cdc_single #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(0))
        u_en (.src_clk(1'b0), .src_in(ctrl[0]), .dest_clk(adc_clk), .dest_out(en_s));
    // quasi-static: latched 4 clocks after enable rises, when every bit has settled
    xpm_cdc_array_single #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(0), .WIDTH(16))
        u_len (.src_clk(1'b0), .src_in(ctrl[31:16]), .dest_clk(adc_clk), .dest_out(len_s));

    // ------------------------------------------------------------------
    // state
    // ------------------------------------------------------------------
    reg           en_d;
    reg  [2:0]    start_dly;
    reg           playing;
    reg  [AW-1:0] last;                     // loop length - 1
    reg  [AW-1:0] raddr;
    reg  [RLAT-1:0] vpipe;                  // a tracked read in each memory stage
    reg  [15:0]   wraps;
    reg           primed, underflow;

    reg  [DW-1:0] fifo [0:FD-1];
    reg  [1:0]    wp, rp;
    reg  [2:0]    cnt;                      // words in the FIFO, 0 .. FD

    wire [DW-1:0] rd;                       // port B data, RLAT clocks after its address
    wire [2:0]    inflight = {2'b00, vpipe[0]} + {2'b00, vpipe[1]};
    wire          issue    = playing && ((cnt + inflight) < FD);
    wire          push     = vpipe[RLAT-1];
    wire          valid    = playing && (cnt != 3'd0);
    wire          pop      = valid && m_axis_tready;

    assign m_axis_tvalid = valid;
    assign m_axis_tdata  = valid ? fifo[rp] : {DW{1'b0}};

    // the loop length, clamped to 1 .. 2^AW
    wire          len_full = (len_s == 16'd0) || (len_s > (1 << AW));
    wire [AW-1:0] len_last = len_full ? {AW{1'b1}} : (len_s[AW-1:0] - 1'b1);

    always @(posedge adc_clk) begin
        if (!adc_aresetn) begin
            en_d <= 1'b0; start_dly <= 3'd0; playing <= 1'b0;
            last <= {AW{1'b1}}; raddr <= {AW{1'b0}}; vpipe <= {RLAT{1'b0}};
            wraps <= 16'd0; primed <= 1'b0; underflow <= 1'b0;
            wp <= 2'd0; rp <= 2'd0; cnt <= 3'd0;
        end else begin
            en_d  <= en_s;
            vpipe <= {vpipe[RLAT-2:0], issue};

            // start / stop
            if (!en_s) begin
                playing   <= 1'b0;
                start_dly <= 3'd0;
            end else if (!en_d) begin
                start_dly <= 3'd1;
            end else if (start_dly != 3'd0) begin
                if (start_dly == 3'd4) begin
                    start_dly <= 3'd0;
                    playing   <= 1'b1;
                    last      <= len_last;
                    raddr     <= {AW{1'b0}};
                    wraps     <= 16'd0;
                    primed    <= 1'b0;
                    underflow <= 1'b0;
                end else begin
                    start_dly <= start_dly + 1'b1;
                end
            end

            // read addresses (issue is 0 while not playing, so the start's
            // raddr / wraps reset above is never overridden)
            if (issue) begin
                if (raddr == last) begin
                    raddr <= {AW{1'b0}};
                    wraps <= wraps + 1'b1;
                end else begin
                    raddr <= raddr + 1'b1;
                end
            end

            // output FIFO (emptied while stopped: reads still in the memory
            // pipeline at a stop are dropped)
            if (!playing) begin
                wp <= 2'd0; rp <= 2'd0; cnt <= 3'd0;
            end else begin
                if (push) begin
                    fifo[wp] <= rd;
                    wp       <= wp + 1'b1;
                    primed   <= 1'b1;
                end
                if (pop)
                    rp <= rp + 1'b1;
                cnt <= cnt + {2'b00, push} - {2'b00, pop};
                if (primed && (cnt == 3'd0) && m_axis_tready)
                    underflow <= 1'b1;
            end
        end
    end

    // ------------------------------------------------------------------
    // memory: port A = PS (AXI BRAM controller), port B = the loop reader
    // ------------------------------------------------------------------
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
    ) u_mem (
        .clka(bram_clk), .rsta(bram_rst), .ena(bram_en), .regcea(1'b1),
        .wea(bram_we), .addra(bram_addr[AW + BW - 1 : BW]), .dina(bram_din),
        .douta(bram_dout),
        .clkb(adc_clk), .rstb(1'b0), .enb(1'b1), .regceb(1'b1),
        .web(1'b0), .addrb(raddr), .dinb({DW{1'b0}}), .doutb(rd),
        .injectsbiterra(1'b0), .injectdbiterra(1'b0),
        .injectsbiterrb(1'b0), .injectdbiterrb(1'b0),
        .sbiterra(), .dbiterra(), .sbiterrb(), .dbiterrb(),
        .sleep(1'b0)
    );

    // ------------------------------------------------------------------
    // status back to the PS clock domain
    // ------------------------------------------------------------------
    wire        playing_c, tready_c, underflow_c;
    wire [15:0] wraps_c;
    xpm_cdc_single #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(1))
        u_st0 (.src_clk(adc_clk), .src_in(playing), .dest_clk(ctl_clk), .dest_out(playing_c));
    xpm_cdc_single #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(1))
        u_st1 (.src_clk(adc_clk), .src_in(m_axis_tready), .dest_clk(ctl_clk), .dest_out(tready_c));
    xpm_cdc_single #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .SIM_ASSERT_CHK(0), .SRC_INPUT_REG(1))
        u_st2 (.src_clk(adc_clk), .src_in(underflow), .dest_clk(ctl_clk), .dest_out(underflow_c));
    xpm_cdc_gray #(.DEST_SYNC_FF(3), .INIT_SYNC_FF(0), .REG_OUTPUT(1), .SIM_ASSERT_CHK(0),
                   .SIM_LOSSLESS_GRAY_CHK(0), .WIDTH(16))
        u_wr (.src_clk(adc_clk), .src_in_bin(wraps), .dest_clk(ctl_clk), .dest_out_bin(wraps_c));

    assign status = {wraps_c, 8'h52, 5'd0, underflow_c, tready_c, playing_c};
endmodule

`default_nettype wire
