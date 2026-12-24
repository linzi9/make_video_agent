/* 共用工具（build/assets/kit.js）——全片锁定的共用层，镜头档只读不改。
 * 1) U：SVG/HTML helper、ease、确定性随机数（镜头档 update(t) 都是 t 的纯函数）。
 * 2) Kit：Motion Score 的 CSS 相机、镜头时间、cue、配色。镜头档不写死秒数，也不自己算运镜。
 * 载入顺序（index.html）：gsap → kit.js → fx.js → score.js → host.js。
 * 用法：
 *   const { start, dur } = Kit.shot('S5');          // 镜头起止（秒），来自 build/score
 *   world.style.transform = Kit.cam('S5', lt);      // lt = 镜头内时间；.cam 需 transform-origin: 0 0
 *   const hit = Kit.cue('P1_hit');                  // 影片时间（秒）
 */
(function (root) {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const el = (tag, attrs, parent) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) { if (k === 'style') e.setAttribute('style', attrs[k]); else e.setAttribute(k, attrs[k]); }
    if (parent) parent.appendChild(e);
    return e;
  };
  const h = (tag, attrs, parent, html) => {
    const e = document.createElement(tag);
    for (const k in attrs) { if (k === 'style') e.style.cssText = attrs[k]; else e.setAttribute(k, attrs[k]); }
    if (html != null) e.innerHTML = html;
    if (parent) parent.appendChild(e);
    return e;
  };
  const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const smooth = (t) => { t = clamp(t); return t * t * (3 - 2 * t); };
  const sstep = (a, b, x) => smooth((x - a) / (b - a));

  // cubic-bezier(x1,y1,x2,y2)：与 CSS / GSAP CustomEase 同一套定义，y 可超出 0..1（回弹）
  function bez(x1, y1, x2, y2) {
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const fx = (t) => ((ax * t + bx) * t + cx) * t, fy = (t) => ((ay * t + by) * t + cy) * t;
    const dx = (t) => (3 * ax * t + 2 * bx) * t + cx;
    return function (x) {
      if (x <= 0) return 0;
      if (x >= 1) return 1;
      let t = x;
      for (let i = 0; i < 8; i++) { const e = fx(t) - x; if (Math.abs(e) < 1e-6) break; const d = dx(t); if (Math.abs(d) < 1e-6) break; t -= e / d; }
      if (Math.abs(fx(t) - x) > 1e-4) {
        let lo = 0, hi = 1; t = x;
        for (let i = 0; i < 30; i++) { const e = fx(t) - x; if (Math.abs(e) < 1e-6) break; if (e > 0) hi = t; else lo = t; t = (lo + hi) / 2; }
      }
      return fy(t);
    };
  }
  const E = {
    linear: (t) => t,
    'power1.out': (t) => 1 - (1 - t),
    'power2.out': (t) => 1 - (1 - t) * (1 - t),
    'power2.in': (t) => t * t,
    'power2.inOut': (t) => (t < 0.5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2),
    'power3.out': (t) => 1 - Math.pow(1 - t, 3),
    'power4.in': (t) => t * t * t * t,
    'sine.in': (t) => 1 - Math.cos((t * Math.PI) / 2),
    'sine.out': (t) => Math.sin((t * Math.PI) / 2),
    'sine.inOut': (t) => -(Math.cos(Math.PI * t) - 1) / 2,
  };

  // 确定性随机数（同一颗种子每次都画同一张图）
  function rng(seed) {
    let a = seed >>> 0;
    return function () {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  root.U = { NS, el, h, clamp, lerp, smooth, sstep, bez, E, rng };

  // ---------- Kit：Motion Score 的桥接 ----------
  const W = 1920, H = 1080;
  const PAL = {
    cream: '#FBF2D6', creamHi: '#FFF7E4', paper: '#FFFDF4', navy: '#1C2333', navyDeep: '#141B2A',
    orange: '#F26039', orangeDeep: '#D8431F', orangeHi: '#FF7B52', lime: '#D8E183',
    teal: '#84A2A4', tealDeep: '#3D7D73', euBlue: '#294D8C', creamEdge: '#F9F1D8', ink: '#181E2B',
  };
  const need = () => { if (!root.Score) throw new Error('kit.js: score.js 还没载入（index.html 里 kit.js 之后才是 score.js）'); return root.Score; };
  const Kit = {
    W, H, PAL,
    shot(id) { const s = need().shot(id); return { start: s.start, end: s.end, dur: s.dur, cadence: s.cadence, ref_shot: s.ref_shot }; },
    cue(name) { return need().cue(name); },
    beat(n) { return need().beat(n); },
    fps() { return (need().data && need().data.fps) || 30; },
    camState(id, lt) { return need().camLocal(id, lt); },
    // 与 Score.svgCamLocal 同一台相机，写成 CSS transform（给 .cam 这种 transform-origin:0 0 的 1920×1080 层）
    cam(id, lt) {
      const c = need().camLocal(id, lt);
      return `translate(${W / 2}px,${H / 2}px) rotate(${c.rot.toFixed(5)}rad) scale(${c.zoom.toFixed(5)}) translate(${(-c.x).toFixed(3)}px,${(-c.y).toFixed(3)}px)`;
    },
    camParallax(id, lt, kMove = 1.35, kZoom = 1.25, kRot = 1.3) {
      const c = need().camLocal(id, lt);
      const x = W / 2 + (c.x - W / 2) * kMove, y = H / 2 + (c.y - H / 2) * kMove, z = 1 + (c.zoom - 1) * kZoom, r = c.rot * kRot;
      return `translate(${W / 2}px,${H / 2}px) rotate(${r.toFixed(5)}rad) scale(${z.toFixed(5)}) translate(${(-x).toFixed(3)}px,${(-y).toFixed(3)}px)`;
    },
  };
  root.Kit = Kit;
})(window);
