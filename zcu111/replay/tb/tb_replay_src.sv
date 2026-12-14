// tb_replay_src.sv -- self-checking test of replay_src (xsim: see run_sim.cmd).
// Small memory (AW = 6, 64 words of 8 samples). Writes a counter pattern over
// port A, then checks every word the output hands over: the loop order, no
// gaps with tready held high, nothing lost or repeated under random
// back-pressure, zeros whenever tvalid is low, stop / restart, the length
// clamp, the status word, and a read-back over port A.
`timescale 1ns / 1ps

module tb_replay_src;
    localparam integer S  = 8;
    localparam integer AW = 6;
    localparam integer DW = 32 * S;
    localparam integer BW = 5;
    localparam integer NW = 1 << AW;

    reg adc_clk = 0, ctl_clk = 0, rstn = 0;
    always #2.000 adc_clk = ~adc_clk;      // 250 MHz converter fabric
    always #5.000 ctl_clk = ~ctl_clk;      // 100 MHz PS

    reg  [31:0]      ctrl = 0;
    wire [31:0]      status;
    wire [DW-1:0]    tdata;
    wire             tvalid;
    reg              tready = 1;
    reg              bram_en = 0;
    reg  [4*S-1:0]   bram_we = 0;
    reg  [AW+BW-1:0] bram_addr = 0;
    reg  [DW-1:0]    bram_din = 0;
    wire [DW-1:0]    bram_dout;

    replay_src #(.S(S), .AW(AW)) dut (
        .adc_clk(adc_clk), .adc_aresetn(rstn),
        .m_axis_tdata(tdata), .m_axis_tvalid(tvalid), .m_axis_tready(tready),
        .ctl_clk(ctl_clk), .ctrl(ctrl), .status(status),
        .bram_clk(ctl_clk), .bram_rst(1'b0), .bram_en(bram_en), .bram_we(bram_we),
        .bram_addr(bram_addr), .bram_din(bram_din), .bram_dout(bram_dout));

    integer errors = 0;
    task fail(input [8*96-1:0] msg);
        begin errors = errors + 1; $display("FAIL @%0t: %0s", $time, msg); end
    endtask

    // word w: sample k has I = S*w + k, Q = ~I
    function [DW-1:0] word(input integer w);
        integer k; reg [15:0] v;
        begin
            for (k = 0; k < S; k = k + 1) begin
                v = S * w + k;
                word[32*k +: 32] = {~v, v};
            end
        end
    endfunction

    // ---- output checker: every accepted word, in loop order
    integer exp_idx = 0, cur_len = 1, accepted = 0, gaps = 0;
    reg     checking = 0, count_gaps = 0;
    always @(posedge adc_clk) begin
        if (!tvalid && tdata !== {DW{1'b0}}) fail("tdata not zero while tvalid is low");
        if (checking && tvalid && tready) begin
            if (tdata !== word(exp_idx)) begin
                $display("  got word %0d's slot0 %h, expected word %0d", tdata[15:0] / S, tdata[31:0], exp_idx);
                fail("wrong word");
            end
            exp_idx  = (exp_idx + 1) % cur_len;
            accepted = accepted + 1;
        end
        if (count_gaps && !tvalid) gaps = gaps + 1;
    end

    task wait_adc(input integer n); repeat (n) @(posedge adc_clk); endtask
    task wait_ctl(input integer n); repeat (n) @(posedge ctl_clk); endtask

    task set_ctrl(input [31:0] v); begin @(posedge ctl_clk); ctrl <= v; end endtask

    task start(input integer len_field, input integer eff_len);
        begin
            set_ctrl(len_field << 16);
            wait_ctl(2);
            exp_idx = 0; cur_len = eff_len; accepted = 0;
            checking = 1;
            set_ctrl((len_field << 16) | 1);
            wait (tvalid === 1'b1);
        end
    endtask

    task stop;
        begin
            set_ctrl(ctrl & ~32'd1);
            wait_adc(12);
            if (tvalid !== 1'b0) fail("still valid after stop");
            checking = 0;
        end
    endtask

    integer w, i, wr;
    initial begin
        wait_adc(10); rstn = 1; wait_adc(5);

        // load the memory over port A (as the AXI BRAM controller does)
        for (w = 0; w < NW; w = w + 1) begin
            @(posedge ctl_clk);
            bram_en <= 1; bram_we <= {4*S{1'b1}}; bram_addr <= w << BW; bram_din <= word(w);
        end
        @(posedge ctl_clk); bram_en <= 0; bram_we <= 0;

        // read back two words over port A (read latency 2)
        for (w = 5; w < 7; w = w + 1) begin
            @(posedge ctl_clk); bram_en <= 1; bram_addr <= w << BW;
            @(posedge ctl_clk); bram_en <= 0;
            @(posedge ctl_clk); @(negedge ctl_clk);
            if (bram_dout !== word(w)) fail("port A read-back");
        end
        wait_ctl(8);
        if (status[15:8] !== 8'h52) fail("status ID is not 0x52");
        if (status[0] !== 1'b0) fail("playing before enable");

        // A: length 10, tready high: one word per clock, no gaps
        $display("A: length 10, tready high");
        start(10, 10);
        wait_adc(4);
        count_gaps = 1; gaps = 0;
        wait_adc(400);
        count_gaps = 0;
        if (gaps != 0) begin $display("  %0d gap clocks", gaps); fail("gaps with tready high"); end
        wait_ctl(10);
        if (status[0] !== 1'b1) fail("status: not playing");
        if (status[2] !== 1'b0) fail("status: underflow");
        wr = status[31:16];
        $display("  accepted %0d words, status passes %0d", accepted, wr);
        if (wr < accepted / 10 - 3 || wr > accepted / 10 + 3) fail("status pass count off");

        // B: random back-pressure, the loop continues where it was
        $display("B: random tready");
        for (i = 0; i < 3000; i = i + 1) begin
            @(posedge adc_clk); tready <= ($urandom % 100) < 45;
        end
        @(posedge adc_clk); tready <= 1;
        wait_adc(20);
        wait_ctl(10);
        if (status[2] !== 1'b0) fail("underflow after back-pressure");
        $display("  accepted %0d words in all", accepted);

        // C: stop, then length 0 = the whole memory
        $display("C: stop, restart with length 0 (all %0d words)", NW);
        stop;
        wait_adc(50);
        if (tvalid !== 1'b0) fail("valid while stopped");
        start(0, NW);
        wait_adc(3 * NW);
        wait_ctl(10);
        if (status[2] !== 1'b0) fail("underflow (C)");

        // D: a length above 2^AW is clamped to 2^AW; then length 1 (one word repeated)
        $display("D: length %0d (clamped), then length 1", NW + 5);
        stop;
        start(NW + 5, NW);
        wait_adc(2 * NW);
        stop;
        start(1, 1);
        count_gaps = 1; gaps = 0;
        wait_adc(100);
        count_gaps = 0;
        if (gaps > 1) begin $display("  %0d gap clocks", gaps); fail("gaps at length 1"); end

        // E: a converter-domain reset with enable still 1 resumes from word 0
        $display("E: reset while playing (length 1 still set)");
        checking = 0;
        @(posedge adc_clk); rstn <= 0; wait_adc(4);
        exp_idx = 0; cur_len = 1; checking = 1;
        @(posedge adc_clk); rstn <= 1;
        wait_adc(20);
        if (tvalid !== 1'b1) fail("not playing again after reset");
        stop;
        start(7, 7);
        wait_adc(100);
        stop;
        wait_adc(20);

        if (errors == 0) $display("PASS: replay_src");
        else             $display("FAILED: %0d errors", errors);
        $finish;
    end

    initial begin #2000000; $display("FAIL: timeout"); $finish; end
endmodule
