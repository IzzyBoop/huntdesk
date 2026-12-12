// Ink globe: country outlines on a slowly turning wireframe globe, drawn behind the page.
// It is decoration: hidden from screen readers, drawn only on wide windows, and still when
// the computer asks for reduced motion. Put it behind any element:
//
//   <main class="ink-behind" data-ink-globe>                    turning, with random arcs
//   <main class="ink-behind" data-ink-globe data-ink-globe-mark="-2.96,58.98">
//                                                               swaying around a marked place
//
// The arcs are random (weighted towards a handful of busy places)
// and show no real activity, so they're left out when a place is marked.
(() => {
  'use strict';

  const root = document.documentElement;
  const script = document.currentScript;
  const WORLD_URL = new URL('ink-world.json', (script && script.src) || window.location.href).href;
  const wide = window.matchMedia('(min-width: 900px)');
  const still = window.matchMedia('(prefers-reduced-motion: reduce)');

  const RAD = Math.PI / 180;
  const TILT = 18 * RAD; // seen from a little above the equator
  const TURN_SECONDS = 160; // one full turn
  const FRAME_MS = 1000 / 30;
  const STILL_CENTRE = 40; // longitude facing you when the globe doesn't move
  const MAX_ARCS = 4;
  const SWAY = 22; // degrees either side of a marked place
  const SWAY_SECONDS = 40; // one sway there and back

  // How often each country starts or ends an arc. Anything else can still turn up now and then.
  const ORIGINS = { RUS: 6, CHN: 6, PRK: 4, IRN: 4, BLR: 1, PAK: 1, VNM: 1, NGA: 1, BRA: 1 };
  const TARGETS = {
    USA: 6, UKR: 4, GBR: 3, DEU: 3, ISR: 3, TWN: 3, KOR: 3, JPN: 2, FRA: 2, IND: 2, AUS: 2,
    CAN: 2, POL: 1, NLD: 1, ITA: 1, SAU: 1, ARE: 1,
  };
  const ANY_COUNTRY = 0.15;

  let canvas = null;
  let ctx = null;
  let frame = 0; // a pending animation frame
  let timer = 0; // the wait until the next one
  let nextArc = 0;
  let arcs = [];
  let colours = { line: '#888', arc: '#c33' };
  let world = null; // { rings: [Float64Array...], places: Map(id -> [lon, lat]) }
  let loading = null;
  let host = null; // the element the globe sits behind
  let mark = null; // [lon, lat] of a marked place
  let arcsOn = true;
  const grid = graticule();

  // ---------- Shapes ----------

  // Each ring is stored as triples per point: cos(lat), sin(lat), lon in radians, plus the
  // lon's cos and sin, so turning the globe needs no trigonometry per point.
  function ring(lonLat, closed) {
    const n = lonLat.length / 2;
    const out = new Float64Array(n * 4);
    for (let i = 0; i < n; i += 1) {
      const lon = lonLat[i * 2] * RAD;
      const lat = lonLat[i * 2 + 1] * RAD;
      out[i * 4] = Math.cos(lat);
      out[i * 4 + 1] = Math.sin(lat);
      out[i * 4 + 2] = Math.cos(lon);
      out[i * 4 + 3] = Math.sin(lon);
    }
    out.closed = closed;
    return out;
  }

  function graticule() {
    const rings = [];
    for (let lon = -180; lon < 180; lon += 30) {
      const pts = [];
      for (let lat = -90; lat <= 90; lat += 3) pts.push(lon, lat);
      rings.push(ring(pts, false));
    }
    for (let lat = -60; lat <= 60; lat += 30) {
      const pts = [];
      for (let lon = -180; lon < 180; lon += 3) pts.push(lon, lat);
      rings.push(ring(pts, true));
    }
    return rings;
  }

  function loadWorld() {
    if (!loading) {
      loading = fetch(WORLD_URL)
        .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
        .then((data) => {
          const rings = [];
          const places = new Map();
          for (const c of data.countries) {
            places.set(c.id, c.at);
            for (const r of c.rings) rings.push(ring(r.map((v) => v / 10), true));
          }
          world = { rings, places };
        })
        .catch(() => {
          world = { rings: [], places: new Map() }; // the grid alone still looks fine
        });
    }
    return loading;
  }

  // ---------- Projection ----------

  // Orthographic view with the given longitude facing you. Returns x, y on the unit disc and
  // z (towards you); z < 0 is the far side.
  function view(centre) {
    const c = centre * RAD;
    return { cosC: Math.cos(c), sinC: Math.sin(c), cosT: Math.cos(TILT), sinT: Math.sin(TILT) };
  }

  function project(v, cosLat, sinLat, cosLon, sinLon, out) {
    const cosD = cosLon * v.cosC + sinLon * v.sinC; // cos(lon - centre)
    const sinD = sinLon * v.cosC - cosLon * v.sinC; // sin(lon - centre)
    out[0] = cosLat * sinD;
    out[1] = v.cosT * sinLat - v.sinT * cosLat * cosD;
    out[2] = v.sinT * sinLat + v.cosT * cosLat * cosD;
    return out;
  }

  function strokeRings(rings, v, cx, cy, r) {
    const p = [0, 0, 0];
    ctx.beginPath();
    for (const pts of rings) {
      const n = pts.length / 4;
      const count = pts.closed ? n + 1 : n;
      let drawing = false;
      for (let k = 0; k < count; k += 1) {
        const i = (k % n) * 4;
        project(v, pts[i], pts[i + 1], pts[i + 2], pts[i + 3], p);
        if (p[2] < 0) {
          drawing = false;
          continue;
        }
        const x = cx + p[0] * r;
        const y = cy - p[1] * r;
        if (drawing) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
        drawing = true;
      }
    }
    ctx.stroke();
  }

  // ---------- Arcs ----------

  function weighted(table) {
    const places = world.places;
    if (Math.random() < ANY_COUNTRY || places.size === 0) {
      const ids = [...places.keys()];
      return ids.length ? ids[Math.floor(Math.random() * ids.length)] : null;
    }
    const ids = Object.keys(table).filter((id) => places.has(id));
    let roll = Math.random() * ids.reduce((sum, id) => sum + table[id], 0);
    for (const id of ids) {
      roll -= table[id];
      if (roll <= 0) return id;
    }
    return ids[ids.length - 1] || null;
  }

  function unit(lon, lat) {
    const a = lon * RAD;
    const b = lat * RAD;
    return [Math.cos(b) * Math.cos(a), Math.cos(b) * Math.sin(a), Math.sin(b)];
  }

  // Points along the great circle from a to b, raised in the middle like a flight path.
  function arcPath(a, b) {
    const ua = unit(a[0], a[1]);
    const ub = unit(b[0], b[1]);
    const dot = Math.max(-1, Math.min(1, ua[0] * ub[0] + ua[1] * ub[1] + ua[2] * ub[2]));
    const angle = Math.acos(dot);
    const steps = 48;
    const lift = 0.06 + 0.22 * (angle / Math.PI);
    const pts = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const s = Math.sin(angle);
      const wa = Math.sin((1 - t) * angle) / s;
      const wb = Math.sin(t * angle) / s;
      const x = wa * ua[0] + wb * ub[0];
      const y = wa * ua[1] + wb * ub[1];
      const z = wa * ua[2] + wb * ub[2];
      const lat = Math.asin(Math.max(-1, Math.min(1, z)));
      const lon = Math.atan2(y, x);
      pts.push([Math.cos(lat), Math.sin(lat), Math.cos(lon), Math.sin(lon), 1 + lift * Math.sin(Math.PI * t)]);
    }
    return { pts, angle };
  }

  function newArc(now, v) {
    for (let tries = 0; tries < 12; tries += 1) {
      const from = weighted(ORIGINS);
      const to = weighted(TARGETS);
      if (!from || !to || from === to) continue;
      const a = world.places.get(from);
      const b = world.places.get(to);
      const { pts, angle } = arcPath(a, b);
      if (angle < 15 * RAD) continue;
      // Keep to arcs you can mostly see: the middle of the path faces you.
      const mid = pts[pts.length >> 1];
      const p = project(v, mid[0], mid[1], mid[2], mid[3], [0, 0, 0]);
      if (p[2] < 0.15) continue;
      const travel = 1.4 + angle * 0.9;
      return { pts, born: now, travel, drain: 1.1, ring: 1.0 };
    }
    return null;
  }

  // Draw the part of an arc between fractions t0 and t1, hiding what's behind the globe.
  function strokeArc(arc, t0, t1, v, cx, cy, r) {
    const pts = arc.pts;
    const last = pts.length - 1;
    const i0 = Math.floor(t0 * last);
    const i1 = Math.ceil(t1 * last);
    const p = [0, 0, 0];
    let drawing = false;
    ctx.beginPath();
    for (let i = i0; i <= i1; i += 1) {
      const q = pts[i];
      project(v, q[0], q[1], q[2], q[3], p);
      const x = p[0] * q[4];
      const y = p[1] * q[4];
      const hidden = p[2] < 0 && x * x + y * y < 1;
      if (hidden) {
        drawing = false;
        continue;
      }
      if (drawing) ctx.lineTo(cx + x * r, cy - y * r);
      else ctx.moveTo(cx + x * r, cy - y * r);
      drawing = true;
    }
    ctx.stroke();
  }

  function endPoint(arc, index, v, cx, cy, r) {
    const q = arc.pts[index];
    const p = project(v, q[0], q[1], q[2], q[3], [0, 0, 0]);
    return p[2] < 0 ? null : [cx + p[0] * r, cy - p[1] * r];
  }

  function dot(at, radius) {
    ctx.beginPath();
    ctx.arc(at[0], at[1], radius, 0, Math.PI * 2);
    ctx.fill();
  }

  function reticle(at, radius) {
    ctx.beginPath();
    ctx.arc(at[0], at[1], radius, 0, Math.PI * 2);
    ctx.stroke();
  }

  // Moving: each arc runs out from its origin, a reticle opens where it lands, and the line
  // drains away. Still: the arcs are drawn whole, with a reticle on each landing point.
  function drawArcs(now, moving, v, cx, cy, r, dpr) {
    ctx.strokeStyle = colours.arc;
    ctx.fillStyle = colours.arc;
    ctx.lineWidth = 1.4 * dpr;
    if (moving) arcs = arcs.filter((a) => (now - a.born) / 1000 < a.travel + a.drain);
    for (const arc of arcs) {
      const age = moving ? (now - arc.born) / 1000 : arc.travel;
      const head = Math.min(1, age / arc.travel);
      const drained = (age - arc.travel) / arc.drain;
      let tail = 0;
      if (moving) tail = age < arc.travel ? Math.max(0, head - 0.45) : Math.min(1, 0.55 + drained * 0.45);
      ctx.globalAlpha = 0.75;
      if (head > tail) strokeArc(arc, tail, head, v, cx, cy, r);

      const start = endPoint(arc, 0, v, cx, cy, r);
      if (start && tail < 0.05) dot(start, 2.2 * dpr);

      const end = endPoint(arc, arc.pts.length - 1, v, cx, cy, r);
      const landed = age - arc.travel;
      if (end && !moving) {
        dot(end, 2.2 * dpr);
        reticle(end, 8 * dpr);
      } else if (end && landed > 0 && landed < arc.ring) {
        const k = landed / arc.ring;
        ctx.globalAlpha = 0.8 * (1 - k);
        dot(end, 2.2 * dpr);
        reticle(end, (3 + 13 * k) * dpr);
      }
    }
    ctx.globalAlpha = 1;
  }

  // ---------- Drawing ----------

  function readColours() {
    const css = window.getComputedStyle(root);
    colours = {
      line: css.getPropertyValue('--border').trim() || colours.line,
      arc: css.getPropertyValue('--sun').trim() || css.getPropertyValue('--accent').trim() || colours.arc,
    };
  }

  // The marked place: a dot and a ring that keeps opening (one still ring if motion is off).
  function drawMark(now, moving, v, cx, cy, r, dpr) {
    const p = project(v, Math.cos(mark[1] * RAD), Math.sin(mark[1] * RAD), Math.cos(mark[0] * RAD), Math.sin(mark[0] * RAD), [0, 0, 0]);
    if (p[2] < 0) return;
    const at = [cx + p[0] * r, cy - p[1] * r];
    ctx.fillStyle = colours.arc;
    ctx.strokeStyle = colours.arc;
    ctx.lineWidth = 1.4 * dpr;
    dot(at, 3 * dpr);
    if (moving) {
      const k = ((now / 1000) % 2.4) / 2.4;
      ctx.globalAlpha = 0.85 * (1 - k);
      reticle(at, (4 + 18 * k) * dpr);
      ctx.globalAlpha = 1;
    } else {
      reticle(at, 10 * dpr);
    }
  }

  // Which longitude faces you: turning all the way round, or swaying around the mark.
  function centreAt(now, moving) {
    if (mark) {
      if (!moving) return mark[0];
      return mark[0] + SWAY * Math.sin(((now / 1000) / SWAY_SECONDS) * Math.PI * 2);
    }
    return moving ? STILL_CENTRE - ((now / 1000 / TURN_SECONDS) * 360) % 360 : STILL_CENTRE;
  }

  function size() {
    if (!canvas) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const box = canvas.getBoundingClientRect();
    const w = Math.max(1, Math.round(box.width * dpr));
    if (canvas.width !== w) {
      canvas.width = w; // this clears the canvas, so draw again
      canvas.height = w;
      schedule();
    }
  }

  function draw(now) {
    const dpr = canvas.width / Math.max(1, canvas.getBoundingClientRect().width);
    const w = canvas.width;
    const cx = w / 2;
    const cy = w / 2;
    const r = w * 0.36;
    const moving = !still.matches;
    const v = view(centreAt(now, moving));

    ctx.clearRect(0, 0, w, w);
    ctx.strokeStyle = colours.line;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';

    // Rim, and a dashed ring around it.
    ctx.lineWidth = 2 * dpr;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.lineWidth = 1 * dpr;
    ctx.setLineDash([1.5 * dpr, 7 * dpr]);
    ctx.beginPath();
    ctx.arc(cx, cy, r * 1.11, 0, Math.PI * 2);
    ctx.stroke();
    ctx.setLineDash([]);

    ctx.globalAlpha = 0.6;
    ctx.lineWidth = 0.8 * dpr;
    strokeRings(grid, v, cx, cy, r);
    ctx.globalAlpha = 1;

    if (world) {
      ctx.lineWidth = 1 * dpr;
      strokeRings(world.rings, v, cx, cy, r);
      if (mark) drawMark(now, moving, v, cx, cy, r, dpr);
      if (world.places.size && arcsOn && !mark) {
        if (moving) {
          if (now >= nextArc && arcs.length < MAX_ARCS) {
            const arc = newArc(now, v);
            if (arc) arcs.push(arc);
            nextArc = now + 900 + Math.random() * 1300;
          }
        } else if (arcs.length === 0) {
          for (let i = 0; i < 3; i += 1) {
            const arc = newArc(now, v);
            if (arc) arcs.push(arc);
          }
        }
        drawArcs(now, moving, v, cx, cy, r, dpr);
      }
      canvas.dataset.ready = 'true';
    }
  }

  // Wait between frames with a timer rather than asking for every animation frame: asking
  // for every one keeps the browser redrawing the page 60 times a second.
  function tick(now) {
    frame = 0;
    window.clearTimeout(timer);
    timer = 0;
    if (!canvas) return;
    draw(now);
    if (!still.matches) timer = window.setTimeout(schedule, FRAME_MS);
  }

  function schedule() {
    if (canvas && !frame) frame = window.requestAnimationFrame(tick);
  }

  function stop() {
    window.cancelAnimationFrame(frame);
    window.clearTimeout(timer);
    frame = 0;
    timer = 0;
  }

  // ---------- Showing and hiding ----------

  function readHost() {
    host = document.querySelector('[data-ink-globe]');
    mark = null;
    arcsOn = true;
    if (!host) return;
    const parts = (host.dataset.inkGlobeMark || '').split(',').map(Number);
    if (parts.length === 2 && parts.every(Number.isFinite) && Math.abs(parts[1]) <= 90) mark = parts;
    arcsOn = host.dataset.inkGlobeArcs !== 'off';
  }

  function update() {
    const want = !!host && wide.matches;
    if (want && !canvas) {
      canvas = document.createElement('canvas');
      canvas.className = 'ink-globe';
      canvas.setAttribute('aria-hidden', 'true');
      host.prepend(canvas);
      ctx = canvas.getContext('2d');
      arcs = [];
      loadWorld().then(() => {
          schedule();
      });
    } else if (!want && canvas) {
      stop();
      canvas.remove();
      canvas = null;
      ctx = null;
      arcs = [];
      return;
    }
    if (canvas) {
      readColours();
      size();
      schedule();
    }
  }

  // Redraw in the new colours when the palette changes.
  new MutationObserver(update).observe(root, {
    attributes: true,
    attributeFilter: ['data-theme', 'data-palette'],
  });
  wide.addEventListener('change', update);
  still.addEventListener('change', () => {
    arcs = [];
    update();
  });
  window.addEventListener('resize', size);
  function start() {
    readHost();
    update();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
