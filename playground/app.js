/* ==========================================================================
   SRE-Network 手绘交互游乐场 · Modules
   8 个模块：Mathis 吞吐上界 / Cubic 恢复时间 / ECMP 哈希极化 / 微突发 /
   PFC 队头阻塞 / QUIC 握手 / Nagle vs TCP_NODELAY / 网络剧场。
   吞吐/恢复/缓冲口径取自 calc/03.py 与正文。
   ========================================================================== */
(function () {
  "use strict";

  const PG = window.PG;
  const { appState, awardBadge } = PG;
  const {
    $, esc, f1, toneVar, mkRng, hashSeed,
    sketchLine, sketchArrow, sketchRect, sketchCircle, sketchZigzag, sketchSpeechBubble,
    svgText, measureApprox, formatTs, wrapSvg,
    renderStatusCard, renderExplainer,
    setCaption, setPlaybackUI, stopPlayback,
  } = PG;

  /* =========================================================================
     TAB 0: Mathis 吞吐上界（DATA-03 / calc/03 model4）
     ========================================================================= */

  const tabMathis = {
    mss: 1460, rtt: 20, lossPct: 0.1,
    mbps() {
      const p = this.lossPct / 100;
      return (this.mss * 8) / (this.rtt / 1000 * Math.sqrt(p)) / 1e6;
    },
    render() {
      const W = 780, H = 440;
      const cur = this.mbps();
      let svg = "";

      const losses = [0.001, 0.01, 0.1, 1.0];
      const yMax = 150;
      const x0 = 80, x1 = W - 50, yBot = 360, yTop = 70;
      svg += sketchLine(x0, yBot, x1, yBot, { seed: "mh-ax", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x1, yBot + 20, "丢包率 →", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });
      svg += sketchLine(x0, yBot, x0, yTop, { seed: "mh-ay", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x0 - 8, yTop - 4, "Mbps", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });

      losses.forEach((lp, i) => {
        const p = lp / 100;
        const bw = (this.mss * 8) / (this.rtt / 1000 * Math.sqrt(p)) / 1e6;
        const x = x0 + (i + 0.5) * (x1 - x0) / losses.length;
        const hpx = Math.min(1, bw / yMax) * (yBot - yTop);
        const tone = bw < 20 ? "red" : bw < 80 ? "amber" : "green";
        svg += sketchRect(x - 26, yBot - hpx, 52, hpx, { seed: `mh-b-${i}`, fill: toneVar(tone, "fill"), stroke: "var(--ink)", width: 2 });
        svg += svgText(x, yBot - hpx - 8, `${bw >= 1000 ? (bw / 1000).toFixed(1) + " G" : bw.toFixed(1) + " M"}`, { size: 10.5, mono: true, weight: 700, fill: toneVar(tone, "text") });
        svg += svgText(x, yBot + 18, `${lp}%`, { size: 10.5, mono: true, fill: "var(--ink-muted)" });
      });
      // current marker
      const bwCur = cur;
      const myY = yBot - Math.min(1, bwCur / yMax) * (yBot - yTop);
      svg += sketchLine(x0, myY, x1, myY, { seed: "mh-cur", stroke: "var(--blue-stroke)", width: 2, dashed: "6 4", single: true });
      svg += svgText(x1 - 8, myY - 8, `当前丢包 ${this.lossPct}% → ${bwCur >= 1000 ? (bwCur / 1000).toFixed(1) + " Gbps" : bwCur.toFixed(1) + " Mbps"}`, { anchor: "end", size: 11, weight: 700, fill: "var(--blue-stroke)" });

      svg += sketchRect(70, 390, W - 140, 44, { seed: "mh-card", fill: "var(--blue-fill)", stroke: "var(--blue-stroke)", width: 2, shadow: true });
      svg += svgText(W / 2, 416, `BW ≤ MSS·8 / (RTT·√p)：丢包率每 ×10，吞吐上界 ÷√10 ≈ 3.16`, { size: 12, weight: 700, fill: "var(--blue-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        `MSS=${this.mss}B、RTT=${this.rtt}ms 时，丢包 ${this.lossPct}% 的吞吐上界是 ${bwCur >= 1000 ? (bwCur / 1000).toFixed(1) + " Gbps" : bwCur.toFixed(1) + " Mbps"}。把丢包率拖上去看「一点点丢包就把万兆打到几百兆」——这是丢包敏感，不是带宽不足。`,
        this.lossPct >= 1
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "Mathis 公式：吞吐上界由丢包率 √p 决定";
      $("stage-subtitle").textContent = "拖 RTT 与丢包率，看 TCP 的「丢包即降速」假设如何直接给出吞吐上界";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:var(--blue-stroke)">${bwCur >= 1000 ? (bwCur / 1000).toFixed(1) + " Gbps" : bwCur.toFixed(1) + " Mbps"}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        bwCur > 800 ? "ok" : bwCur > 200 ? "warn" : "violated",
        "TCP 吞吐上界",
        `MSS·8/(RTT·√p)`,
        [
          { label: "MSS", val: `${this.mss} B`, cls: "blue" },
          { label: "RTT", val: `${this.rtt} ms`, cls: "amber" },
          { label: "丢包率 p", val: `${this.lossPct}%`, cls: this.lossPct >= 1 ? "red" : "green" },
          { label: "吞吐上界", val: bwCur >= 1000 ? `${(bwCur / 1000).toFixed(1)} Gbps` : `${bwCur.toFixed(1)} Mbps`, cls: bwCur >= 1000 ? "green" : "red" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>链路与丢包</span></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>RTT = <strong>${this.rtt}</strong> ms</span></div>
          <input class="ctrl-slider" type="range" min="1" max="200" step="1" value="${this.rtt}" data-m="rtt" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>丢包率 = <strong>${this.lossPct}%</strong></span></div>
          <input class="ctrl-slider" type="range" min="0.001" max="2" step="0.001" value="${this.lossPct}" data-m="lossPct" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>MSS = <strong>${this.mss}</strong> B</span></div>
          <input class="ctrl-slider" type="range" min="536" max="9000" step="100" value="${this.mss}" data-m="mss" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "为什么万兆光纤测速只有几百兆？",
        `<p>大多数「带宽打不满」的真凶不是光纤，是丢包。Mathis 给出周期性丢包下的期望速率上界：吞吐 ∝ MSS/(RTT·√p)。公式里带宽一次都没出现。</p>
         <ul>
           <li><strong>杀伤不在平均丢包</strong>：1% 听起来小，但它意味着「每个 RTT 各方向都会触发一次 fast retransmit」，Cubic 在每个锯齿里都要重新爬。</li>
           <li><strong>RTT 是放大器</strong>：跨太平洋 200ms vs 同机房 1ms，要打出相同速率，丢包率低 4 万倍。</li>
           <li><strong>应对</strong>：要么 FEC/重传层面把丢包压下去，要么用 BBR/SBD 等不依赖丢包做行为信号的算法。</li>
         </ul>`,
        "../03-tcp-congestion/",
        "NET-03 TCP 拥塞控制"
      );

      $("controls-panel").querySelectorAll("[data-m]").forEach((el) => {
        el.oninput = () => { this[el.dataset.m] = Number(el.value); this.render(); };
      });
      if (this.lossPct >= 1 && this.rtt >= 100) awardBadge("mathis_slow");
      if (this.mbps() < 30 && this.lossPct > 0.5) awardBadge("bw_predict");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.mss = 1460; this.rtt = 20; this.lossPct = 0.1; this.render(); },
  };

  /* =========================================================================
     TAB 1: Cubic vs NewReno 恢复时间（calc/03 model5）
     ========================================================================= */

  const tabCubic = {
    bwGbps: 10, rttMs: 50, wmaxSegs: 42808,
    recoverReno() { return (this.wmaxSegs / 2) * this.rttMs / 1000; },
    recoverCubic() { return Math.cbrt(this.wmaxSegs * (1 - 0.7) / 0.4); },
    render() {
      const W = 780, H = 440;
      const k = this.recoverCubic(), r = this.recoverReno(), speedup = r / k;
      let svg = "";

      // two recovery curves
      const tEnd = Math.max(r, k * 3) * 1.1;
      const x0 = 70, x1 = W - 50, yBot = 360, yTop = 60;
      svg += sketchLine(x0, yBot, x1, yBot, { seed: "cb-ax", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x1, yBot + 20, "时间 s →", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });
      svg += sketchLine(x0, yBot, x0, yTop, { seed: "cb-ay", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x0 - 8, yTop - 4, "cwnd (KB)", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });
      const wmaxMb = this.wmaxSegs * 1460 / 1e6;
      const yOf = (segs) => yBot - (segs / this.wmaxSegs) * (yBot - yTop);
      const xOf = (ts) => x0 + (ts / tEnd) * (x1 - x0);

      // reno: beta=0.5 halving then +1/RTT
      let prev = null;
      const renoPts = [];
      for (let t = 0; t <= tEnd; t += tEnd / 60) {
        const segs = t === 0 ? this.wmaxSegs : t < r ? this.wmaxSegs / 2 + t / (this.rttMs / 1000) * 1 : this.wmaxSegs;
        renoPts.push([xOf(t), yOf(Math.min(segs, this.wmaxSegs))]);
      }
      // cubic: convex K-based curve
      const cubPts = [];
      for (let t = 0; t <= tEnd; t += tEnd / 60) {
        let segs;
        if (t === 0) segs = this.wmaxSegs;
        else if (t < k) segs = this.wmaxSegs * (1 - 0.7) + 0.4 * Math.pow(t - k, 3) * this.wmaxSegs / Math.pow(k, 3) + 0.7 * this.wmaxSegs;
        else segs = this.wmaxSegs;
        cubPts.push([xOf(t), yOf(Math.min(segs, this.wmaxSegs))]);
      }
      for (let i = 1; i < renoPts.length; i++) {
        svg += sketchLine(renoPts[i - 1][0], renoPts[i - 1][1], renoPts[i][0], renoPts[i][1], { seed: `r-${i}`, stroke: "var(--red-stroke)", width: 3, single: true });
        svg += sketchLine(cubPts[i - 1][0], cubPts[i - 1][1], cubPts[i][0], cubPts[i][1], { seed: `c-${i}`, stroke: "var(--green-stroke)", width: 3, single: true });
      }
      svg += sketchCircle(xOf(r), yOf(this.wmaxSegs), 7, { seed: "c-rm", fill: "var(--red-fill)", stroke: "var(--red-stroke)", width: 2.4 });
      svg += sketchCircle(xOf(k), yOf(this.wmaxSegs), 7, { seed: "c-cm", fill: "var(--green-fill)", stroke: "var(--green-stroke)", width: 2.4 });
      svg += svgText(xOf(r), yOf(this.wmaxSegs) - 14, `NewReno 恢复 ≈${r.toFixed(0)}s`, { size: 10.5, mono: true, weight: 700, fill: "var(--red-stroke)" });
      svg += svgText(xOf(k), yOf(this.wmaxSegs) - 14, `Cubic 恢复 ≈${k.toFixed(1)}s（×${speedup.toFixed(0)}）`, { size: 10.5, mono: true, weight: 700, fill: "var(--green-stroke)", anchor: "start" });

      svg += sketchRect(70, 390, W - 140, 44, { seed: "cb-card", fill: "var(--green-fill)", stroke: "var(--green-stroke)", width: 2, shadow: true });
      svg += svgText(W / 2, 416, `10G × 50ms：Cubic 在 ${k.toFixed(1)}s 内回到原窗口，NewReno 要 ${r.toFixed(0)}s（×${speedup.toFixed(0)}）`, { size: 12, weight: 700, fill: "var(--green-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        `10 Gbps、RTT=${this.rttMs}ms：掉一次包，Cubic 用 ${k.toFixed(1)}s 回到原窗口，NewReno 要 ${r.toFixed(0)}s（线性 +1 MSS/RTT）。这就是为什么把 NewReno 换成 Cubic 是过去 15 年最重要的网络升级。`,
        false
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "Cubic vs NewReno：恢复曲线从线性到立方";
      $("stage-subtitle").textContent = "同一条丢包事件，看两种拥塞控制恢复时间差一两个数量级";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:var(--green-stroke)">×${speedup.toFixed(0)}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        "ok", "恢复时间", "Cubic ≫ NewReno",
        [
          { label: "带宽 × RTT", val: `10 Gbps × ${this.rttMs} ms`, cls: "blue" },
          { label: "BDP", val: `${wmaxMb.toFixed(1)} MB`, cls: "amber" },
          { label: "Cubic 恢复", val: `${k.toFixed(1)} s`, cls: "green" },
          { label: "NewReno 恢复", val: `${r.toFixed(0)} s`, cls: "red" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>链路</span></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>带宽 = <strong>${this.bwGbps}</strong> Gbps</span></div>
          <input class="ctrl-slider" type="range" min="1" max="100" step="1" value="${this.bwGbps}" data-c="bwGbps" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>RTT = <strong>${this.rttMs}</strong> ms</span></div>
          <input class="ctrl-slider" type="range" min="1" max="200" step="1" value="${this.rttMs}" data-c="rttMs" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>BDP (segments of 1460B) = <strong>${this.wmaxSegs.toLocaleString()}</strong></span></div>
          <input class="ctrl-slider" type="range" min="1000" max="200000" step="1000" value="${this.wmaxSegs}" data-c="wmaxSegs" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "Cubic 的 K 是怎么算出来的？",
        `<p>K = ∛(W_max·(1−β)/C)，其中 β=0.7（每次掉包降 30%）、C=0.4。直观理解：Cubic 把「接近上一次窗口」当成时间函数而非 RTT 函数，掉得越深回得越快，接近原窗口时再慢下来。</p>
         <ul>
           <li><strong>杀场景</strong>：长肥管道（LFN，大带宽+大 RTT）。同机房小 RTT 下 Reno 也不慢；跨洲际 10G × 100ms 是 Cubic 的主要舞台。</li>
           <li><strong>代价</strong>：stations 会更激进，buffer 填得更满，丢包更容易发生——所以才有 BBR（测量 BtlBw 和 RTprop，不看丢包）。</li>
           <li><strong>实际数据</strong>：Linux 把 Cubic 作为默认 CC 已经超过 15 年。手机端 QUIC/HTTP3 时代 Cubic 仍是 RFC 9180 的可选 CC，BBRv1/v2 逐步上量。</li>
         </ul>`,
        "../03-tcp-congestion/",
        "NET-03 TCP 拥塞控制"
      );

      $("controls-panel").querySelectorAll("[data-c]").forEach((el) => {
        el.oninput = () => { this[el.dataset.c] = Number(el.value); this.render(); };
      });
      if (speedup > 500) awardBadge("cubic_speed");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.bwGbps = 10; this.rttMs = 50; this.wmaxSegs = 42808; this.render(); },
  };

  /* =========================================================================
     TAB 2: ECMP 哈希极化
     ========================================================================= */

  const tabEcmp = {
    paths: 8, flows: 64, polarized: 0.5, // 0=equal, 1=all-in-one
    render() {
      const W = 780, H = 440;
      // distribute flows with a controllable polarization
      const counts = [];
      let left = this.flows;
      for (let i = 0; i < this.paths; i++) {
        const share = i === 0 ? this.polarized : 0;
        const equalShare = (1 - share) / (this.paths - 1);
        counts.push(Math.round(this.flows * (i === 0 ? share + equalShare : equalShare)));
      }
      const s = counts.reduce((a, b) => a + b, 0);
      if (s !== this.flows) counts[0] += this.flows - s;
      const maxC = Math.max(...counts), minC = Math.min(...counts);
      const cv = Math.sqrt(counts.reduce((a, c) => a + (c - this.flows / this.paths) ** 2, 0) / this.paths) / (this.flows / this.paths);
      const unfair = maxC / Math.max(0.001, minC);
      let svg = "";

      const x0 = 90, x1 = W - 60, yBot = 330, yTop = 70;
      const bw = (x1 - x0) / this.paths / 1.4;
      counts.forEach((c, i) => {
        const x = x0 + i * (x1 - x0) / this.paths + 8;
        const h = (c / maxC) * (yBot - yTop);
        const tone = c > (this.flows / this.paths) * 1.6 ? "red" : c > (this.flows / this.paths) * 1.2 ? "amber" : "green";
        svg += sketchRect(x, yBot - h, bw, h, { seed: `e-${i}`, fill: toneVar(tone, "fill"), stroke: "var(--ink)", width: 2 });
        svg += svgText(x + bw / 2, yBot - h - 8, `${c}`, { size: 10.5, mono: true, weight: 700, fill: toneVar(tone, "text") });
        svg += svgText(x + bw / 2, yBot + 18, `P${i + 1}`, { size: 10, mono: true, fill: "var(--ink-muted)" });
      });
      svg += sketchLine(x0, yBot, x1, yBot, { seed: "e-ax", stroke: "var(--ink)", width: 2, single: true });
      // mean line
      const meanH = ((this.flows / this.paths) / maxC) * (yBot - yTop);
      svg += sketchLine(x0, yBot - meanH, x1, yBot - meanH, { seed: "e-mean", stroke: "var(--blue-stroke)", width: 2, dashed: "6 4", single: true });
      svg += svgText(x1, yBot - meanH - 8, `均值 ${(this.flows / this.paths).toFixed(1)}`, { anchor: "end", size: 10, mono: true, fill: "var(--blue-stroke)" });

      svg += sketchRect(70, 368, W - 140, 60, { seed: "e-card", fill: unfair > 3 ? "var(--red-fill)" : unfair > 1.6 ? "var(--amber-fill)" : "var(--green-fill)", stroke: "var(--ink)", width: 2, shadow: true });
      svg += svgText(94, 394, `N=${this.paths} 路径、M=${this.flows} 流：最重 ${maxC}、最轻 ${minC}、不均衡比 ${unfair.toFixed(1)}×、变异系数 ${cv.toFixed(2)}`, { anchor: "start", size: 11.5, mono: true, weight: 700, fill: "var(--ink)" });
      svg += svgText(94, 416, unfair > 3 ? "✗ 哈希极化已把热路径打到丢包，其余路径空闲——典型「交换机上没事、单个 next-hop 被烧穿」" : unfair > 1.6 ? "接近极化：热路径开始偏热" : "哈希均衡：偏差在统计噪声内", { anchor: "start", size: 11.5, weight: 700, fill: unfair > 3 ? "var(--red-text)" : unfair > 1.6 ? "var(--amber-text)" : "var(--green-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        `5 元组哈希到 ${this.paths} 条路径时，热路径承载 ${maxC}/${this.flows}（${(maxC / this.flows * 100).toFixed(0)}%）。流量是「大象流」时，重新哈希不解决——要么上 flowlet 自适应路由，要么用 WCMP/Telemetry Closed Loop 把权重当变量。`,
        unfair > 3
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "ECMP 哈希极化：均衡的假设在大象流时代失效";
      $("stage-subtitle").textContent = "拖极化强度与路径数，看最重路径如何从「偏热」变成「烧穿」";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${unfair > 3 ? "var(--red-stroke)" : unfair > 1.6 ? "var(--amber-stroke)" : "var(--green-stroke)"}">不均衡 ${unfair.toFixed(1)}×</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        unfair > 3 ? "violated" : unfair > 1.6 ? "warn" : "ok",
        "负载均衡",
        unfair > 3 ? "热路径烧穿" : unfair > 1.6 ? "接近极化" : "均衡",
        [
          { label: "路径数", val: `${this.paths}`, cls: "blue" },
          { label: "流数", val: `${this.flows}`, cls: "" },
          { label: "最重/最轻", val: `${maxC} / ${minC}`, cls: "amber" },
          { label: "不均衡比", val: `${unfair.toFixed(1)}×`, cls: unfair > 3 ? "red" : "green" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>哈希结构</span></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>ECMP 路径数 = <strong>${this.paths}</strong></span></div>
          <input class="ctrl-slider" type="range" min="2" max="32" step="1" value="${this.paths}" data-e="paths" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>业务流数 = <strong>${this.flows}</strong></span></div>
          <input class="ctrl-slider" type="range" min="16" max="256" step="8" value="${this.flows}" data-e="flows" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>大象流占比 = <strong>${(this.polarized * 100).toFixed(0)}%</strong></span></div>
          <input class="ctrl-slider" type="range" min="0" max="0.9" step="0.05" value="${this.polarized}" data-e="polarized" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "为什么网卡显示 OK，某条路径却已经开始丢？",
        `<p>ECMP 的「均衡」前提：流数量 ≫ 路径数、每条流近均等、五元组足够随机。任何一条不成立，哈希就会把不均匀放大到物理路径。</p>
         <ul>
           <li><strong>大象流</strong>：一条 10G/25G 大流（备份/ML 参数同步/HDFS 复制）本身超过单路径，ECMP 无法把它切碎——要麽 RDMA 多路径（MP-RDMA）、要么用 flowlet 在「不丢序列」粒度切换。</li>
           <li><strong>静态极化</strong>：字段熵不够（比如源 IP 都同 /24，五元组高位近同），哈希结果出现系统性偏斜；Netflix/Meta 的自适应路由就是围绕这件事展开。</li>
           <li><strong>闭环解法</strong>：WCMP 给路径加权 + Telemetry 持续探测，权重慢调，flowlet 粒度快切。</li>
         </ul>`,
        "../02-ip-routing-ecmp/",
        "NET-02 IP 路由与 ECMP"
      );

      $("controls-panel").querySelectorAll("[data-e]").forEach((el) => {
        el.oninput = () => { this[el.dataset.e] = el.dataset.e === "polarized" ? Number(el.value) : Number(el.value); this.render(); };
      });
      if (unfair > 8) awardBadge("ecmp_polar");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.paths = 8; this.flows = 64; this.polarized = 0.5; this.render(); },
  };

  /* =========================================================================
     TAB 3: 微突发冲垮缓冲区
     ========================================================================= */

  const tabBurst = {
    lineGbps: 100, bufKB: 512, burstLenMs: 0.2, burstRate: 2.5, // burstRate as multiple of line
    render() {
      const W = 780, H = 440;
      const recvKB = this.burstRate * this.lineGbps * this.burstLenMs / 8;
      const dropKB = Math.max(0, recvKB - this.bufKB);
      const dropRatio = recvKB > 0 ? dropKB / recvKB : 0;
      let svg = "";

      // time axis queue fill
      const x0 = 80, x1 = W - 60, yBot = 320, yTop = 60;
      svg += sketchLine(x0, yBot, x1, yBot, { seed: "mb-ax", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x1, yBot + 20, "时间 →", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });
      svg += sketchLine(x0, yBot, x0, yTop, { seed: "mb-ay", stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x0 - 8, yTop - 4, "队列 (KB)", { anchor: "end", size: 11, mono: true, fill: "var(--ink-muted)" });
      const bwLine = this.lineGbps / 8;
      const bwBurst = this.burstRate * bwLine;
      const bufLine = yBot - (this.bufKB / (this.bufKB + 200)) * (yBot - yTop);
      svg += sketchLine(x0, bufLine, x1, bufLine, { seed: "mb-buf", stroke: "var(--red-stroke)", width: 2, dashed: "6 4" });
      svg += svgText(x1, bufLine - 8, `缓冲 ${this.bufKB} KB`, { anchor: "end", size: 10, mono: true, fill: "var(--red-stroke)" });

      // burst shape: idle -> burst -> drain
      const t1 = x0 + (x1 - x0) * 0.2;
      const t2 = x0 + (x1 - x0) * (0.2 + this.burstLenMs / (this.burstLenMs + 400));
      const t3 = x1 - 10;
      svg += sketchLine(x0, yBot, t1, yBot, { seed: "mb-p0", stroke: "var(--green-stroke)", width: 3, single: true });
      // during burst queue climbs by excess
      const climbY = yBot - Math.min(1, recvKB / this.bufKB) * (this.bufKB / (this.bufKB + 200)) * (yBot - yTop);
      svg += sketchLine(t1, yBot, t2, Math.min(bufLine, climbY), { seed: "mb-p1", stroke: "var(--amber-stroke)", width: 3, single: true });
      if (recvKB > this.bufKB) {
        svg += sketchZigzag(t2 + 6, bufLine, t2 + 6, yTop - 28, { stroke: "var(--red-stroke)", width: 2.2 });
        svg += svgText(t2 + 14, bufLine - 10, `溢出丢 ${dropKB.toFixed(0)} KB（${(dropRatio * 100).toFixed(0)}%）`, { size: 10, mono: true, weight: 700, fill: "var(--red-stroke)", anchor: "start" });
      }
      // drain
      svg += sketchLine(t2, Math.min(bufLine, climbY), t3, yBot, { seed: "mb-p2", stroke: "var(--green-stroke)", width: 3, single: true });

      svg += sketchRect(70, 358, W - 140, 62, { seed: "mb-card", fill: dropRatio > 0.05 ? "var(--red-fill)" : dropRatio > 0 ? "var(--amber-fill)" : "var(--green-fill)", stroke: "var(--ink)", width: 2, shadow: true });
      svg += svgText(94, 384, `链路 ${this.lineGbps} Gbps · 缓冲 ${this.bufKB} KB：${(this.burstRate).toFixed(1)}× 速率发 ${this.burstLenMs}ms 来 ${recvKB.toFixed(0)} KB`, { anchor: "start", size: 12, mono: true, weight: 700, fill: "var(--ink)" });
      svg += svgText(94, 410, dropRatio > 0 ? `超过缓冲 → 丢 ${dropKB.toFixed(0)} KB（${(dropRatio * 100).toFixed(1)}%）；永远试得出瞬时带宽，试不出瞬时拥塞` : `刚好没超：buffer 接住了微突发，别再加压`, { anchor: "start", size: 11.5, weight: 700, fill: dropRatio > 0 ? "var(--red-text)" : "var(--green-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        dropRatio > 0
          ? `${this.burstLenMs}ms 的 ${(this.burstRate).toFixed(1)}× 微突发塞入 ${recvKB.toFixed(0)} KB，buffer ${this.bufKB}KB 接不下，${(dropRatio * 100).toFixed(1)}% 直接被丢——交换机 CPU 监控看不到，因为 5s 平均下来无事发生过。`
          : "用更高的突发测试一下：当平均利用率为 50% 时，瞬时带宽是 2.5 倍一样会丢。",
        dropRatio > 0
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "微突发：平均没事、瞬时丢包";
      $("stage-subtitle").textContent = "调突发时长与突发速率，看 buffer 如何按「峰值速率 × 时长」而不是「平均利用率」决定丢包";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${dropRatio > 0 ? "var(--red-stroke)" : "var(--green-stroke)"}">${dropRatio > 0 ? `丢 ${(dropRatio * 100).toFixed(1)}%` : "无丢"}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        dropRatio > 0.05 ? "violated" : dropRatio > 0 ? "warn" : "ok",
        "瞬时缓冲",
        dropRatio > 0 ? `丢 ${dropKB.toFixed(0)} KB` : "接住",
        [
          { label: "链路带宽", val: `${this.lineGbps} Gbps`, cls: "blue" },
          { label: "缓冲", val: `${this.bufKB} KB`, cls: "amber" },
          { label: "突发速率 × 时长", val: `${this.burstRate.toFixed(1)}× · ${this.burstLenMs} ms`, cls: "red" },
          { label: "丢包量", val: `${dropKB.toFixed(0)} KB`, cls: dropRatio > 0 ? "red" : "green" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>突发特征</span></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>突发速率 = 链路 × <strong>${(this.burstRate).toFixed(1)}</strong></span></div>
          <input class="ctrl-slider" type="range" min="1" max="10" step="0.1" value="${this.burstRate}" data-b="burstRate" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>突发时长 = <strong>${this.burstLenMs}</strong> ms</span></div>
          <input class="ctrl-slider" type="range" min="0.01" max="2" step="0.01" value="${this.burstLenMs}" data-b="burstLenMs" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>缓冲 = <strong>${this.bufKB}</strong> KB</span></div>
          <input class="ctrl-slider" type="range" min="32" max="8192" step="32" value="${this.bufKB}" data-b="bufKB" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "为什么交换机看起来 50% 利用率却一直在丢？",
        `<p>Average 是敌人：链路利用率 50% 并不意味着「发 200ms 满速率也没事」。突发到达速率 × 突发时长 超过 buffer 的瞬间，多余的字节立刻被丢，5s 平均统计满足 SLI 却已经造成 TCP 重传。</p>
         <ul>
           <li><strong>典型来源</strong>： incast（多个发送端同时打向一个接收端，分布式存储/参数同步常见）、TCP 慢启动仍允许瞬时窗满、高优 VoIP 同向竞争。</li>
           <li><strong>怎么测</strong>：接口丢包计数、SNMP inDiscards、 sent/recv P99 而非 P50；诊断要打开 buffer 水位监控（Arista 的 queue-monitor length）。</li>
           <li><strong>应对</strong>：大 buffer（小心 bufferbloat）、 pacing、sRPT，或 ECN 让端点在丢包前就收到拥塞信号。</li>
         </ul>`,
        "../09-microburst-kernel-bypass/",
        "NET-09 微突发与内核旁路"
      );

      $("controls-panel").querySelectorAll("[data-b]").forEach((el) => {
        el.oninput = () => { this[el.dataset.b] = Number(el.value); this.render(); };
      });
      if (dropRatio > 0.3) awardBadge("burst_drop");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.lineGbps = 100; this.bufKB = 512; this.burstLenMs = 0.2; this.burstRate = 2.5; this.render(); },
  };

  /* =========================================================================
     TAB 4: PFC 队头阻塞（RoCE）
     ========================================================================= */

  const tabPfc = {
    congested: 1, holdPct: 30, // how long pfc is asserted
    render() {
      const W = 780, H = 440;
      const pause = this.holdPct / 100;
      let svg = "";
      for (let i = 0; i < 4; i++) {
        const y = 70 + i * 60;
        const isCong = i === 1;
        const isBlocked = i > 1;
        svg += sketchRect(70, y, 620, 40, { seed: `p-q-${i}`, fill: isCong ? "var(--red-fill)" : isBlocked ? "var(--amber-fill)" : "var(--green-fill)", stroke: "var(--ink)", width: 2 });
        svg += svgText(94, y + 24, `VC${i} ${isCong ? "（拥塞）" : isBlocked ? "（被连坐）" : ""} `, { anchor: "start", size: 12, weight: 700, fill: "var(--ink)" });
        svg += svgText(660, y + 24, isCong ? `暂停门闸 ${(this.holdPct).toFixed(0)}% 时间` : isBlocked ? `实际暂停 ${(pause * 100).toFixed(0)}% 时间` : "继续流动", { anchor: "end", size: 10.5, mono: true, fill: isCong ? "var(--red-text)" : isBlocked ? "var(--amber-text)" : "var(--green-text)" });
        if (isCong) svg += sketchZigzag(420, y + 20, 560, y + 20, { stroke: "var(--red-stroke)", width: 2.4 });
      }
      svg += sketchRect(70, 320, W - 140, 108, { seed: "p-card", fill: pause > 0.3 ? "var(--red-fill)" : "var(--amber-fill)", stroke: "var(--ink)", width: 2, shadow: true });
      svg += svgText(94, 348, `PFC 只在 VC1 拥塞时被触发，却把 VC1 这条队列整个暂停 ${(this.holdPct).toFixed(0)}% 时间`, { anchor: "start", size: 12, weight: 700, fill: "var(--ink)" });
      svg += svgText(94, 374, `由「不区分包的目标 VC」的全链路 PAUSE 帧机制 → 整层 VC 链路都暂停，VC2/VC3 被连坐 ${(this.holdPct).toFixed(0)}%`, { anchor: "start", size: 11.5, fill: "var(--ink)" });
      svg += svgText(94, 400, "后续：QCN/DCQCN 用 ECN-style 速率反馈让发送端主动降速，把 PFC 从「心跳」变成「保险丝」", { anchor: "start", size: 11, mono: true, fill: "var(--blue-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        pause > 0.3
          ? `PFC Hold off ${(this.holdPct).toFixed(0)}%：一条拥塞 VC 把整个端口冻结 ${(this.holdPct).toFixed(0)}% 时间——以太网的无丢包是靠「让所有流一起等」换来的。`
          : "把暂停时间拖长看：「无损以太网」如何把局部拥塞传导成整端口停顿（队头阻塞）。",
        pause > 0.3
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "PFC 队头阻塞：无损以太网的副作用";
      $("stage-subtitle").textContent = "拖拥塞 VC 的暂停时间，看局部拥塞如何被全链路 PAUSE 传导成整端口冻结";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${pause > 0.3 ? "var(--red-stroke)" : "var(--green-stroke)"}">hold-off ${(this.holdPct).toFixed(0)}%</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        pause > 0.3 ? "violated" : "ok",
        "无损代价",
        pause > 0.3 ? "队头阻塞" : "可控",
        [
          { label: "拥塞 VC", val: `VC${this.congested}`, cls: "red" },
          { label: "暂停时间", val: `${(this.holdPct).toFixed(0)}%`, cls: pause > 0.3 ? "red" : "amber" },
          { label: "被连坐", val: "同端口其它 VC", cls: "amber" },
          { label: "解法", val: "DCQCN + ECN", cls: "blue" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>PFC 强度</span></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>拥塞 VC = <strong>VC${this.congested}</strong></span></div>
          <input class="ctrl-slider" type="range" min="0" max="3" step="1" value="${this.congested}" data-p="congested" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>暂停门闸持续 = <strong>${(this.holdPct).toFixed(0)}%</strong></span></div>
          <input class="ctrl-slider" type="range" min="5" max="95" step="5" value="${this.holdPct}" data-p="holdPct" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "RoCE 为什么一定要把 PFC 整对？",
        `<p>RDMA 假设无损以太网：IB/ROCE 把重传留给上层。PFC 是兜底——在交换机端口即将溢出时对对端发 PAUSE，以防止物理丢包。但它 PAUSE 是「整个优先队列」级别的，不区分流量。</p>
         <ul>
           <li><strong>队头阻塞</strong>：拥塞的 VC 触发 PFC 时，同端口其它 VC 一起被冻结，跨级到 spine/core「cascading pause」会让整个 fabric 周期性僵死。</li>
           <li><strong>真正的解法</strong>：DCQCN/PCN 用 ECN 标记 + 速率反馈在发送端主动降速，只在「保险丝就该熔」时才让 PFC 出场；监控 watch PFC watchdog（tx/rx pause duration）。</li>
           <li><strong>常见坑</strong>：buffer 配太小、PFC 阈值不合理、把普通以太网和 RoCE 混在一组 priority queue。</li>
         </ul>`,
        "../19-rdma-rocev2-pfc/",
        "NET-19 RDMA/RoCEv2 与 PFC"
      );

      $("controls-panel").querySelectorAll("[data-p]").forEach((el) => {
        el.oninput = () => { this[el.dataset.p] = Number(el.value); this.render(); };
      });
      if (pause > 0.7) awardBadge("pfc_hol");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.congested = 1; this.holdPct = 30; this.render(); },
  };

  /* =========================================================================
     TAB 5: QUIC vs TCP 握手往返
     ========================================================================= */

  const tabHandshake = {
    proto: "quic0rtt", // tcp | quic1rtt | quic0rtt
    render() {
      const W = 780, H = 440;
      let svg = "";
      const proto = this.proto;
      const laneY = [110, 240];
      svg += svgText(120, 78, "client", { size: 12, weight: 700, fill: "var(--ink)" });
      svg += svgText(650, 78, "server", { size: 12, weight: 700, fill: "var(--ink)" });
      svg += sketchLine(120, 90, 120, 380, { seed: "h-c", stroke: "var(--ink)", width: 1.8, dashed: "3 4" });
      svg += sketchLine(650, 90, 650, 380, { seed: "h-s", stroke: "var(--ink)", width: 1.8, dashed: "3 4" });

      const seqs = {
        tcp: [
          ["→ SYN", 0, 0], ["← SYN+ACK", 0.5, 1], ["→ ACK + 第一字节", 1, 2], ["🏁 1.5 RTT 首次应用数据", 1.5, 3],
        ],
        quic1rtt: [
          ["→ Initial + TLS ClientHello", 0, 0], ["← ServerHello + 证书", 0.5, 1], ["🏁 1 RTT 首次应用数据", 1, 2],
        ],
        quic0rtt: [
          ["→ Initial + 缓存的 PSK + 第一字节", 0, 0], ["🏁 0-RTT 立即发应用数据", 0, 1],
        ],
      }[proto];

      seqs.forEach((s, i) => {
        const [label, ts, idx] = s;
        const y = 120 + idx * 50;
        const fromC = label.startsWith("→"), fromS = label.startsWith("←");
        const xx = fromC ? [120, 650] : fromS ? [650, 120] : [120, 120];
        const color = label.includes("🏁") ? "var(--green-stroke)" : "var(--ink)";
        if (fromC) svg += sketchArrow(120, y, 650, y, { seed: `hq-${idx}`, stroke: color, width: label.includes("🏁") ? 2.6 : 2 });
        else if (fromS) svg += sketchArrow(650, y, 120, y, { seed: `hq-${idx}`, stroke: color, width: label.includes("🏁") ? 2.6 : 2 });
        svg += svgText(W / 2, y - 10, label, { size: 11, mono: true, weight: label.includes("🏁") ? 800 : 700, fill: color });
      });

      const rttMap = { tcp: "1.5", quic1rtt: "1", quic0rtt: "0" };
      const tone = proto === "quic0rtt" ? "green" : proto === "quic1rtt" ? "blue" : "amber";
      svg += sketchRect(70, 390, W - 140, 44, { seed: "hq-card", fill: `var(--${tone}-fill)`, stroke: "var(--ink)", width: 2, shadow: true });
      svg += svgText(W / 2, 416, { tcp: "TCP + TLS 1.3：最少 1.5 RTT 才能发第一字节", quic1rtt: "QUIC 1-RTT：握手与加密合并，1 RTT 出应用数据", quic0rtt: "QUIC 0-RTT：用服务端状态 + PSK 立即发，代价是可重放" }[proto], { size: 12, weight: 700, fill: `var(--${tone}-text)` });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        proto === "quic0rtt"
          ? "0-RTT 用上一次会话的 PSK 立即发数据：快了一个 RTT，但攻击者可以重放这一段——所以 HTTP 语义里 0-RTT 必须只用来发幂等请求。"
          : proto === "quic1rtt"
            ? "QUIC 1-RTT 把 TCP 与 TLS 握手合并：省一个往返。切到 0-RTT 看「快与可重放」的权衡。"
            : "切换 QUIC 看握手合并如何把 1.5 → 1 → 0 RTT。",
        false
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "TCP/TLS 握手 vs QUIC 1-RTT / 0-RTT";
      $("stage-subtitle").textContent = "同一笔首字节时序，看 TCP+TLS → QUIC 如何把 RTT 从 1.5 压到 0";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:var(--${tone}-stroke)">${rttMap[proto]} RTT</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        "ok", "首字节时延", `${rttMap[proto]} RTT`,
        [
          { label: "协议", val: { tcp: "TCP+TLS", quic1rtt: "QUIC 1-RTT", quic0rtt: "QUIC 0-RTT" }[proto], cls: "blue" },
          { label: "应用数据出现", val: `${rttMap[proto]} RTT 后`, cls: proto === "quic0rtt" ? "green" : "amber" },
          { label: "代价", val: proto === "quic0rtt" ? "可重放" : proto === "quic1rtt" ? "依赖连接迁移 QUIC帽" : "慢", cls: proto === "quic0rtt" ? "red" : "green" },
          { label: "在移动网", val: proto === "quic0rtt" ? "提高几百 ms" : "明显", cls: "" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>协议</span></div>
        <div class="ctrl-group">
          <div class="seg-control">
            <button class="seg-btn ${proto === "tcp" ? "active amber-active" : ""}" data-h-m="tcp" type="button">TCP+TLS1.3</button>
            <button class="seg-btn ${proto === "quic1rtt" ? "active blue-active" : ""}" data-h-m="quic1rtt" type="button">QUIC 1-RTT</button>
            <button class="seg-btn ${proto === "quic0rtt" ? "active green-active" : ""}" data-h-m="quic0rtt" type="button">QUIC 0-RTT</button>
          </div>
        </div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "QUIC 为什么能少一个 RTT，又为什么不能滥用 0-RTT？",
        `<p>QUIC 把「协商加密」与「协商传输」合并到同一组握手帧：1-RTT 时客户端在收到 ServerHello 后即可发出应用数据；0-RTT 时客户端利用早先连过的 PSK 直接携带应用数据。代价是后者可以被中间人重放——服务端要幂等容忍重发。</p>
         <ul>
           <li><strong>连接迁移</strong>：QUIC 靠 Connection ID 而非五元组识别连接，WiFi ↔ 4G 切换链路不掉线，TCP 要重新三次握手。</li>
           <li><strong>0-RTT 红线</strong>：HTTP/3 只允许「幂等的、只读的」请求走 0-RTT；任何产生副作用的写都得等 1-RTT 完成。</li>
           <li><strong>不要忘源</strong>：弱网+移动 RTT 200ms 时，少 0.5 RTT 就是 100ms 体感；这是 Google 当年推 QUIC / Meta 自家 Mvfst 的原因。</li>
         </ul>`,
        "../04-udp-quic-dns-tls/",
        "NET-04 UDP/QUIC/DNS/TLS"
      );

      $("controls-panel").querySelectorAll("[data-h-m]").forEach((b) => { b.onclick = () => { this.proto = b.dataset.hM; this.render(); }; });
      if (proto === "quic0rtt") awardBadge("quic_0rtt");
    },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.proto = "quic0rtt"; this.render(); },
  };

  /* =========================================================================
     TAB 6: Nagle vs TCP_NODELAY
     ========================================================================= */

  const tabNagle = {
    pktSmall: 200, pktBig: 1400, nagle: 1, rtt: 40,
    render() {
      const W = 780, H = 440;
      const nagleThroughput = (this.pktBig + this.pktSmall) / (2 * this.rttMs()); // one big per RTT + delayed ACK stall
      const noNagleThroughput = (this.pktBig * 2 + this.pktSmall * 6) / (2 * this.rttMs());
      let svg = "";
      const baseY = 110;
      for (let i = 0; i < 6; i++) {
        const small = i % 2 === 0;
        const len = small ? 70 : 240;
        const y = baseY + i * 34;
        const delayThis = this.nagle ? (small ? 40 : 0) : 0;
        svg += sketchRect(120, y, len, 22, { seed: `n-p-${i}`, fill: small ? "var(--amber-fill)" : "var(--green-fill)", stroke: "var(--ink)", width: 2 });
        svg += svgText(120 + len + 12, y + 14, `${small ? this.pktSmall + "B" : this.pktBig + "B"}${this.nagle && small ? " queued" : ""}`, { size: 10, mono: true, fill: small ? "var(--amber-text)" : "var(--green-text)", anchor: "start" });
        if (this.nagle && small) {
          svg += svgText(460, y + 14, `hold ${delayThis}ms`, { size: 10, mono: true, fill: "var(--red-stroke)", anchor: "start" });
        }
      }
      svg += sketchRect(70, 330, W - 140, 100, { seed: "n-card", fill: this.nagle ? "var(--amber-fill)" : "var(--green-fill)", stroke: "var(--ink)", width: 2, shadow: true });
      const nagleCap = (25).toFixed(0);
      const d = 40 / 1000;
      svg += svgText(94, 356, this.nagle ? `吞吐上界 ≈ 1 包/RTT(${this.rtt}ms) → ${nagleCap} msg/s；延迟上界 +delayed-ACK 40ms` : `TCP_NODELAY 关掉合并：小包立即发，RTT${this.rtt}ms 下吞吐 ≈ ${(1 / d * 1000 / 1000).toFixed(0)}k msg/s`, { anchor: "start", size: 12, weight: 700, fill: "var(--ink)" });
      svg += svgText(94, 384, "典型事故：交互式请求被合并到下一包或延迟 ACK，延迟从 +1ms 变 +40ms 而且看不出为什么", { anchor: "start", size: 11, fill: "var(--ink)" });
      svg += svgText(94, 410, "设置点：setsockopt TCP_NODELAY（Socket类库默认还是 Nagle）；SSH/Redlock/短轮询对延迟敏感都要关", { anchor: "start", size: 10.5, mono: true, fill: "var(--blue-text)" });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(
        this.nagle
          ? "开着 Nagle：小包被合并或等 delayed-ACK，交互式请求平白多 40ms。切到 TCP_NODELAY 看同流量下时延直降。"
          : "切回 Nagle 看「为了少几包代价多等多久」——Latency-sensitive 的应用 TCP_NODELAY 必须从默认值改起。",
        this.nagle
      );
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "Nagle 与 TCP_NODELAY：合并不是免费的";
      $("stage-subtitle").textContent = "同一段小包流，看 Nagle 把「包率换吞吐」的隐性成本转到延迟";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${this.nagle ? "var(--amber-stroke)" : "var(--green-stroke)"}">${this.nagle ? "Nagle 开" : "TCP_NODELAY"}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        this.nagle ? "warn" : "ok",
        "小包延迟",
        this.nagle ? "+delayed-ACK" : "立即发",
        [
          { label: "大包", val: `${this.pktBig} B`, cls: "blue" },
          { label: "小包", val: `${this.pktSmall} B`, cls: "amber" },
          { label: "RTT", val: `${this.rtt} ms`, cls: "" },
          { label: "Nagle", val: this.nagle ? "on" : "off (TCP_NODELAY)", cls: this.nagle ? "red" : "green" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>算法与流</span></div>
        <div class="ctrl-group">
          <label class="check-row"><input type="checkbox" data-na-ng ${this.nagle ? "checked" : ""}/> 启用 Nagle（默认开）</label>
        </div>
        <div class="ctrl-group"><div class="ctrl-label"><span>大包 = <strong>${this.pktBig}</strong> B</span></div>
          <input class="ctrl-slider" type="range" min="400" max="9000" step="100" value="${this.pktBig}" data-na="pktBig" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>小包 = <strong>${this.pktSmall}</strong> B</span></div>
          <input class="ctrl-slider" type="range" min="50" max="600" step="10" value="${this.pktSmall}" data-na="pktSmall" /></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>RTT = <strong>${this.rtt}</strong> ms</span></div>
          <input class="ctrl-slider" type="range" min="1" max="200" step="1" value="${this.rtt}" data-na="rtt" /></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "Nagle 为什么从「网络美德」变成了「延迟杀手」？",
        `<p>Nagle 的初衷是减少小包数量（80 年代 moden 时代）。现代交互式 RPC/SSH/短轮询对「延迟 +3ms vs +40ms」非常敏感，Nagle 的合并与 delayed-ACK 的成本盲区立刻显现。</p>
         <ul>
           <li><strong>典型症状</strong>：curl/HTTP/短请求延迟 P99 总是 40ms 出头—— 这是 delayed-ACK 的经典 timeout 窗口。</li>
           <li><strong>解法</strong>：所有 latency-sensitive 的客户端与代理都主动 setsockopt TCP_NODELAY；write(2) 大 request 前用 TCP_CORK 一次性下推。</li>
           <li><strong>后续</strong>：QUIC 在自己内部处理数据流，不存在「Nagle vs 小包」这类 historic wart。</li>
         </ul>`,
        "../05-linux-netstack/",
        "NET-05 Linux 网络栈"
      );

      $("controls-panel").querySelector("[data-na-ng]").onchange = (e) => { this.nagle = e.target.checked ? 1 : 0; this.render(); };
      $("controls-panel").querySelectorAll("[data-na]").forEach((el) => {
        el.oninput = () => { this[el.dataset.na] = Number(el.value); this.render(); };
      });
      if (this.nagle === 0 && this.rtt >= 60) awardBadge("nodelay_fix");
    },
    rttMs() { return this.rtt; },
    next() {}, prev() {}, seek() {},
    reset() { stopPlayback(); this.pktSmall = 200; this.pktBig = 1400; this.nagle = 1; this.rtt = 40; this.render(); },
  };

  /* =========================================================================
     TAB 7: 网络时间剧场
     ========================================================================= */

  const tabTheater = {
    sel: 1,
    items: [
      { icon: "📉", name: "Mathis 公限", tab: 0, tone: "blue", line: "丢包率是隐形杀手" },
      { icon: "⚔", name: "Cubic vs NewReno", tab: 1, tone: "red", line: "恢复时间差三个数量级" },
      { icon: "🐘", name: "ECMP 极化", tab: 2, tone: "purple", line: "哈希的均衡假设不成立" },
      { icon: "💥", name: "微突发", tab: 3, tone: "amber", line: "平均 50% 也丢包" },
      { icon: "⛔", name: "PFC 队头", tab: 4, tone: "green", line: "无损拿全队等" },
      { icon: "🚀", name: "QUIC 握手", tab: 5, tone: "blue", line: "RTT 从 1.5 到 0" },
      { icon: "📦", name: "Nagle", tab: 6, tone: "red", line: "小包合并不是免费的" },
    ],
    render() {
      const W = 780, H = 460;
      let svg = "";
      const x0 = 80, x1 = W - 60, y = 130;
      svg += sketchLine(x0, y, x1, y, { seed: "t-ax", stroke: "var(--ink)", width: 2.4, single: true });
      svg += sketchArrow(x1 - 20, y, x1, y, { seed: "t-ax-a", stroke: "var(--ink)", width: 2, single: true });
      this.items.forEach((it, i) => {
        const x = x0 + (i / (this.items.length - 1)) * (x1 - x0);
        const up = i % 2 === 0;
        const yy = up ? y - 40 : y + 40;
        const active = i === this.sel;
        svg += sketchLine(x, y, x, yy + (up ? 10 : -10), { seed: `t-t-${i}`, stroke: active ? toneVar(it.tone, "stroke") : "var(--paper-border)", width: active ? 2.6 : 1.6 });
        svg += sketchCircle(x, yy, active ? 17 : 12, { seed: `t-c-${i}`, fill: active ? toneVar(it.tone, "fill") : "var(--paper-card)", stroke: toneVar(it.tone, "stroke"), width: active ? 2.6 : 2, shadow: active });
        svg += svgText(x, yy + 3, it.icon, { size: active ? 14 : 11 });
        svg += `<g class="svg-clickable" data-t="${i}"><circle cx="${x}" cy="${yy}" r="22" fill="transparent"/></g>`;
        svg += svgText(x, yy + (up ? -24 : 24), it.name, { size: 10.5, weight: 700, fill: active ? toneVar(it.tone, "text") : "var(--ink-muted)" });
      });
      const m = this.items[this.sel];
      svg += sketchRect(80, 230, W - 160, 140, { seed: "t-card", fill: toneVar(m.tone, "fill"), stroke: toneVar(m.tone, "stroke"), width: 2.4, shadow: true });
      svg += svgText(W / 2, 268, `${m.icon} ${m.name}`, { size: 20, hand: true, weight: 800, fill: toneVar(m.tone, "text") });
      svg += svgText(W / 2, 300, m.line, { size: 13, fill: "var(--ink)" });
      svg += svgText(W / 2, 332, "点上方里程碑切换，或右侧按钮直达对应实验", { size: 11.5, mono: true, fill: toneVar(m.tone, "stroke") });
      svg += `<g><rect x="${W / 2 - 190}" y="${H - 42}" width="380" height="30" rx="8" fill="var(--paper-card)" stroke="${toneVar(m.tone, "stroke")}" stroke-width="2"/>`;
      svg += svgText(W / 2, H - 22, "七个网络课题：从速率上界到链路行为", { size: 12, weight: 700, fill: "var(--ink)" });
      svg += `</g>`;

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(`选中「${m.name}」：${m.line}。`, "网络工程的难点不在「有多少带宽」，而在「带宽背后那套被默认隐藏的行为」。");
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = "SRE-Network 时间剧场：带宽背后的行为";
      $("stage-subtitle").textContent = "从速率上界到链路行为，每个实验回答一个常被默认假设掩盖的问题";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${toneVar(m.tone, "stroke")}">${m.name}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard("ok", "网络主线", "7 个实验",
        [
          { label: "当前选中", val: m.name, cls: m.tone },
          { label: "主线", val: m.line, cls: "" },
          { label: "直达实验", val: `Tab ${m.tab + 1}`, cls: "blue" },
        ]
      );

      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>进入实验</span></div>
        <div class="ctrl-group"><div class="btn-row">
          <button class="action-btn" data-t-go="${m.tab}" type="button">打开「${esc(m.name)}」实验 →</button>
        </div></div>
        <div class="ctrl-group"><div class="ctrl-label"><span>点上方任一里程碑圆点切换选中</span></div></div>
      `;

      $("explainer-panel").innerHTML = renderExplainer(
        "为什么按「隐藏的默认行为」来排？",
        `<p>网络工程面试只考可见带宽，线上事故却几乎全藏在「被默认的算法行为」里：Mathis 把丢包变成吞吐杀手、ECMP 把极化藏进哈希、PFC 把队头阻塞藏进无损语义、Nagle 把小包延迟藏进默认开。SRE-Network 这门课就是要把这些藏起来默认展示在明面上。</p>
         <ul>
           <li><strong>拥塞与速率</strong>：Mathis 上界 + Cubic 恢复 + BBR 是基本盘；</li>
           <li><strong>路由与多路径</strong>：ECMP/微突发/incast 是数据中心常态；</li>
           <li><strong>新协议行为</strong>：QUIC 以连接迁移 + 0-RTT 为入口，RoCE 以 PFC 为代价拿到无损。</li>
         </ul>`,
        "../README/",
        "SRE-Network 全书地图"
      );

      $("stage-host").querySelectorAll("[data-t]").forEach((g) => { g.onclick = () => { this.sel = Number(g.dataset.t); this.render(); }; });
      $("controls-panel").querySelectorAll("[data-t-go]").forEach((b) => { b.onclick = () => { PG.switchTab(Number(b.dataset.tGo)); }; });
    },
    next() { this.sel = (this.sel + 1) % this.items.length; this.render(); },
    prev() { this.sel = (this.sel - 1 + this.items.length) % this.items.length; this.render(); },
    seek(i) { this.sel = i % this.items.length; this.render(); },
    reset() { stopPlayback(); this.sel = 1; this.render(); },
  };

  /* -- Badges & boot ----------------------------------------------------------- */


  /* =========================================================================
     TAB 09: 前沿新章交互实验台（数字口径 100% 取自对应章节 calc/NN.py 实跑）
     ========================================================================= */
  const FRONTIER_SCENARIOS = [
  {
    "id": "net23",
    "chapter": "NET-23",
    "href": "../23-cluster-dns-xds-storms/",
    "name": "CoreDNS 扩容反噬 UDP conntrack 竞态（calc/23.py）",
    "xLabel": "CoreDNS 副本数 R",
    "yLabel": "跨副本碰撞概率 (%)",
    "xMin": 2,
    "xMax": 35,
    "xStep": 1,
    "xDefault": 16,
    "critX": 10,
    "critNote": "R=10 已达 90%",
    "riskName": "无本地缓存 (R-1)/R (%)",
    "safeName": "NodeLocal NOTRACK (%)",
    "xs": [
      2,
      4,
      8,
      10,
      16,
      24,
      35
    ],
    "riskYs": [
      50.0,
      75.0,
      87.5,
      90.0,
      93.75,
      95.83,
      97.14
    ],
    "safeYs": [
      0.0,
      0.0,
      0.0,
      0.0,
      0.0,
      0.0,
      0.0
    ],
    "unit": "%",
    "blurb": "盲目扩容 CoreDNS（2→35 副本）反将同源端口并发 A/AAAA 落入不同后端的概率推至 97.14%，触发整 5s 超时。"
  },
  {
    "id": "net24",
    "chapter": "NET-24",
    "href": "../24-ipv6-dual-stack-nat64-sre/",
    "name": "IPv6 /64 扫描击穿 NDP gc_thresh3（calc/24.py）",
    "xLabel": "/64 扫描速率 (pps)",
    "yLabel": "INCOMPLETE 邻居表项数",
    "xMin": 100,
    "xMax": 3000,
    "xStep": 100,
    "xDefault": 500,
    "critX": 342,
    "critNote": "342 pps 击穿默认 1024",
    "riskName": "3s 滞留 INCOMPLETE 项",
    "safeName": "默认 gc_thresh3=1024",
    "xs": [
      100,
      350,
      500,
      1000,
      1500,
      2000,
      3000
    ],
    "riskYs": [
      300,
      1050,
      1500,
      3000,
      4500,
      6000,
      9000
    ],
    "safeYs": [
      1024,
      1024,
      1024,
      1024,
      1024,
      1024,
      1024
    ],
    "unit": "条",
    "blurb": "仅 350 pps（241 Kbps）扫描在 2.93s 内即撑爆默认 gc_thresh3=1024，3000 pps 甚至击穿扩容后的 8192 上限。"
  }
];

  function interpSeries(xs, ys, x) {
    if (x <= xs[0]) return ys[0];
    if (x >= xs[xs.length - 1]) return ys[ys.length - 1];
    for (let i = 0; i < xs.length - 1; i++) {
      if (x >= xs[i] && x <= xs[i + 1]) {
        const t = (x - xs[i]) / (xs[i + 1] - xs[i]);
        return ys[i] + t * (ys[i + 1] - ys[i]);
      }
    }
    return ys[ys.length - 1];
  }

  const tabFrontier = {
    scenIdx: 0,
    x: FRONTIER_SCENARIOS[0].xDefault,
    render() {
      const s = FRONTIER_SCENARIOS[this.scenIdx % FRONTIER_SCENARIOS.length];
      if (this.x < s.xMin || this.x > s.xMax) this.x = s.xDefault;
      const W = 780, H = 430;
      const x0 = 74, x1 = W - 46, y0 = 64, y1 = 286;
      const allYs = [...s.riskYs, ...s.safeYs];
      const minY = Math.min(0, ...allYs);
      const maxY = Math.max(...allYs) * 1.12 || 1;
      const px = (xv) => x0 + ((xv - s.xMin) / (s.xMax - s.xMin)) * (x1 - x0);
      const py = (yv) => y1 - ((yv - minY) / (maxY - minY)) * (y1 - y0);

      let svg = "";
      svg += svgText(W / 2, 24, `${s.chapter} · ${s.name}`, { size: 13.5, weight: 800, fill: "var(--ink)" });
      svg += sketchLine(x0, y1, x1, y1, { seed: `fr-ax-${s.id}`, stroke: "var(--ink)", width: 2, single: true });
      svg += sketchLine(x0, y1, x0, y0, { seed: `fr-ay-${s.id}`, stroke: "var(--ink)", width: 2, single: true });
      svg += svgText(x0 - 10, y0 - 6, s.yLabel, { size: 10, mono: true, fill: "var(--ink-muted)", anchor: "end" });
      svg += svgText((x0 + x1) / 2, y1 + 24, s.xLabel, { size: 10.5, mono: true, fill: "var(--ink-muted)" });

      // 临界参考虚线（不用 sketchZigzag，用标准虚线 + 圆点）
      const cx = px(s.critX);
      svg += sketchLine(cx, y1, cx, y0, { seed: `fr-cr-${s.id}`, stroke: "var(--amber-stroke)", width: 1.8, dashed: "6 4", single: true });
      svg += svgText(Math.min(x1 - 54, Math.max(x0 + 54, cx)), y0 + 10, s.critNote, { size: 10, mono: true, weight: 700, fill: "var(--amber-text)" });

      // 风险曲线（红）与稳态/治理曲线（绿）
      for (let i = 0; i < s.xs.length - 1; i++) {
        svg += sketchLine(px(s.xs[i]), py(s.riskYs[i]), px(s.xs[i + 1]), py(s.riskYs[i + 1]), { seed: `fr-r-${s.id}-${i}`, stroke: "var(--red-stroke)", width: 2.8 });
        svg += sketchLine(px(s.xs[i]), py(s.safeYs[i]), px(s.xs[i + 1]), py(s.safeYs[i + 1]), { seed: `fr-g-${s.id}-${i}`, stroke: "var(--green-stroke)", width: 2.4, dashed: "6 4" });
      }
      const curRisk = interpSeries(s.xs, s.riskYs, this.x);
      const curSafe = interpSeries(s.xs, s.safeYs, this.x);
      const curPx = px(this.x);
      svg += sketchLine(curPx, y1, curPx, y0, { seed: `fr-cur-${s.id}`, stroke: "var(--blue-stroke)", width: 2, dashed: "4 4", single: true });
      svg += sketchCircle(curPx, py(curRisk), 7, { seed: `fr-pr-${s.id}`, fill: "var(--red-fill)", stroke: "var(--red-stroke)", width: 2.4, shadow: true });
      svg += sketchCircle(curPx, py(curSafe), 6, { seed: `fr-pg-${s.id}`, fill: "var(--green-fill)", stroke: "var(--green-stroke)", width: 2.2 });

      // 图例 + 底栏判词
      svg += sketchLine(x0 + 10, y1 + 48, x0 + 38, y1 + 48, { seed: `fr-lr-${s.id}`, stroke: "var(--red-stroke)", width: 2.8, single: true });
      svg += svgText(x0 + 46, y1 + 52, `${s.riskName}: ${curRisk.toFixed(2)}${s.unit}`, { size: 10.5, mono: true, fill: "var(--red-text)", anchor: "start" });
      svg += sketchLine(W / 2 + 10, y1 + 48, W / 2 + 38, y1 + 48, { seed: `fr-lg-${s.id}`, stroke: "var(--green-stroke)", width: 2.4, dashed: "5 3", single: true });
      svg += svgText(W / 2 + 46, y1 + 52, `${s.safeName}: ${curSafe.toFixed(2)}${s.unit}`, { size: 10.5, mono: true, fill: "var(--green-text)", anchor: "start" });

      const crossed = this.x >= s.critX;
      svg += sketchRect(x0, y1 + 72, x1 - x0, 44, {
        seed: `fr-box-${s.id}`,
        fill: crossed ? "var(--red-fill)" : "var(--green-fill)",
        stroke: crossed ? "var(--red-stroke)" : "var(--green-stroke)",
        width: 1.8, shadow: true, rx: 8,
      });
      svg += svgText((x0 + x1) / 2, y1 + 98, crossed ? `⚠ 参数 ${this.x} 已跨过临界区（${s.critNote}）· 对比红/绿曲线落差` : `✓ 参数 ${this.x} 尚处安全区 · 继续向右拖动可触发临界拐点`, {
        size: 11.5, weight: 800, fill: crossed ? "var(--red-text)" : "var(--green-text)",
      });

      $("stage-host").innerHTML = wrapSvg(W, H, svg);
      setCaption(s.blurb, crossed);
      setPlaybackUI(0, 0, false);
      $("stage-title").textContent = `${s.chapter} · ${s.name}`;
      $("stage-subtitle").textContent = "前沿补篇可拖参数实验室 · 红线无治理 vs 绿线护栏口径（全部源自 calc/ 实算）";
      $("stage-header-extra").innerHTML = `<span class="stamp-badge" style="color:${crossed ? "var(--red-stroke)" : "var(--green-stroke)"}">${s.chapter}</span>`;

      $("invariant-panel").innerHTML = renderStatusCard(
        crossed ? "violated" : "ok",
        crossed ? "已跨临界拐点" : "处于稳态安全区",
        `${s.chapter} · x=${this.x}`,
        [
          { label: s.riskName, val: `${curRisk.toFixed(2)}${s.unit}`, cls: "red" },
          { label: s.safeName, val: `${curSafe.toFixed(2)}${s.unit}`, cls: "green" },
          { label: "临界阈值", val: s.critNote, cls: "blue" },
        ]
      );
      if (crossed) awardBadge("frontier_lab");

      const scenButtons = FRONTIER_SCENARIOS.length > 1
        ? `<div class="ctrl-group"><div class="ctrl-label"><span>切换前沿新章场景</span></div><div class="seg-control">${FRONTIER_SCENARIOS.map((sc, i) => `<button class="seg-btn ${i === this.scenIdx ? "active" : ""}" data-fr-sc="${i}" type="button">${esc(sc.chapter)}</button>`).join("")}</div></div>`
        : "";
      $("controls-panel").innerHTML = `
        <div class="panel-heading"><span>前沿新章参数调节</span></div>
        ${scenButtons}
        <div class="ctrl-group">
          <div class="ctrl-label"><span>${esc(s.xLabel)} = <strong>${this.x}</strong></span></div>
          <input type="range" id="fr-slider" min="${s.xMin}" max="${s.xMax}" step="${s.xStep}" value="${this.x}" style="width:100%" />
        </div>
      `;
      $("controls-panel").querySelectorAll("[data-fr-sc]").forEach((b) => {
        b.onclick = () => {
          this.scenIdx = Number(b.dataset.frSc);
          this.x = FRONTIER_SCENARIOS[this.scenIdx].xDefault;
          this.render();
        };
      });
      const sl = $("fr-slider");
      if (sl) sl.oninput = () => { this.x = Number(sl.value); this.render(); };

      $("explainer-panel").innerHTML = renderExplainer(
        `${s.chapter} 为什么必须用定量曲线卡红线？`,
        `<p>${esc(s.blurb)}</p>`,
        s.href,
        `阅读 ${s.chapter} 完整正文章节`
      );
    },
    next() { stopPlayback(); },
    prev() { stopPlayback(); },
    seek() {},
    reset() {
      const s = FRONTIER_SCENARIOS[this.scenIdx % FRONTIER_SCENARIOS.length];
      this.x = s.xDefault;
      this.render();
    },
  };

  const BADGES = {
    mathis_slow: { icon: "📉", name: "丢包即减一半", desc: "把 RTT 和丢包率调到让吞吐上界掉到十兆" },
    cubic_speed: { icon: "⚔", name: "恢复秒差千倍", desc: "看出 Cubic 比 NewReno 恢复 ×500 以上的级别" },
    ecmp_polar: { icon: "🐘", name: "卡通哈希烧穿", desc: "把大象流放到 ECMP 让某条路径跑到 8 倍不均衡" },
    burst_drop: { icon: "💥", name: "看到瞬时丢包", desc: "用超 30% 的微突发把 buffer 打穿" },
    pfc_hol: { icon: "⛔", name: "队头冻固", desc: "PFC hold-off 拉到 70% 看队头阻塞" },
    quic_0rtt: { icon: "🚀", name: "首字节 0-RTT", desc: "切到 QUIC 0-RTT 看首字节立刻发" },
    nodelay_fix: { icon: "📦", name: "延迟没影电机", desc: "关 Nagle + 大 RTT 看延迟隐形杀手" },
    bw_predict: { icon: "📈", name: "吞吐先知", desc: "在 Mathis 模块估算出与产出接近的吞吐" },
    frontier_lab: { icon: "🌐", name: "双栈与 DNS 通关", desc: "在 NET-23/24 前沿实验台复现竞态或 NDP 溢出" },
  };

  const TABS = [tabMathis, tabCubic, tabEcmp, tabBurst, tabPfc, tabHandshake, tabNagle, tabTheater, tabFrontier];

  const TAB_STATE_FIELDS = {
    0: ["mss", "rtt", "lossPct"],
    1: ["bwGbps", "rttMs", "wmaxSegs"],
    2: ["paths", "flows", "polarized"],
    3: ["lineGbps", "bufKB", "burstLenMs", "burstRate"],
    4: ["congested", "holdPct"],
    5: ["proto"],
    6: ["pktSmall", "pktBig", "nagle", "rtt"],
    7: ["sel"],
    8: ["scenIdx", "x"],
  };

  PG.boot({
    book: { slug: "sre-network", title: "SRE-Network", siteTitle: "SRE-Network", home: "../" },
    tabs: TABS,
    badges: BADGES,
    stateFields: TAB_STATE_FIELDS,
  });
})();
