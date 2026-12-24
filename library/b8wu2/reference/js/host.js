/* host 时间轴（build/assets/host.js）——共用叠加层的唯一驱动者，全片锁定。
 * 字幕、左上胶带、质感收尾层（纸纹颗粒／暗角／调色／爆点余晖）都在 host root，由这里按影片时间 t 驱动。
 * render(t) 是 t 的纯函数：GSAP 只把时钟从 0 推到 75，setter 直接呼叫 render（seek 一定触发）。
 * 镜头档（compositions/*.html）不能也不需要碰这些元素。时间来自 Motion Score（Kit.shot / Kit.cue）。
 */
(function () {
  'use strict';
  const U = window.U, { clamp } = U;
  const Kit = window.Kit;
  const DUR = 75.0;
  const SHOT_IDS = ['S1','S2','S3','S4','S5','S6','S7','S8','S9','S10','S11','S12'];
  const SHOTS = SHOT_IDS.map((id) => ({ id, ...Kit.shot(id), fin: null }));

  // ---------- 字幕：plan.json subtitle_cues（文字 100% 来自 script.txt）----------
  const SUBS = [
    [0.100, 1.340, "每日 AI 科技快报，", false],
    [1.340, 2.980, "今天这条最值得看：", false],
    [2.980, 5.840, "<em>Claude Opus 5.6</em> 登顶智能指数，", false],
    [5.840, 9.280, "完成任务所需的成本还不到第一名的一半。", false],
    [9.280, 14.340, "<em>Anthropic</em> 同时发布了 Claude Opus 5.6 和 Claude Sonnet 5.6。", true],
    [14.340, 18.140, "根据第三方机构 <em>Artificial Analysis</em> 的智能指数，", false],
    [18.140, 20.500, "Opus 5.6 在最高档拿到 ", false],
    [20.660, 21.380, "<em>65 分</em>，", false],
    [21.380, 23.800, "比前榜首 <em>Fable 5.2</em> 高 <em>3 分</em>，", false],
    [23.800, 26.460, "比上一代 <em>Opus 5.5</em> 高 <em>10 分</em>。", false],
    [26.460, 28.420, "完成每个任务的<em>平均成本</em>，", false],
    [28.420, 30.160, "不到 <em>Fable 5.2</em> 的一半。", false],
    [30.160, 31.940, "就算用<em>低推理档位</em>，", false],
    [31.940, 33.200, "也有 <em>59 分</em>，", false],
    [33.200, 35.880, "已经超过上一代最高档的 <em>55 分</em>。", false],
    [35.880, 38.100, "更轻量的 <em>Sonnet 5.6</em> 这边，", false],
    [38.100, 39.100, "<em>Anthropic</em> 表示，", false],
    [39.100, 41.480, "它能以 <em>Sonnet 级</em>别的速度，", false],
    [41.480, 44.620, "提供接近 <em>Opus 级</em>别的模型研究能力，", false],
    [44.620, 47.920, "在真实投资者问题的 <em>FrontierFinance</em> 基准上，", false],
    [47.920, 49.660, "能追平 <em>Opus 5.5</em>，", false],
    [49.660, 50.500, "<em>耗时约一半</em>。", false],
    [50.500, 51.280, "但注意，", false],
    [51.280, 53.020, "这是<em>厂商自己的说法</em>，", false],
    [53.020, 54.980, "还需要<em>独立评测验证</em>。", false],
    [54.980, 55.620, "另外，", false],
    [55.820, 57.180, "<em>OpenRouter</em> 页面显示，", false],
    [57.540, 60.420, "Opus 5.6 已支持<em>欧盟数据驻留路由</em>，", false],
    [60.740, 62.600, "请求会在<em>欧盟境内</em>解密，", false],
    [63.020, 65.740, "并只路由到欧洲的<em>共享供应商端点</em>。", false],
    [66.120, 68.600, "以上就是今天的每日 AI 科技快报。", false],
    [69.100, 71.750, "你会先测 <em>Opus 5.6</em>，还是 <em>Sonnet 5.6</em>？", false],
    [71.950, 73.100, "评论区聊聊。", false],
  ];

  // ---------- 质感收尾层：每镜一组（纸纹颗粒、暗角、调色弧线）----------
  const FIN = {
    S1:  { grain: 0.05, vig: 0.06, grade: ['#FFE0B0', 0.06] },
    S2:  { grain: 0.05, vig: 0.05, grade: ['#FFE0B0', 0.06] },
    S3:  { grain: 0.08, vig: 0.14, grade: ['#294D8C', 0.10] },
    S4:  { grain: 0.08, vig: 0.16, grade: ['#141B2A', 0.10] },
    S5:  { grain: 0.04, vig: 0.06, grade: ['#FFD6A8', 0.08] },
    S6:  { grain: 0.04, vig: 0.05, grade: ['#FFD6A8', 0.06] },
    S7:  { grain: 0.05, vig: 0.06, grade: ['#84A2A4', 0.07] },
    S8:  { grain: 0.08, vig: 0.16, grade: ['#294D8C', 0.10] },
    S9:  { grain: 0.04, vig: 0.06, grade: ['#FFD6A8', 0.08] },
    S10: { grain: 0.05, vig: 0.07, grade: ['#294D8C', 0.06] },
    S11: { grain: 0.04, vig: 0.05, grade: ['#294D8C', 0.05] },
    S12: { grain: 0.05, vig: 0.07, grade: ['#FFE0B0', 0.06] },
  };
  SHOTS.forEach((s) => { s.fin = FIN[s.id]; });

  // ---------- 爆点余晖（只当余韵，爆点那一格必须是 0，不得盖掉爆点；真正的光晕在 hero 镜头内）----------
  const BLOOM_MAX = 0.12, BLOOM_UP = 0.03, BLOOM_DOWN = 0.52;
  const HITS = [Kit.cue('P1_hit'), Kit.cue('P2_hit')];
  function bloom(t) {
    let v = 0;
    for (const hit of HITS) {
      const x = t - hit;
      if (x <= 0 || x >= BLOOM_UP + BLOOM_DOWN) continue;
      v = Math.max(v, BLOOM_MAX * (x < BLOOM_UP ? x / BLOOM_UP : 1 - (x - BLOOM_UP) / BLOOM_DOWN));
    }
    return v;
  }

  // ---------- 片尾：停在最后一格，不硬切全黑（如需收黑，把 FADE_OUT_S 设成 ≥0.4，字幕会跟着淡出）----------
  const FADE_OUT_S = 0;

  const els = {
    sub: document.getElementById('sub'), subin: document.getElementById('subin'),
    grain: document.getElementById('fin-grain'), vig: document.getElementById('fin-vig'),
    grade: document.getElementById('fin-grade'), bloom: document.getElementById('fin-bloom'), fade: document.getElementById('fin-fade'),
  };
  let curSub = -1;

  function shotAt(t) {
    for (const s of SHOTS) if (t >= s.start - 1e-6 && t < s.end - 1e-6) return s;
    return t >= DUR - 1e-6 ? SHOTS[SHOTS.length - 1] : SHOTS[0];
  }

  function render(t) {
    const s = shotAt(t);
    // 字幕：0.08 s 淡入 / 0.10 s 淡出，长句用 54px（仍 ≥ 画面高 5%）
    let idx = -1, a = 0;
    for (let i = 0; i < SUBS.length; i++) {
      const [a0, a1] = SUBS[i];
      if (t >= a0 && t < a1) { idx = i; a = Math.min(clamp((t - a0) / 0.08), clamp((a1 - t) / 0.10)); }
    }
    if (idx !== curSub) {
      curSub = idx;
      if (idx >= 0) {
        const [,, html, long] = SUBS[idx];
        els.subin.innerHTML = '<i class="subo" data-layout-allow-overlap>' + html + '</i><b class="subt" data-layout-allow-overlap>' + html + '</b>';
        els.subin.classList.toggle('sub-long', !!long);
      }
    }
    const fadeOut = FADE_OUT_S > 0 ? clamp((DUR - t) / FADE_OUT_S) : 1;
    els.sub.style.opacity = idx >= 0 ? (a * fadeOut).toFixed(3) : '0';
    // 质感收尾层
    els.grain.style.opacity = s.fin.grain;
    els.grain.style.filter = 'contrast(' + (0.92 + s.fin.grain * 2).toFixed(2) + ')';
    els.vig.style.opacity = s.fin.vig;
    els.grade.style.background = s.fin.grade[0];
    els.grade.style.opacity = s.fin.grade[1];
    els.bloom.style.opacity = bloom(t).toFixed(3);
    els.fade.style.opacity = FADE_OUT_S > 0 ? (1 - fadeOut).toFixed(3) : '0';
  }

  const clock = { _t: 0 };
  Object.defineProperty(clock, 't', { get() { return this._t; }, set(v) { this._t = v; render(v); } });
  const tl = gsap.timeline({ paused: true });
  tl.to(clock, { t: DUR, duration: DUR, ease: 'none' });
  tl.eventCallback('onUpdate', () => render(clock.t));
  // 注册动作放在 index.html 紧跟 host.js 之后的内联脚本里（CLI lint 静态检查需要看到 index 里的 window.__timelines 注册）
  window.__hostTimeline = tl;
  window.__render = render;
  render(0);
  if (document.fonts && document.fonts.load) {
    Promise.all([
      document.fonts.load('900 58px NSC900', '每日 AI 科技快报 Opus 5.6 65 分'),
      document.fonts.load('700 30px NSC700', 'Artificial Analysis FrontierFinance 智能指数'),
    ]).then(() => render(clock.t)).catch(() => {});
  }
})();
