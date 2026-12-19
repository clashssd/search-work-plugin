/* AUTO-GENERATED — kubai-icons line-style motion bundle for search-work plugin.
 * Do not edit by hand; regenerate via tools/gen-icons.mjs. */
'use strict';

/* ── kubai line-motion engine (adapted from packages/core/src/line-motion.js) ── */
window.kubaiLineMotion = (function(){
// The line style's motion engine (线性): damped springs after SF Symbols' presets. Each icon
// names one effect that acts out what it means (bounce, beat, wiggle, shake, rotate, flip,
// orbit, draw, variable, keys, from, and the depth effects turn, leaf and scan) and aims it at
// some of its layers by their data-l name. Every effect returns to rest. The same engine as the kubai-line skill's motion.mjs; a test
// keeps the two in step.

const TAU = Math.PI * 2;
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const f = (v) => +v.toFixed(3);

// Springs. impulse: a kick that peaks at 1 and dies away with one small swing back. settle: from
// 1 to 0 with a little overshoot. hz is the spring's own frequency, z its damping ratio.
function impulse(t, hz = 1.8, z = 0.42) {
  if (t <= 0) return 0;
  const w = TAU * hz, wd = w * Math.sqrt(1 - z * z), tp = Math.atan(wd / (z * w)) / wd;
  const peak = Math.exp(-z * w * tp) * Math.sin(wd * tp);
  return (Math.exp(-z * w * t) * Math.sin(wd * t)) / peak;
}
function settle(t, hz = 2.2, z = 0.55) {
  if (t <= 0) return 1;
  const w = TAU * hz, wd = w * Math.sqrt(1 - z * z);
  return Math.exp(-z * w * t) * (Math.cos(wd * t) + ((z * w) / wd) * Math.sin(wd * t));
}
const easeOut = (u) => 1 - Math.pow(1 - clamp(u), 3);
const inOut = (u) => { u = clamp(u); return u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2; };

/**
 * Path data scaled by kx across and ky down about (ox, oy): the shape narrows, mirrors when a
 * factor is below 0, and its stroke keeps its width because only the coordinates change. Arcs
 * keep their tilt (0 in this set).
 */
function scalePath(d, kx = 1, ky = 1, ox = 12, oy = 12) {
  const tok = d.match(/[a-z]|-?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?/gi) || [];
  const ARGS = { m: 2, l: 2, h: 1, v: 1, c: 6, s: 4, q: 4, t: 2, a: 7, z: 0 };
  const X = (v, rel) => f(rel ? v * kx : ox + (v - ox) * kx), Y = (v, rel) => f(rel ? v * ky : oy + (v - oy) * ky);
  let out = '', cmd = '', i = 0;
  while (i < tok.length) {
    if (/[a-z]/i.test(tok[i])) { cmd = tok[i++]; out += cmd; if (!ARGS[cmd.toLowerCase()]) continue; }
    const c = cmd.toLowerCase(), rel = cmd !== cmd.toUpperCase(), a = tok.slice(i, i + ARGS[c]).map(Number);
    i += ARGS[c];
    let v;
    if (c === 'h') v = [X(a[0], rel)];
    else if (c === 'v') v = [Y(a[0], rel)];
    else if (c === 'a') v = [f(Math.abs(a[0] * kx)), f(Math.abs(a[1] * ky)), a[2], a[3], kx * ky < 0 ? 1 - a[4] : a[4], X(a[5], rel), Y(a[6], rel)];
    else v = a.map((q, j) => (j % 2 ? Y(q, rel) : X(q, rel)));
    out += (/[a-z]$/i.test(out) ? '' : ' ') + v.join(' ');
  }
  return out;
}

const REST = { x: 0, y: 0, r: 0, s: 1, sx: 1, sy: 1, gx: 1, gy: 1, a: 1, w: 1 };
const SEG = 150; // ms per keyframe step
const HOME = 0.42; // s for the spring home

// Each effect: (spec, t in ms, i: index of the target group, n: number of groups) -> pose,
// and len(spec, n): how long it runs (ms); loop effects give a period instead.
const EFFECTS = {
  bounce: {
    len: (p, n) => 720 + (p.by ? (n - 1) * (p.stagger ?? 90) : 0),
    pose(p, t, i) {
      const u = (t - (p.by ? i * (p.stagger ?? 90) : 0)) / 1000, amp = p.amp ?? 1.6;
      const lift = impulse(u - 0.07, 1.9, 0.45), pre = u > 0 && u < 0.07 ? Math.sin((Math.PI * u) / 0.07) : 0;
      const land = impulse(u - 0.07, 3.8, 0.5);
      return { y: p.dir === 'down' ? amp * lift : -amp * Math.max(lift, -0.35), sy: 1 - 0.07 * pre + 0.03 * Math.max(land, -0.6), sx: 1 + 0.04 * pre };
    }
  },
  beat: {
    len: () => 760,
    pose(p, t) {
      const b = (c) => { const u = (t - c) / 200; return u > 0 && u < 1 ? Math.sin(Math.PI * u) ** 2 : 0; };
      const tail = impulse((t - 420) / 1000, 3, 0.5);
      return { s: 1 + (p.amp ?? 0.12) * b(0) + (p.amp ?? 0.12) * 0.7 * b(240) + 0.015 * Math.max(0, tail) };
    }
  },
  wiggle: {
    len: (p) => 1000 + (p.delay ?? 0),
    pose(p, t) {
      const u = (t - (p.delay ?? 0)) / 1000;
      if (u <= 0) return {};
      const hz = p.hz ?? 3, env = Math.exp(-u * 3.6) * clamp(u / 0.05);
      return { r: (p.deg ?? 10) * env * Math.sin(TAU * hz * u) };
    }
  },
  shake: {
    len: (p) => p.ms ?? 520,
    pose(p, t) {
      const L = p.ms ?? 520, u = t / L;
      return { x: (p.x ?? 0.7) * Math.sin(TAU * 7 * u) * Math.sin(Math.PI * clamp(u)) };
    }
  },
  rotate: {
    len: (p) => (Math.abs(p.deg ?? 360) >= 180 ? 1050 : 820),
    pose(p, t) {
      const u = t / 1000, deg = p.deg ?? 360, big = Math.abs(deg) >= 180, L = big ? 1050 : 820;
      const out = { r: deg * (1 - settle(u, big ? 1.25 : 1.9, big ? 0.62 : 0.5)) };
      // dip: shrink a little while turning, for a part that reaches into a corner
      if (p.dip) out.s = 1 - p.dip * clamp(t / 50) * clamp((L - t) / 260);
      return out;
    }
  },
  flip: {
    len: (p) => 820 * (p.turns ?? 1),
    pose(p, t) { const L = 820 * (p.turns ?? 1); return { sx: Math.cos(TAU * (p.turns ?? 1) * inOut(t / L)) }; }
  },
  orbit: {
    len: (p) => 700 * (p.turns ?? 1),
    pose(p, t) {
      const L = 700 * (p.turns ?? 1), q = TAU * (p.turns ?? 1) * inOut(t / L), R = p.R ?? 0.9;
      return { x: R * Math.sin(q), y: R * (Math.cos(q) - 1) * 0.9 };
    }
  },
  draw: {
    len: (p, n) => 380 + (n - 1) * (p.stagger ?? 150) + 40,
    pose(p, t, i) {
      const u = (t - i * (p.stagger ?? 150)) / 380;
      return { w: easeOut(u) };
    }
  },
  variable: {
    loop: true,
    len: (p, n) => 120 + n * (p.step ?? 160) + 460,
    pose(p, t, i, n) {
      const step = p.step ?? 160, P = 120 + n * step + 460, q = t % P, DIM = 0.25, fade = (v) => clamp(v / 120);
      if (q < 120) return { a: 1 - (1 - DIM) * fade(q) };
      const on = q - 120 - i * step;
      if (p.mode !== 'iterative') return { a: on < 0 ? DIM : DIM + (1 - DIM) * fade(on) };
      // iterative: each part lights and dims in turn; at the end of the cycle all come back
      const lit = on < 0 ? 0 : on < step * 1.5 ? fade(on) : 1 - fade(on - step * 1.5), end = P - 140;
      return { a: DIM + (1 - DIM) * Math.max(lit, q > end ? fade(q - end) : 0) };
    }
  },
  from: {
    len: (p, n) => 760 + (p.delay ?? 0) + (p.by ? (n - 1) * (p.stagger ?? 80) : 0),
    pose(p, t, i) {
      const u = (t - (p.delay ?? 0) - (p.by ? i * (p.stagger ?? 80) : 0)) / 1000, k = settle(Math.max(u, 0), p.hz ?? 2.2, p.z ?? 0.55), out = {};
      for (const key of ['x', 'y', 'r', 's', 'sx', 'sy', 'gx', 'gy']) if (p[key] != null) out[key] = REST[key] + (p[key] - REST[key]) * k;
      if (p.a != null) out.a = p.a + (1 - p.a) * easeOut(u / 0.18);
      return out;
    }
  },
  keys: {
    len(p) {
      if (p.ms) return p.ms + HOME * 1000;
      const k = Math.max(1, ...['x', 'y', 'r', 's', 'sx', 'sy', 'gx', 'gy', 'a'].map((key) => (Array.isArray(p[key]) ? p[key].length : 0)));
      return 190 + (k - 1) * SEG + HOME * 1000 + (p.by ? 70 : 0);
    },
    pose(p, t, i) {
      const keys = ['x', 'y', 'r', 's', 'sx', 'sy', 'gx', 'gy', 'a'].filter((k) => p[k] != null);
      const k = Math.max(1, ...keys.map((key) => [].concat(p[key]).length));
      t -= p.by ? i * (p.stagger ?? 70) : 0;
      const out = {}, go = p.ms ? p.ms : 190 + (k - 1) * SEG;
      for (const key of keys) {
        const v = [].concat(p[key]), rest = REST[key];
        const home = key === 'a' && p.ghost ? 0 : rest, pts = [home, ...v], last = v[v.length - 1];
        if (t <= 0) { out[key] = home; continue; }
        if (t < go) {
          // out to the first key, then key to key; keys that keep moving the same way are one
          // stretch, so the motion runs through them and slows only where it turns or holds
          const seg = go / v.length, way = (q) => Math.sign(pts[q + 1] - pts[q]);
          let a = Math.min(v.length - 1, Math.floor(t / seg)), b = a + 1;
          const d = way(a);
          if (d) { while (a > 0 && way(a - 1) === d) a--; while (b < v.length && way(b) === d) b++; }
          const u = (t - a * seg) / ((b - a) * seg);
          out[key] = pts[a] + (pts[b] - pts[a]) * (a === 0 ? easeOut(u) : inOut(u));
        } else out[key] = key === 'a' ? last + (home - last) * easeOut((t - go) / (HOME * 600)) : rest + (last - rest) * settle((t - go) / 1000);
      }
      return out;
    }
  },
  // Meridians round a sphere seen from the front. Each group is one meridian drawn as a half
  // ellipse at its longitude `at` (degrees, 0 facing the viewer); a cycle turns the sphere by
  // `step`, so with meridians `step` apart the last frame looks like the first. A meridian's
  // width follows sin(longitude); it fades out between edge[0] and edge[1] as it goes round the rim.
  turn: {
    loop: true,
    len: (p) => p.ms ?? 1100,
    pose(p, t, i) {
      const L = p.ms ?? 1100, rad = Math.PI / 180, at = p.at[i], q = at + p.step * ((t % L) / L);
      const [e0, e1] = p.edge ?? [70, 90], off = Math.abs(((q + 540) % 360) - 180);
      return { gx: Math.sin(q * rad) / Math.sin(at * rad), a: 1 - clamp((off - e0) / (e1 - e0)) };
    }
  },
  // Pages turning over the spine at o: each group is a page drawn lying on the right, hidden at
  // rest. Its width is the cosine of the angle it has turned, so it narrows to a line as it
  // stands up and opens out on the left; groups follow one another by stagger.
  leaf: {
    len: (p, n) => (p.ms ?? 560) + (n - 1) * (p.stagger ?? 200),
    pose(p, t, i) {
      const u = (t - i * (p.stagger ?? 200)) / (p.ms ?? 560);
      if (u <= 0 || u >= 1) return { a: 0 };
      return { [p.axis === 'y' ? 'gy' : 'gx']: Math.cos(Math.PI * inOut(u)), a: 1 };
    }
  },
  // A bar sweeps in front of a picture: the first group is the bar, drawn upright at x = 12 and
  // hidden at rest; the others are the picture. The bar comes in at x1 and runs to x0, wiping the
  // picture away behind it, and fades; the empty frame waits; the bar comes back at x0 and runs
  // to x1 drawing the picture again. The picture shows only left of the bar. With axis 'y' the
  // bar lies across at y = 12 and runs from y1 up to y0 and back down; the picture shows above it.
  scan: {
    len: (p) => 2 * (p.ms ?? 460) + (p.hold ?? 200) + 120,
    pose(p, t, i) {
      const S = p.ms ?? 460, H = p.hold ?? 200, F = 90, Y = p.axis === 'y';
      const p0 = (Y ? p.y0 : p.x0) ?? 3, p1 = (Y ? p.y1 : p.x1) ?? 21;
      const back = t >= S + H, u = back ? (t - S - H) / S : t / S;
      const pos = t < S ? p1 + (p0 - p1) * inOut(u) : back ? p0 + (p1 - p0) * inOut(u) : p0;
      if (i > 0) return Y ? { clipY: pos } : { clip: pos };
      const a = back ? clamp((t - S - H) / F) * (1 - clamp((t - 2 * S - H) / 120)) : clamp(t / 60) * (1 - clamp((t - S + F) / F));
      return { [Y ? 'y' : 'x']: pos - 12, a };
    }
  }
};

const mergePose = (a, b) => ({
  x: (a.x ?? 0) + (b.x ?? 0), y: (a.y ?? 0) + (b.y ?? 0), r: (a.r ?? 0) + (b.r ?? 0),
  s: (a.s ?? 1) * (b.s ?? 1), sx: (a.sx ?? 1) * (b.sx ?? 1), sy: (a.sy ?? 1) * (b.sy ?? 1),
  a: a.a == null ? b.a : b.a == null ? a.a : a.a * b.a, w: a.w == null ? b.w : b.w == null ? a.w : Math.min(a.w, b.w),
  gx: a.gx == null ? b.gx : b.gx == null ? a.gx : a.gx * b.gx, gy: a.gy == null ? b.gy : b.gy == null ? a.gy : a.gy * b.gy,
  clip: a.clip == null ? b.clip : b.clip == null ? a.clip : Math.min(a.clip, b.clip),
  clipY: a.clipY == null ? b.clipY : b.clipY == null ? a.clipY : Math.min(a.clipY, b.clipY),
  o: b.o ?? a.o
});

/** Transform for a pose about the point o. */
function transform(p) {
  const [ox, oy] = p.o || [12, 12];
  const s = p.s ?? 1, sx = s * (p.sx ?? 1), sy = s * (p.sy ?? 1);
  return `translate(${f((p.x ?? 0) + ox)} ${f((p.y ?? 0) + oy)}) rotate(${f(p.r ?? 0)}) scale(${f(sx)} ${f(sy)}) translate(${-ox} ${-oy})`;
}

/** Targets of one effect as groups of layer names; 'all' is the whole drawing. */
function groups(spec) {
  if (spec.on === 'all' || !spec.on) return [['all']];
  const list = spec.on.map((g) => [].concat(g));
  return spec.by || ['draw', 'variable', 'turn', 'leaf', 'scan'].includes(spec.t) ? list : [list.flat()];
}

/** Hover motion for one <svg> rendered with motion: true. */
function attach(svg, fx) {
  const list = [].concat(fx || []);
  const raf = globalThis.requestAnimationFrame || ((fn) => setTimeout(() => fn(performance.now()), 16));
  const caf = globalThis.cancelAnimationFrame || clearTimeout;
  const fill = svg.getAttribute('data-variant') === 'fill';
  let reduced = false;
  try { reduced = matchMedia('(prefers-reduced-motion: reduce)').matches; } catch { /* not a browser */ }
  const find = (name) => [...svg.querySelectorAll(`[data-l="${name}"]`)];
  const pathsOf = (el) => (el.tagName === 'path' ? [el] : [...el.querySelectorAll('path')]);
  const pathCenter = (el) => {
    const ARGS = { m: 2, l: 2, h: 1, v: 1, c: 6, s: 4, q: 4, t: 2, a: 7, z: 0 };
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const add = (px, py) => {
      if (px < x0) x0 = px; if (px > x1) x1 = px;
      if (py < y0) y0 = py; if (py > y1) y1 = py;
    };
    for (const p of pathsOf(el)) {
      const tok = (p.getAttribute('d') || '').match(/[a-z]|-?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?/gi) || [];
      let cmd = '', i = 0, x = 0, y = 0, sx = 0, sy = 0;
      while (i < tok.length) {
        if (/[a-z]/i.test(tok[i])) { cmd = tok[i++]; if (cmd.toLowerCase() === 'z') { x = sx; y = sy; continue; } }
        const c = cmd.toLowerCase(), rel = cmd !== cmd.toUpperCase(), n = ARGS[c];
        if (!n) break;
        const a = tok.slice(i, i + n).map(Number);
        i += n;
        if (c === 'h') { x = rel ? x + a[0] : a[0]; add(x, y); }
        else if (c === 'v') { y = rel ? y + a[0] : a[0]; add(x, y); }
        else if (c === 'a') { x = rel ? x + a[5] : a[5]; y = rel ? y + a[6] : a[6]; add(x, y); }
        else {
          for (let j = 0; j < n; j += 2) {
            const px = rel ? x + a[j] : a[j], py = rel ? y + a[j + 1] : a[j + 1];
            add(px, py);
            if (j === n - 2) { x = px; y = py; }
          }
          if (c === 'm') { sx = x; sy = y; cmd = rel ? 'l' : 'L'; }
        }
      }
    }
    return x0 <= x1 ? [f((x0 + x1) / 2), f((y0 + y1) / 2)] : [12, 12];
  };
  // The centre of a part, for effects that turn it about itself (a badge or masked mark).
  const centre = (name) => {
    const all = find(name), el = all.find((e) => !e.closest('mask'));
    if (el && el.getBBox) {
      try {
        const b = el.getBBox();
        if (b.width || b.height) return [b.x + b.width / 2, b.y + b.height / 2];
      } catch { /* detached or hidden svg */ }
    }
    const maskEl = all.find((e) => e.closest('mask'));
    const target = el || maskEl;
    return target ? pathCenter(target) : [12, 12];
  };
  const parts = list.map((given) => {
    // spec.fill: settings that differ in the fill variant (a knock-out must keep its rim)
    const spec = fill && given.fill ? { ...given, ...given.fill } : given;
    const gs = groups(spec), E = EFFECTS[spec.t];
    if (!E) throw new Error(`Unknown effect ${spec.t}`);
    return { spec, gs, E, len: E.len(spec, gs.length), o: spec.oBadge ? centre(gs[0][0]) : spec.o };
  });
  const names = [...new Set(parts.flatMap((p) => p.gs.flat()))];
  const nodes = Object.fromEntries(names.map((n) => [n, find(n)]));
  const ghost = Object.fromEntries(names.map((n) => [n, nodes[n].some((e) => e.getAttribute('opacity') === '0')]));
  const loops = parts.some((p) => p.E.loop);
  const span = Math.max(...parts.map((p) => p.len));
  // Reshaped paths keep their rest data here; one clip, made on first use, serves every part.
  const rest = new Map();
  let clipRect = null;
  const clipTo = (x, y) => {
    if (!clipRect) {
      const NS = 'http://www.w3.org/2000/svg', doc = svg.ownerDocument, cp = doc.createElementNS(NS, 'clipPath');
      cp.setAttribute('id', `kl-clip-${Math.random().toString(36).slice(2, 10)}`);
      cp.setAttribute('clipPathUnits', 'userSpaceOnUse');
      clipRect = doc.createElementNS(NS, 'rect');
      for (const [k, v] of [['x', -6], ['y', -6]]) clipRect.setAttribute(k, v);
      cp.appendChild(clipRect);
      let defs = svg.querySelector('defs');
      if (!defs) { defs = doc.createElementNS(NS, 'defs'); svg.insertBefore(defs, svg.firstChild); }
      defs.appendChild(cp);
    }
    clipRect.setAttribute('width', x == null ? 36 : f(Math.max(0, x + 6)));
    clipRect.setAttribute('height', y == null ? 36 : f(Math.max(0, y + 6)));
    return clipRect.parentNode.getAttribute('id');
  };

  function paint(t, done) {
    const pose = {};
    for (const p of parts) {
      p.gs.forEach((grp, i) => {
        let q = done ? {} : p.E.pose(p.spec, t, i, p.gs.length) || {};
        if (q.w != null && fill) q = { a: q.w, s: 0.7 + 0.3 * q.w };
        for (const n of grp) pose[n] = mergePose(pose[n] || {}, { ...q, o: p.o });
      });
    }
    // Each reshaped path takes the bend of its nearest bent part, so a part bent inside a moving
    // 'all' keeps its own shape; it is written once a frame, after every part has had its say.
    const bend = new Map();
    for (const n of names) {
      const q = pose[n] || {};
      for (const el of nodes[n]) {
        el.setAttribute('transform', transform(q));
        if (q.a != null || ghost[n]) el.setAttribute('opacity', f(clamp(q.a ?? 0)));
        else el.removeAttribute('opacity');
        if (q.w != null && !fill) {
          el.setAttribute('stroke-dasharray', `${f(clamp(q.w))} 2`);
          el.setAttribute('stroke-opacity', q.w < 0.01 ? 0 : 1);
        } else { el.removeAttribute('stroke-dasharray'); el.removeAttribute('stroke-opacity'); }
        const gx = q.gx ?? 1, gy = q.gy ?? 1, bent = Math.abs(gx - 1) > 1e-6 || Math.abs(gy - 1) > 1e-6;
        if (bent) {
          for (const p of pathsOf(el)) {
            let k = 0;
            for (let e = p; e && e !== el; e = e.parentNode) k++;
            const b = bend.get(p);
            if (!b || k < b.k) bend.set(p, { k, gx, gy, o: q.o || [12, 12] });
          }
        }
        if (q.clip != null || q.clipY != null) el.setAttribute('clip-path', `url(#${clipTo(q.clip, q.clipY)})`);
        else el.removeAttribute('clip-path');
      }
    }
    for (const [p, b] of bend) {
      if (!rest.has(p)) rest.set(p, p.getAttribute('d'));
      const d = scalePath(rest.get(p), b.gx, b.gy, b.o[0], b.o[1]);
      if (p.getAttribute('d') !== d) p.setAttribute('d', d);
    }
    for (const [p, d] of rest) if (!bend.has(p) && p.getAttribute('d') !== d) p.setAttribute('d', d);
  }

  let frame = 0, t0 = 0, running = false, hovered = false;
  const stop = () => { caf(frame); running = false; paint(0, true); };
  const tick = (now) => {
    const t = now - t0;
    if (loops) {
      const P = span;
      if (!hovered && t >= Math.ceil(Math.max(t, 1) / P) * P - 16) { stop(); return; }
      paint(t, false);
    } else {
      if (t >= span) { stop(); return; }
      paint(t, false);
    }
    frame = raf(tick);
  };
  return {
    play() {
      if (reduced || !parts.length) return;
      if (running && loops) return;
      caf(frame); running = true; t0 = performance.now(); frame = raf(tick);
    },
    hover(on) {
      hovered = Boolean(on);
      if (hovered) this.play();
    },
    /** Paint the pose at t ms (for checks and video frames). */
    at(t) { if (t >= span && !loops) paint(0, true); else paint(t, false); },
    /** Stop any motion and paint the rest pose; a looping motion has no end to jump to. */
    rest: stop,
    get length() { return span; },
    get loops() { return loops; }
  };
}


return { attach, EFFECTS, transform, scalePath, impulse, settle };})();


