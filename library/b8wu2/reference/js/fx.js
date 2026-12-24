/* 共用特效（build/assets/fx.js）——hero 镜头直接呼叫，镜头档只读引用。
 * FX.rays(svgEl, cx, cy, seed, opts)             放射线 + 圆环 + 彩点（爆点光芒；画进 <svg>）
 * FX.confetti(layerEl, seed, blocked, count)      彩色纸屑（画进 .confetti-layer；blocked = 不落纸屑的矩形区）
 * FX.paperShards(layerEl, positions)              印章落定纸屑（positions: [x,y,rot,w,h]）
 */
(function (root) {
  'use strict';
  const U = root.U, { NS, el, rng } = U;
  function rays(svg, cx, cy, seed, opts) {
    if (!svg) return;
    const o = Object.assign({ n: 18, r0: 392, r1: 600, squash: 0.84, ring: 470, colors: ['#FFB48F', '#F26039'] }, opts || {});
    const rnd = rng(seed);
    const ring = el('circle', {
      cx, cy, r: o.ring, fill: 'none', stroke: '#F26039', 'stroke-opacity': '0.20',
      'stroke-width': '3', 'stroke-dasharray': '4 14',
    }, svg);
    for (let i = 0; i < o.n; i++) {
      const ang = (-168 + i * (360 / o.n) + (rnd() - 0.5) * 5) * Math.PI / 180;
      const r0 = o.r0 + rnd() * 42;
      const r1 = o.r1 + rnd() * 330;
      el('line', {
        x1: (cx + Math.cos(ang) * r0).toFixed(1), y1: (cy + Math.sin(ang) * r0 * o.squash).toFixed(1),
        x2: (cx + Math.cos(ang) * r1).toFixed(1), y2: (cy + Math.sin(ang) * r1 * o.squash).toFixed(1),
        stroke: i % 4 === 0 ? o.colors[0] : o.colors[1], 'stroke-opacity': (0.24 + rnd() * 0.22).toFixed(2),
        'stroke-width': (3 + rnd() * 8).toFixed(1), 'stroke-linecap': 'round',
      }, svg);
    }
    for (let i = 0; i < 14; i++) {
      const ang = rnd() * Math.PI * 2, rr = 470 + rnd() * 300;
      el('circle', {
        cx: (cx + Math.cos(ang) * rr).toFixed(1), cy: (cy + Math.sin(ang) * rr * o.squash).toFixed(1),
        r: (5 + rnd() * 8).toFixed(1), fill: ['#F26039', '#F6B08F', '#D8E183', '#1C2333'][i % 4],
        'fill-opacity': (0.30 + rnd() * 0.28).toFixed(2),
      }, svg);
    }
    return svg;
  }

  function confetti(layer, seed, blocked, count) {
    if (!layer) return;
    const rnd = rng(seed);
    const colors = ['#F26039', '#FF9C6E', '#D8E183', '#1C2333', '#84A2A4', '#F6C66B'];
    let made = 0, guard = 0;
    while (made < count && guard++ < 4000) {
      const x = 70 + rnd() * 1780;
      const y = 60 + rnd() * 840;
      if (blocked.some((b) => x > b[0] && x < b[2] && y > b[1] && y < b[3])) continue;
      const w = 8 + rnd() * 18, h = 7 + rnd() * 13;
      const d = document.createElement('i');
      d.className = 'confetti';
      d.style.left = x.toFixed(1) + 'px';
      d.style.top = y.toFixed(1) + 'px';
      d.style.width = w.toFixed(1) + 'px';
      d.style.height = h.toFixed(1) + 'px';
      d.style.background = colors[Math.floor(rnd() * colors.length)];
      d.style.opacity = (0.45 + rnd() * 0.45).toFixed(2);
      d.style.transform = 'rotate(' + (rnd() * 180 - 90).toFixed(0) + 'deg)';
      if (rnd() < 0.26) d.style.borderRadius = '50%';
      if (rnd() < 0.18) d.style.clipPath = 'polygon(50% 0, 100% 100%, 0 100%)';
      layer.appendChild(d);
      made++;
    }
  }

  function paperShards(layer, positions) {
    if (!layer) return [];
    const out = [];
    positions.forEach(([x, y, r, w, h], i) => {
      const d = document.createElement('i');
      d.className = 's9-shard';
      d.style.left = x + 'px'; d.style.top = y + 'px';
      d.style.width = w + 'px'; d.style.height = h + 'px';
      d.style.background = i % 3 === 0 ? '#1C2333' : (i % 3 === 1 ? '#D8431F' : '#F26039');
      d.style.transform = 'rotate(' + r + 'deg)';
      d.dataset.baseTransform = 'rotate(' + r + 'deg)';
      layer.appendChild(d); out.push(d);
    });
    return out;
  }
  root.FX = { rays, confetti, paperShards };
})(window);
