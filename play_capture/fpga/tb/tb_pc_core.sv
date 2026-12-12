// tb_pc_core.sv -- self-checking test of pc_core (xsim: see run_sim.cmd).
// Small memories (AW = 8). The ADC model streams a counter; the test writes a
// pattern into the TX memory over port A, runs, checks what the DACs got and
// reads the RX memory back over port A.
`timescale 1ns / 1ps

module tb_pc_core;
    localparam integer S  = 4;
    localparam integer AW = 8;
    localparam integer DW = 32 * S;
    localparam integer BW = 4;

    reg clk = 0, ctl_clk = 0, rstn = 0;
    always #3.906 clk = ~clk;      // 128 MHz fabric
    always #5.000 ctl_clk = ~ctl_clk;  // 100 MHz PS

    reg  [31:0] ctrl = 0, tx_len = 0, rx_len = 0;
    wire [31:0] status, ts_lo, ts_hi;
    wire [DW-1:0] dac [0:3];
    wire [3:0] dac_v;

    // ADC model: sample n has I = n, Q = -n (16-bit wrap)
    reg  [31:0] n = 0;
    reg  [16*S-1:0] adc_i, adc_q;
    integer g;
    always @(posedge clk) begin
        n <= n + S;
        for (g = 0; g < S; g = g + 1) begin
            adc_i[16*g +: 16] <= n + g;
            adc_q[16*g +: 16] <= -(n + g);
        end
    end

    // PS port A, one per memory
    reg            tx_en = 0, rx_en = 0;
    reg  [4*S-1:0] tx_we = 0;
    reg  [AW+BW-1:0] tx_addr = 0, rx_addr = 0;
    reg  [DW-1:0]  tx_din = 0;
    wire [DW-1:0]  tx_dout, rx_dout;

    pc_core #(.S(S), .AW(AW)) dut (
        .clk(clk), .rstn(rstn),
        .m_axis_dac0_tdata(dac[0]), .m_axis_dac0_tvalid(dac_v[0]), .m_axis_dac0_tready(1'b1),
        .m_axis_dac1_tdata(dac[1]), .m_axis_dac1_tvalid(dac_v[1]), .m_axis_dac1_tready(1'b1),
        .m_axis_dac2_tdata(dac[2]), .m_axis_dac2_tvalid(dac_v[2]), .m_axis_dac2_tready(1'b1),
        .m_axis_dac3_tdata(dac[3]), .m_axis_dac3_tvalid(dac_v[3]), .m_axis_dac3_tready(1'b1),
        .s_axis_adc_i_tdata(adc_i), .s_axis_adc_i_tvalid(1'b1), .s_axis_adc_i_tready(),
        .s_axis_adc_q_tdata(adc_q), .s_axis_adc_q_tvalid(1'b1), .s_axis_adc_q_tready(),
        .ctl_clk(ctl_clk), .ctrl(ctrl), .tx_len(tx_len), .rx_len(rx_len),
        .status(status), .ts_lo(ts_lo), .ts_hi(ts_hi),
        .mmcm_locked(1'b1), .mmcm_reset(),
        .tx_bram_clk(ctl_clk), .tx_bram_rst(1'b0), .tx_bram_en(tx_en), .tx_bram_we(tx_we),
        .tx_bram_addr(tx_addr), .tx_bram_din(tx_din), .tx_bram_dout(tx_dout),
        .rx_bram_clk(ctl_clk), .rx_bram_rst(1'b0), .rx_bram_en(rx_en), .rx_bram_we({4*S{1'b0}}),
        .rx_bram_addr(rx_addr), .rx_bram_din({DW{1'b0}}), .rx_bram_dout(rx_dout)
    );

    integer errors = 0;
    task check(input cond, input [8*64-1:0] what);
        if (!cond) begin errors = errors + 1; $display("FAIL: %0s", what); end
    endtask

    function [DW-1:0] pattern(input integer w);
        integer s;
        begin
            for (s = 0; s < S; s = s + 1)
                pattern[32*s +: 32] = {16'h8000 | w[15:0], 16'h1000 + 16'(w * S + s)};
        end
    endfunction

    // write the TX memory, words 0..7
    task write_tx;
        integer w;
        begin
            for (w = 0; w < 8; w = w + 1) begin
                @(posedge ctl_clk);
                tx_en <= 1; tx_we <= {4*S{1'b1}}; tx_addr <= w << BW; tx_din <= pattern(w);
            end
            @(posedge ctl_clk); tx_en <= 0; tx_we <= 0;
        end
    endtask

    // read RX word w over port A (latency 2)
    task read_rx(input integer w, output [DW-1:0] d);
        begin
            @(posedge ctl_clk); rx_en <= 1; rx_addr <= w << BW;
            @(posedge ctl_clk); rx_en <= 0;
            @(posedge ctl_clk); #1 d = rx_dout;
        end
    endtask

    // record DAC0/1/2 words while the run goes
    reg [DW-1:0] got0 [0:63];
    integer ngot = 0, nz1 = 0, mism2 = 0;
    reg recording = 0;
    always @(posedge clk) if (recording) begin
        if (dac[0] != 0 && ngot < 64) begin got0[ngot] = dac[0]; ngot = ngot + 1; end
        if (dac[1] != 0) nz1 = nz1 + 1;
        if (dac[2] != dac[0]) mism2 = mism2 + 1;
    end

    task run(input integer txl, input integer rxl, input integer loop_en);
        begin
            ngot = 0; nz1 = 0; mism2 = 0;
            @(posedge ctl_clk);
            tx_len <= txl; rx_len <= rxl;
            ctrl <= 32'h50 | 32'h8 | (loop_en ? 32'h2 : 0);   // dac_mask 0101, tx_enable
            repeat (4) @(posedge ctl_clk);
            recording = 1;
            ctrl <= ctrl | 1;                                  // start
            wait (status[1] == 0);
            wait (status[1] == 1);                             // done
            repeat (8) @(posedge clk);
            recording = 0;
            ctrl <= ctrl & ~32'h1;
            repeat (4) @(posedge ctl_clk);
        end
    endtask

    task check_rx(input integer rxl);
        integer w, s, base, ok;
        reg [DW-1:0] d;
        reg [15:0] i0, q0;
        begin
            read_rx(0, d);
            base = d[15:0];
            ok = 1;
            for (w = 0; w < rxl; w = w + 1) begin
                read_rx(w, d);
                for (s = 0; s < S; s = s + 1) begin
                    i0 = d[32*s +: 16]; q0 = d[32*s+16 +: 16];
                    if (i0 != 16'(base + w * S + s) || q0 != 16'(-(base + w * S + s))) ok = 0;
                end
            end
            check(ok, "RX memory holds consecutive ADC samples, {Q,I} per sample");
            $display("  RX first sample index %0d, %0d words contiguous: %0s", base, rxl, ok ? "yes" : "NO");
        end
    endtask

    integer w;
    initial begin
        repeat (10) @(posedge ctl_clk);
        rstn = 1;
        repeat (10) @(posedge ctl_clk);
        write_tx;

        // 1) single play of 8 words, capture 20 words
        run(8, 20, 0);
        check(ngot == 8, "DAC0 got exactly tx_len words");
        for (w = 0; w < ngot; w = w + 1) check(got0[w] == pattern(w), "DAC0 words in order");
        check(nz1 == 0, "DAC1 masked off stays zero");
        check(mism2 == 0, "DAC2 equals DAC0");
        check(status[7:0] >> 1 & 1, "done set");
        check(status[15:8] == 1, "run counter = 1");
        $display("run 1: DAC0 words %0d, status %h, ts %0d", ngot, status, ts_lo);
        check_rx(20);

        // 2) loop 3 words for a 20-word capture
        run(3, 20, 1);
        $display("run 2: DAC0 words %0d (looped)", ngot);
        check(ngot >= 19 && ngot <= 21, "looped TX lasts as long as the capture");
        for (w = 0; w < ngot; w = w + 1) check(got0[w] == pattern(w % 3), "looped words repeat 0,1,2");
        check(status[15:8] == 2, "run counter = 2");
        check_rx(20);

        // 3) capture only (tx_len 0): DAC stays zero
        run(0, 5, 0);
        check(ngot == 0, "tx_len 0 plays nothing");
        check_rx(5);

        if (errors == 0) $display("RESULT: PASS");
        else $display("RESULT: FAIL (%0d errors)", errors);
        $finish;
    end

    initial begin #2000000; $display("RESULT: FAIL (timeout)"); $finish; end
endmodule