/* ── Icon definitions: per-icon fx + motion-aware SVG inner markup (data-l layers) ── */
var KFX = {
  "home": {
    "fx": [
      {
        "t": "keys",
        "on": [
          "inside"
        ],
        "a": [
          1
        ],
        "ms": 490
      },
      {
        "t": "keys",
        "on": [
          "swing"
        ],
        "o": [
          10,
          18
        ],
        "gx": [
          0.3,
          0.3,
          1.03
        ],
        "a": [
          1
        ],
        "fill": {
          "on": [
            "door"
          ],
          "a": null
        }
      }
    ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><defs><mask id=\"i-m0\" maskUnits=\"userSpaceOnUse\" x=\"-6\" y=\"-6\" width=\"36\" height=\"36\"><rect x=\"-6\" y=\"-6\" width=\"36\" height=\"36\" fill=\"#fff\"/><g data-l=\"swing\" opacity=\"0\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25Z\" fill=\"#000\"/></g></mask><mask id=\"i-m1\" maskUnits=\"userSpaceOnUse\" x=\"-6\" y=\"-6\" width=\"36\" height=\"36\"><rect x=\"-6\" y=\"-6\" width=\"36\" height=\"36\" fill=\"#fff\"/><g data-l=\"swing\" opacity=\"0\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25Z\" fill=\"#000\"/></g></mask><mask id=\"i-m2\" maskUnits=\"userSpaceOnUse\" x=\"-6\" y=\"-6\" width=\"36\" height=\"36\"><rect x=\"-6\" y=\"-6\" width=\"36\" height=\"36\" fill=\"#fff\"/><g data-l=\"swing\" opacity=\"0\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25Z\" fill=\"#000\"/></g></mask></defs><g data-l=\"all\"><g mask=\"url(#i-m0)\"><g data-l=\"house\"><path d=\"M9.964 4.786C10.804 3.946 11.337 3.413 12 3.413C12.663 3.413 13.196 3.946 14.036 4.786L19.129 9.879C19.806 10.556 20.262 11.012 20.058 11.506C19.853 12 19.209 12 18.25 12L18.25 12L18.25 15.75C18.25 17.607 18.25 18.786 17.518 19.518C16.786 20.25 15.607 20.25 13.75 20.25L10.25 20.25C8.393 20.25 7.214 20.25 6.482 19.518C5.75 18.786 5.75 17.607 5.75 15.75L5.75 12L5.75 12C4.791 12 4.147 12 3.942 11.506C3.738 11.012 4.194 10.556 4.871 9.879Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g><g mask=\"url(#i-m1)\"><g data-l=\"door\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g><g mask=\"url(#i-m2)\"><g data-l=\"inside\" opacity=\"0\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25Z\" fill=\"currentColor\"/></g></g><g data-l=\"swing\" opacity=\"0\"><path d=\"M9.75 20.25V17.5A2.25 2.25 0 0 1 14.25 17.5V20.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "layout-dashboard": {
    "fx": [
      {
        "t": "keys",
        "on": [
          "hl"
        ],
        "y": [
          -2.5,
          0.3
        ]
      },
      {
        "t": "keys",
        "on": [
          "hr"
        ],
        "y": [
          2.5,
          -0.3
        ]
      }
    ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"frame\"><path d=\"M2.75 10.6C2.75 8.185 2.75 6.654 3.702 5.702C4.654 4.75 6.185 4.75 8.6 4.75L15.4 4.75C17.815 4.75 19.346 4.75 20.298 5.702C21.25 6.654 21.25 8.185 21.25 10.6L21.25 13.4C21.25 15.815 21.25 17.346 20.298 18.298C19.346 19.25 17.815 19.25 15.4 19.25L8.6 19.25C6.185 19.25 4.654 19.25 3.702 18.298C2.75 17.346 2.75 15.815 2.75 13.4Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"v\"><path d=\"M12 5.5L12 18.5\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"hl\"><path d=\"M3.5 15L12 15\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"hr\"><path d=\"M12 9L20.5 9\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "vault": {
    "fx": [
      {
        "t": "keys",
        "on": [
          "door",
          "doorDial"
        ],
        "o": [
          4,
          11
        ],
        "gx": [
          0.3,
          0.3,
          1.03
        ],
        "a": [
          1
        ]
      },
      {
        "t": "keys",
        "on": [
          "dial"
        ],
        "o": [
          4,
          11
        ],
        "gx": [
          0.3,
          0.3,
          1.03
        ]
      }
    ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"feet\"><path d=\"M7 18.225L7 20.25M17 18.225L17 20.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"box\"><path d=\"M3.75 8.7C3.75 6.657 3.75 5.361 4.555 4.555C5.361 3.75 6.657 3.75 8.7 3.75L15.3 3.75C17.343 3.75 18.639 3.75 19.445 4.555C20.25 5.361 20.25 6.657 20.25 8.7L20.25 13.3C20.25 15.343 20.25 16.639 19.445 17.445C18.639 18.25 17.343 18.25 15.3 18.25L8.7 18.25C6.657 18.25 5.361 18.25 4.555 17.445C3.75 16.639 3.75 15.343 3.75 13.3Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"dial\"><path d=\"M8.25 11A3.75 3.75 0 1 1 15.75 11A3.75 3.75 0 1 1 8.25 11Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"door\" opacity=\"0\"><path d=\"M3.75 8.7C3.75 6.657 3.75 5.361 4.555 4.555C5.361 3.75 6.657 3.75 8.7 3.75L15.3 3.75C17.343 3.75 18.639 3.75 19.445 4.555C20.25 5.361 20.25 6.657 20.25 8.7L20.25 13.3C20.25 15.343 20.25 16.639 19.445 17.445C18.639 18.25 17.343 18.25 15.3 18.25L8.7 18.25C6.657 18.25 5.361 18.25 4.555 17.445C3.75 16.639 3.75 15.343 3.75 13.3Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "settings": {
    "fx": {
      "t": "rotate",
      "on": "all",
      "deg": 90
    },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"gear\"><path d=\"M9.381 5.678C9.273 5.723 9.163 5.616 9.205 5.507L9.898 3.677C9.965 3.501 10.102 3.14 10.384 2.945C10.667 2.75 11.053 2.75 11.242 2.75L12.758 2.75C12.947 2.75 13.333 2.75 13.616 2.945C13.898 3.14 14.035 3.501 14.102 3.677L14.795 5.507C14.837 5.616 14.727 5.723 14.619 5.678L14.619 5.678C14.51 5.633 14.508 5.48 14.615 5.432L16.399 4.629C16.571 4.551 16.923 4.393 17.261 4.455C17.598 4.516 17.871 4.789 18.004 4.923L19.077 5.996C19.211 6.129 19.484 6.402 19.545 6.739C19.607 7.077 19.449 7.429 19.371 7.601L18.568 9.385C18.52 9.492 18.367 9.49 18.322 9.381L18.322 9.381C18.277 9.273 18.384 9.163 18.493 9.205L20.323 9.898C20.499 9.965 20.86 10.102 21.055 10.384C21.25 10.667 21.25 11.053 21.25 11.242L21.25 12.758C21.25 12.947 21.25 13.333 21.055 13.616C20.86 13.898 20.499 14.035 20.323 14.102L18.493 14.795C18.384 14.837 18.277 14.727 18.322 14.619L18.322 14.619C18.367 14.51 18.52 14.508 18.568 14.615L19.371 16.399C19.449 16.571 19.607 16.923 19.545 17.261C19.484 17.598 19.211 17.871 19.077 18.004L18.004 19.077C17.871 19.211 17.598 19.484 17.261 19.545C16.923 19.607 16.571 19.449 16.399 19.371L14.615 18.568C14.508 18.52 14.51 18.367 14.619 18.322L14.619 18.322C14.727 18.277 14.837 18.384 14.795 18.493L14.102 20.323C14.035 20.499 13.898 20.86 13.616 21.055C13.333 21.25 12.947 21.25 12.758 21.25L11.242 21.25C11.053 21.25 10.667 21.25 10.384 21.055C10.102 20.86 9.965 20.499 9.898 20.323L9.205 18.493C9.163 18.384 9.273 18.277 9.381 18.322L9.381 18.322C9.49 18.367 9.492 18.52 9.385 18.568L7.601 19.371C7.429 19.449 7.077 19.607 6.739 19.545C6.402 19.484 6.129 19.211 5.996 19.077L4.923 18.004C4.789 17.871 4.516 17.598 4.455 17.261C4.393 16.923 4.551 16.571 4.629 16.399L5.432 14.615C5.48 14.508 5.633 14.51 5.678 14.619L5.678 14.619C5.723 14.727 5.616 14.837 5.507 14.795L3.677 14.102C3.501 14.035 3.14 13.898 2.945 13.616C2.75 13.333 2.75 12.947 2.75 12.758L2.75 11.242C2.75 11.053 2.75 10.667 2.945 10.384C3.14 10.102 3.501 9.965 3.677 9.898L5.507 9.205C5.616 9.163 5.723 9.273 5.678 9.381L5.678 9.381C5.633 9.49 5.48 9.492 5.432 9.385L4.629 7.601C4.551 7.429 4.393 7.077 4.455 6.739C4.516 6.402 4.789 6.129 4.923 5.996L5.996 4.923C6.129 4.789 6.402 4.516 6.739 4.455C7.077 4.393 7.429 4.551 7.601 4.629L9.385 5.432C9.492 5.48 9.49 5.633 9.381 5.678Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"hole\"><path d=\"M8.875 12A3.125 3.125 0 1 1 15.125 12A3.125 3.125 0 1 1 8.875 12Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "server": {
    "fx": {
      "t": "variable",
      "on": [
        "d0",
        "d1"
      ],
      "mode": "iterative"
    },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"rack\"><path d=\"M3.75 9.6C3.75 7.185 3.75 5.654 4.702 4.702C5.654 3.75 7.185 3.75 9.6 3.75L14.4 3.75C16.815 3.75 18.346 3.75 19.298 4.702C20.25 5.654 20.25 7.185 20.25 9.6L20.25 14.4C20.25 16.815 20.25 18.346 19.298 19.298C18.346 20.25 16.815 20.25 14.4 20.25L9.6 20.25C7.185 20.25 5.654 20.25 4.702 19.298C3.75 18.346 3.75 16.815 3.75 14.4Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"shelf\"><path d=\"M4.5 12L19.5 12\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"d0\" data-vc=\"0\"><path d=\"M7.16 8A0.84 0.84 0 1 1 8.84 8A0.84 0.84 0 1 1 7.16 8Z\" fill=\"currentColor\"/></g><g data-l=\"d1\" data-vc=\"1\"><path d=\"M7.16 16A0.84 0.84 0 1 1 8.84 16A0.84 0.84 0 1 1 7.16 16Z\" fill=\"currentColor\"/></g><g data-l=\"slots\"><path d=\"M12 8L16 8M12 16L16 16\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "bot": {
    "fx": {
      "t": "keys",
      "on": [
        "eyes"
      ],
      "o": [
        12,
        14
      ],
      "sy": [
        0.1,
        1,
        0.1
      ],
      "ms": 420
    },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"antenna\"><path d=\"M12 4L12 8\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"tip\"><path d=\"M10.4 3.6A1.6 1.6 0 1 1 13.6 3.6A1.6 1.6 0 1 1 10.4 3.6Z\" fill=\"currentColor\"/></g><g data-l=\"ears\"><path d=\"M2.75 14L4 14M20 14L21.25 14\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"head\"><path d=\"M4.75 14C4.75 12.185 4.75 10.654 5.702 9.702C6.654 8.75 8.185 8.75 10 8.75L14 8.75C15.815 8.75 17.346 8.75 18.298 9.702C19.25 10.654 19.25 12.185 19.25 14L19.25 14C19.25 15.815 19.25 17.346 18.298 18.298C17.346 19.25 15.815 19.25 14 19.25L10 19.25C8.185 19.25 6.654 19.25 5.702 18.298C4.75 17.346 4.75 15.815 4.75 14Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"eyes\"><path d=\"M9 13L9 15M15 13L15 15\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "sparkles": {
    "fx": [
      {
        "t": "keys",
        "on": [
          "big"
        ],
        "o": [
          11,
          13
        ],
        "s": [
          0.82,
          1.05
        ]
      },
      {
        "t": "keys",
        "on": [
          "small"
        ],
        "o": [
          19,
          5
        ],
        "s": [
          1.3,
          0.6
        ],
        "ms": 380
      }
    ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"big\"><path d=\"M9.435 8.005C10.081 5.601 10.31 4.751 11 4.751C11.69 4.751 11.919 5.601 12.565 8.005L13.156 10.208C13.212 10.415 13.251 10.56 13.346 10.654C13.44 10.749 13.585 10.788 13.792 10.844L15.995 11.435C18.399 12.081 19.249 12.31 19.249 13C19.249 13.69 18.399 13.919 15.995 14.565L13.792 15.156C13.585 15.212 13.44 15.251 13.346 15.346C13.251 15.44 13.212 15.585 13.156 15.792L12.565 17.995C11.919 20.399 11.69 21.249 11 21.249C10.31 21.249 10.081 20.399 9.435 17.995L8.844 15.792C8.788 15.585 8.749 15.44 8.654 15.346C8.56 15.251 8.415 15.212 8.208 15.156L6.005 14.565C3.601 13.919 2.751 13.69 2.751 13C2.751 12.31 3.601 12.081 6.005 11.435L8.208 10.844C8.415 10.788 8.56 10.749 8.654 10.654C8.749 10.56 8.788 10.415 8.844 10.208Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"small\"><path d=\"M18.396 3.148C18.646 2.314 18.739 2 19 2C19.261 2 19.354 2.314 19.604 3.148L19.835 3.923C19.858 4 19.875 4.054 19.91 4.09C19.946 4.125 20 4.142 20.077 4.165L20.852 4.396C21.686 4.646 22 4.739 22 5C22 5.261 21.686 5.354 20.852 5.604L20.077 5.835C20 5.858 19.946 5.875 19.91 5.91C19.875 5.946 19.858 6 19.835 6.077L19.604 6.852C19.354 7.686 19.261 8 19 8C18.739 8 18.646 7.686 18.396 6.852L18.165 6.077C18.142 6 18.125 5.946 18.09 5.91C18.054 5.875 18 5.858 17.923 5.835L17.148 5.604C16.314 5.354 16 5.261 16 5C16 4.739 16.314 4.646 17.148 4.396L17.923 4.165C18 4.142 18.054 4.125 18.09 4.09C18.125 4.054 18.142 4 18.165 3.923Z\" fill=\"currentColor\"/></g></g></svg>"
  },
  "globe": {
    "fx": {
      "t": "turn",
      "on": [
        "west",
        "east",
        "back"
      ],
      "at": [
        -30.74,
        30.74,
        -92.22
      ],
      "step": 61.48,
      "ms": 900,
      "o": [
        12,
        12
      ],
      "edge": [
        66,
        90
      ],
      "fill": {
        "edge": [
          38,
          54
        ]
      }
    },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"ring\"><path d=\"M2.75 12A9.25 9.25 0 1 1 21.25 12A9.25 9.25 0 1 1 2.75 12Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"west\"><path d=\"M12 2.75A4.6 9.25 0 0 0 12 21.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"east\"><path d=\"M12 2.75A4.6 9.25 0 0 1 12 21.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"equator\"><path d=\"M2.75 12L21.25 12\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"back\" opacity=\"0\"><path d=\"M12 2.75A8.993 9.25 0 0 0 12 21.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  }
};

/* ── Additional rail icons for the workspace panel (kubai pack geometry) ── */
var KFX2 = {
  "briefcase": {
    "fx": { "t": "wiggle", "on": "all", "o": [12,3], "deg": 7, "hz": 2.4 },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"handle\"><path d=\"M9 7.75V6A1.5 1.5 0 0 1 10.5 3.75H13.5A1.5 1.5 0 0 1 15 6V7.75\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"case\"><path d=\"M3.75 12.7C3.75 10.657 3.75 9.361 4.555 8.555C5.361 7.75 6.657 7.75 8.7 7.75L15.3 7.75C17.343 7.75 18.639 7.75 19.445 8.555C20.25 9.361 20.25 10.657 20.25 12.7L20.25 15.3C20.25 17.343 20.25 18.639 19.445 19.445C18.639 20.25 17.343 20.25 15.3 20.25L8.7 20.25C6.657 20.25 5.361 20.25 4.555 19.445C3.75 18.639 3.75 17.343 3.75 15.3Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"seam\"><path d=\"M3.75 13L20.25 13\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "layers": {
    "fx": [ { "t": "keys", "on": ["top"], "y": [-1.6, 0.3], "ms": 320 }, { "t": "keys", "on": ["l2"], "y": [-0.8, 0.15], "ms": 320 } ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"l3\"><path d=\"M4 16.66L12 20.02L20 16.66\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"l2\"><path d=\"M4 12.56L12 15.92L20 12.56\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"top\"><path d=\"M7.218 9.811C5.261 8.989 4.375 8.618 4.375 7.82C4.375 7.022 5.261 6.651 7.218 5.829L10.954 4.259C11.386 4.078 11.698 3.947 12 3.947C12.302 3.947 12.614 4.078 13.046 4.259L16.782 5.829C18.739 6.651 19.625 7.022 19.625 7.82C19.625 8.618 18.739 8.989 16.782 9.811L13.046 11.381C12.614 11.562 12.302 11.693 12 11.693C11.698 11.693 11.386 11.562 10.954 11.381Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "folder": {
    "fx": [ { "t": "keys", "on": ["front"], "o": [12,19], "gy": [0.5], "ms": 300 }, { "t": "bounce", "on": "all", "o": [12,20], "amp": 0.5 } ],
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"folder\"><path d=\"M2.75 7.675C2.75 6.468 2.75 5.702 3.226 5.226C3.702 4.75 4.468 4.75 5.675 4.75L7.923 4.75C8.45 4.75 8.825 4.75 9.123 4.901C9.422 5.052 9.643 5.355 9.955 5.78L10.915 7.088C11.115 7.361 11.257 7.556 11.449 7.653C11.641 7.75 11.882 7.75 12.221 7.75L16.3 7.75C18.343 7.75 19.639 7.75 20.445 8.555C21.25 9.361 21.25 10.657 21.25 12.7L21.25 13.4C21.25 15.815 21.25 17.346 20.298 18.298C19.346 19.25 17.815 19.25 15.4 19.25L8.6 19.25C6.185 19.25 4.654 19.25 3.702 18.298C2.75 17.346 2.75 15.815 2.75 13.4Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"front\"><path d=\"M6.9 11.25L17.1 11.25\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  },
  "terminal": {
    "fx": { "t": "keys", "on": ["cursor"], "a": [0,1,0,1], "ms": 720 },
    "markup": "<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 24 24\" width=\"24\" height=\"24\" data-variant=\"outline\" data-s=\"1.5\"><g data-l=\"all\"><g data-l=\"window\"><path d=\"M2.75 10.6C2.75 8.185 2.75 6.654 3.702 5.702C4.654 4.75 6.185 4.75 8.6 4.75L15.4 4.75C17.815 4.75 19.346 4.75 20.298 5.702C21.25 6.654 21.25 8.185 21.25 10.6L21.25 13.4C21.25 15.815 21.25 17.346 20.298 18.298C19.346 19.25 17.815 19.25 15.4 19.25L8.6 19.25C6.185 19.25 4.654 19.25 3.702 18.298C2.75 17.346 2.75 15.815 2.75 13.4Z\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"prompt\"><path d=\"M7 9L10 12L7 15\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g><g data-l=\"cursor\"><path d=\"M12.5 15L16.5 15\" fill=\"none\" stroke=\"currentColor\" stroke-width=\"1.5\" stroke-linecap=\"round\" stroke-linejoin=\"round\" pathLength=\"1\"/></g></g></svg>"
  }
};
Object.assign(KFX, KFX2);
(function () {
  var seq = 0;
  function wire(svg) {
    var name = svg.getAttribute('data-kfx');
    var ic = KFX[name];
    if (!ic) return;
    seq += 1;
    var ns = 'kfx' + seq + '_';
    var html = ic.markup.replace(/id="([a-z0-9-]+)"/gi, function (m, id) {
      return 'id="' + ns + id;
    });
    var tmp = document.createElement('div');
    tmp.innerHTML = html;
    var newSvg = tmp.querySelector('svg');
    var size = svg.getAttribute('data-size');
    if (size) { newSvg.setAttribute('width', size); newSvg.setAttribute('height', size); }
    // preserve the host's css class/attributes (e.g. .p-rail-icon-svg) on the new svg
    Array.prototype.slice.call(svg.attributes).forEach(function (a) {
      if (['data-kfx', 'data-size'].indexOf(a.name) === -1) newSvg.setAttribute(a.name, a.value);
    });
    svg.replaceWith(newSvg);
    var ctrl = window.kubaiLineMotion.attach(newSvg, ic.fx);
    // play when the nearest interactive parent is hovered
    var host = svg.closest('button, a, .p-rail-item, .ws-rail-item') || newSvg;
    host.addEventListener('mouseenter', function () { ctrl.hover(true); });
    host.addEventListener('mouseleave', function () { ctrl.hover(false); });
  }
  function init() {
    document.querySelectorAll('svg[data-kfx]').forEach(wire);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
  window.kfxInit = init; // re-run after dynamic page switches if needed
})();
