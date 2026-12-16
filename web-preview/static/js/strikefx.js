// Display-only strike feedback: a transparent 2D canvas laid over the WebGL viewer.
// Every effect is anchored to a WORLD-space hit point and re-projected each frame, so it
// follows the rock while you orbit. Nothing here touches physics, density or the staging API.
//
//   chip   - angular, tumbling fragments of stone, lit on one facet and shaded on the other,
//            thrown out of the hit on a gravity arc (the main "stone breaking" read)
//   dust   - soft pale puffs that bloom out of the hit and thin away, ~0.5-0.9 s
//   grit   - fine fast specks around the chips
//   spark  - a few short warm streaks, ~100 ms (the "tick" of metal on stone; Hammer/Drill only)
//   reject - a brief cool-grey ring when a strike was refused (split guard, no material)
//
// The dent that stays behind is drawn by the rock shader itself (dents.js); there is no overlay
// ring any more. Sizes and speeds are authored in screen pixels at the zoom the strike happened at
// (converted to world units on spawn), so a strike always reads clearly and scales if you zoom.

// Sized for pinholes: a Chisel is a tiny fleck burst; Drill is bigger but still modest.
const CHIP_COUNT = { 1: 6, 100: 12, 1000: 18 };
const CHIP_SIZE = { 1: [2.4, 5.0], 100: [3.4, 7.2], 1000: [4.2, 9.0] }; // px, min..max
const CHIP_SPEED = { 1: [110, 250], 100: [140, 320], 1000: [165, 390] }; // px / s
const DUST_COUNT = { 1: 2, 100: 4, 1000: 7 };
const DUST_SIZE = { 1: [4, 9], 100: [6, 13], 1000: [8, 17] }; // px radius at end of life
const GRIT_COUNT = { 1: 5, 100: 11, 1000: 17 };
const SPARK_COUNT = { 1: 0, 100: 2, 1000: 4 };
const REJECT_LIFE = 1.4;
const GRAVITY_PX = 400; // px / s^2 pulling chips down the screen's world-down direction
const TOOL_SCALE = { 1: 0.75, 100: 1.15, 1000: 1.65 };

function scaleFor(map, k) {
  if (map[k] != null) return map[k];
  return k >= 1000 ? map[1000] : k >= 100 ? map[100] : map[1];
}

function rand(a, b) {
  return a + Math.random() * (b - a);
}

function smooth(e0, e1, x) {
  const t = Math.min(1, Math.max(0, (x - e0) / (e1 - e0)));
  return t * t * (3 - 2 * t);
}

/** A jagged 5-6 vertex shard in unit space (long axis ~1), so no two chips look alike. */
function makeShard() {
  const n = Math.random() < 0.5 ? 5 : 6;
  const stretch = rand(1.0, 1.7);
  const pts = [];
  const phase = Math.random() * Math.PI * 2;
  for (let i = 0; i < n; i++) {
    const a = phase + ((i + rand(-0.28, 0.28)) / n) * Math.PI * 2;
    const r = rand(0.55, 1.0);
    pts.push([Math.cos(a) * r * stretch, Math.sin(a) * r]);
  }
  return pts;
}

export class StrikeFx {
  /**
   * @param {object} opts
   * @param {HTMLCanvasElement} opts.viewer   the WebGL canvas the overlay sits on
   * @param {import("three").PerspectiveCamera} opts.camera
   * @param {typeof import("three")} opts.THREE
   */
  constructor({ viewer, camera, THREE }) {
    this.viewer = viewer;
    this.camera = camera;
    this.THREE = THREE;
    this.canvas = document.createElement("canvas");
    this.canvas.id = "strikeFx";
    this.canvas.setAttribute("aria-hidden", "true");
    Object.assign(this.canvas.style, {
      position: "absolute",
      pointerEvents: "none",
      zIndex: "2",
    });
    viewer.parentElement.appendChild(this.canvas);
    this.ctx = this.canvas.getContext("2d");
    this.rejects = [];
    this.particles = [];
    this._v = new THREE.Vector3();
    this._w = 0;
    this._h = 0;
  }

  /** Register a strike. point/normal are world-space arrays; normal points out of the rock. */
  strike({ point, normal, k = 1, kind = "hit" }) {
    const THREE = this.THREE;
    const p = new THREE.Vector3(point[0], point[1], point[2]);
    let n = normal ? new THREE.Vector3(normal[0], normal[1], normal[2]) : new THREE.Vector3(0, 1, 0);
    if (n.lengthSq() < 1e-8) n.set(0, 1, 0);
    n.normalize();
    // Tangent basis on the surface for the sideways spread of the fragments.
    const helper = Math.abs(n.y) < 0.9 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0);
    const t1 = new THREE.Vector3().crossVectors(n, helper).normalize();
    const t2 = new THREE.Vector3().crossVectors(n, t1).normalize();
    const s = scaleFor(TOOL_SCALE, k);

    if (kind === "reject") {
      this.rejects.push({ p, n, t1, t2, r: 0.045 * s, age: 0 });
      if (this.rejects.length > 6) this.rejects.shift();
      return;
    }

    // px -> world at this zoom, so authored pixel sizes/speeds hold regardless of the camera.
    const w = 1 / Math.max(1e-3, this._pxPerWorld(p));
    const up = new THREE.Vector3(0, 1, 0);
    const spawn = p.clone().addScaledVector(n, 0.004);
    const spread = () =>
      n
        .clone()
        .multiplyScalar(rand(0.45, 1.0))
        .addScaledVector(t1, rand(-0.95, 0.95))
        .addScaledVector(t2, rand(-0.95, 0.95))
        .addScaledVector(up, rand(0.05, 0.55))
        .normalize();

    const [sMin, sMax] = scaleFor(CHIP_SIZE, k);
    const [vMin, vMax] = scaleFor(CHIP_SPEED, k);
    const nChip = scaleFor(CHIP_COUNT, k);
    for (let i = 0; i < nChip; i++) {
      // Skew small: mostly small flakes, a few real chunks.
      const big = Math.pow(Math.random(), 2.2);
      const size = (sMin + (sMax - sMin) * big) * w;
      // Bigger pieces are heavier and slower.
      const speed = (vMin + (vMax - vMin) * Math.random()) * (1 - 0.35 * big) * w;
      this.particles.push({
        kind: "chip",
        pos: spawn.clone().addScaledVector(t1, rand(-0.5, 0.5) * size).addScaledVector(t2, rand(-0.5, 0.5) * size),
        vel: spread().multiplyScalar(speed),
        age: 0,
        ttl: rand(0.55, 0.95),
        size,
        shard: makeShard(),
        rot: Math.random() * Math.PI * 2,
        spin: rand(-11, 11),
        flip: Math.random() * Math.PI * 2,
        flipRate: rand(4, 13),
        tone: rand(0.0, 1.0),
        grav: GRAVITY_PX * w,
      });
    }

    const [dMin, dMax] = scaleFor(DUST_SIZE, k);
    const nDust = scaleFor(DUST_COUNT, k);
    for (let i = 0; i < nDust; i++) {
      this.particles.push({
        kind: "dust",
        pos: spawn.clone(),
        vel: spread().multiplyScalar(rand(18, 70) * w),
        age: 0,
        ttl: rand(0.5, 0.9),
        size: rand(dMin, dMax) * w,
        grav: -26 * w, // a gentle rise, then it thins out
      });
    }

    const nGrit = scaleFor(GRIT_COUNT, k);
    for (let i = 0; i < nGrit; i++) {
      this.particles.push({
        kind: "grit",
        pos: spawn.clone(),
        vel: spread().multiplyScalar(rand(150, 420) * w),
        age: 0,
        ttl: rand(0.28, 0.6),
        size: rand(0.9, 1.7) * w,
        grav: GRAVITY_PX * 0.8 * w,
      });
    }

    const nSpark = scaleFor(SPARK_COUNT, k);
    for (let i = 0; i < nSpark; i++) {
      this.particles.push({
        kind: "spark",
        pos: spawn.clone(),
        vel: spread().multiplyScalar(rand(180, 360) * w),
        age: 0,
        ttl: rand(0.07, 0.13),
        size: 1,
        grav: GRAVITY_PX * 0.3 * w,
      });
    }
  }

  /** True while anything is animating (the viewer renders at full rate only then). */
  get active() {
    return this.rejects.length > 0 || this.particles.length > 0;
  }

  clear() {
    this.rejects.length = 0;
    this.particles.length = 0;
  }

  _syncSize() {
    const vr = this.viewer.getBoundingClientRect();
    const pr = this.viewer.parentElement.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(vr.width));
    const h = Math.max(1, Math.round(vr.height));
    if (w !== this._w || h !== this._h || dpr !== this._dpr) {
      this.canvas.width = Math.round(w * dpr);
      this.canvas.height = Math.round(h * dpr);
      this._w = w;
      this._h = h;
      this._dpr = dpr;
    }
    this.canvas.style.left = `${vr.left - pr.left}px`;
    this.canvas.style.top = `${vr.top - pr.top}px`;
    this.canvas.style.width = `${w}px`;
    this.canvas.style.height = `${h}px`;
  }

  /** Project a world point to canvas CSS pixels; null if behind the camera. */
  _project(p) {
    const v = this._v.copy(p).project(this.camera);
    if (v.z > 1 || v.z < -1) return null;
    return { x: (v.x * 0.5 + 0.5) * this._w, y: (-v.y * 0.5 + 0.5) * this._h };
  }

  /** Pixels per world unit at p (perspective). */
  _pxPerWorld(p) {
    const dist = this.camera.position.distanceTo(p);
    const fov = (this.camera.fov * Math.PI) / 180;
    const h = this._h || this.viewer.clientHeight || 600;
    return h / (2 * Math.tan(fov / 2) * Math.max(dist, 0.05));
  }

  /** 0..1: how squarely the surface at p faces the camera. */
  _facing(p, n) {
    const to = this.camera.position.clone().sub(p).normalize();
    return smooth(0.02, 0.28, to.dot(n));
  }

  _ring(c, e, alpha, rgb, width) {
    const f = this._facing(e.p, e.n);
    if (f <= 0.001 || alpha <= 0.002) return;
    const N = 28;
    c.beginPath();
    let started = false;
    for (let i = 0; i <= N; i++) {
      const a = (i / N) * Math.PI * 2;
      const q = e.p.clone().addScaledVector(e.t1, Math.cos(a) * e.r).addScaledVector(e.t2, Math.sin(a) * e.r);
      const s = this._project(q);
      if (!s) continue;
      if (!started) {
        c.moveTo(s.x, s.y);
        started = true;
      } else {
        c.lineTo(s.x, s.y);
      }
    }
    c.strokeStyle = `rgba(${rgb[0]},${rgb[1]},${rgb[2]},${(alpha * f).toFixed(3)})`;
    c.lineWidth = width;
    c.stroke();
  }

  /** One tumbling shard: lit facet, shadow facet, a hairline edge so it reads on pale rock. */
  _chip(c, q, sx, sy, px, alpha) {
    const flip = Math.cos(q.flip + q.age * q.flipRate); // pseudo-3D tumble: squashes through edge-on
    const sq = 0.28 + 0.72 * Math.abs(flip);
    const cr = Math.cos(q.rot + q.age * q.spin);
    const sr = Math.sin(q.rot + q.age * q.spin);
    const pts = q.shard.map(([x, y]) => {
      const u = x * px;
      const v = y * px * sq;
      return [sx + u * cr - v * sr, sy + u * sr + v * cr];
    });
    const lit = flip >= 0;
    const t = q.tone;
    const base = [196 + 26 * t, 186 + 24 * t, 170 + 22 * t];
    const dark = [104 + 22 * t, 96 + 20 * t, 88 + 18 * t];
    const rgb = (col, k) => `rgba(${col[0] * k | 0},${col[1] * k | 0},${col[2] * k | 0},${alpha.toFixed(3)})`;

    c.beginPath();
    pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.closePath();
    c.fillStyle = rgb(lit ? base : dark, 1);
    c.fill();

    // Second facet: the half of the shard turned away from the light.
    const half = Math.ceil(pts.length / 2);
    c.beginPath();
    c.moveTo(sx, sy);
    for (let i = 0; i <= half; i++) {
      const [x, y] = pts[i % pts.length];
      c.lineTo(x, y);
    }
    c.closePath();
    c.fillStyle = rgb(lit ? dark : base, 1);
    c.fill();

    c.beginPath();
    pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y)));
    c.closePath();
    c.strokeStyle = `rgba(48,42,38,${(alpha * 0.55).toFixed(3)})`;
    c.lineWidth = 0.7;
    c.stroke();
  }

  /** Advance by dt seconds and repaint. Call once per animation frame. */
  update(dt) {
    dt = Math.min(Math.max(dt, 0), 0.1);
    this._syncSize();
    const c = this.ctx;
    const dpr = this._dpr || 1;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, this._w, this._h);
    if (!this.rejects.length && !this.particles.length) return;

    // Rejects: one cool ring that expands and vanishes.
    for (const r of this.rejects) r.age += dt;
    this.rejects = this.rejects.filter((r) => r.age < REJECT_LIFE);
    for (const r of this.rejects) {
      const k = r.age / REJECT_LIFE;
      const saved = r.r;
      r.r = saved * (1 + 0.9 * k);
      this._ring(c, r, 0.55 * (1 - k), [150, 168, 196], 1.6);
      r.r = saved;
    }

    for (const q of this.particles) {
      q.age += dt;
      q.vel.y -= q.grav * dt;
      if (q.kind === "dust") q.vel.multiplyScalar(Math.max(0, 1 - 3.2 * dt));
      else if (q.kind === "chip") q.vel.multiplyScalar(Math.max(0, 1 - 0.2 * dt));
      q.prev = (q.prev || q.pos.clone()).copy(q.pos);
      q.pos.addScaledVector(q.vel, dt);
    }
    this.particles = this.particles.filter((q) => q.age < q.ttl);

    // Back to front: dust behind, then grit, chips on top.
    for (const q of this.particles) {
      if (q.kind !== "dust") continue;
      const s = this._project(q.pos);
      if (!s) continue;
      const u = q.age / q.ttl;
      const a = 0.34 * (1 - u) * (1 - u) * smooth(0.0, 0.06, q.age);
      const rad = Math.max(2, q.size * this._pxPerWorld(q.pos) * (0.35 + 0.65 * Math.sqrt(u)));
      const g = c.createRadialGradient(s.x, s.y, 0, s.x, s.y, rad);
      g.addColorStop(0, `rgba(208,198,184,${a.toFixed(3)})`);
      g.addColorStop(0.55, `rgba(188,178,164,${(a * 0.55).toFixed(3)})`);
      g.addColorStop(1, "rgba(176,166,152,0)");
      c.fillStyle = g;
      c.beginPath();
      c.arc(s.x, s.y, rad, 0, Math.PI * 2);
      c.fill();
    }

    for (const q of this.particles) {
      if (q.kind !== "grit") continue;
      const s = this._project(q.pos);
      if (!s) continue;
      const a = (1 - q.age / q.ttl) * 0.9;
      const r = Math.max(0.8, q.size * this._pxPerWorld(q.pos));
      c.fillStyle = `rgba(214,204,188,${a.toFixed(3)})`;
      c.fillRect(s.x - r * 0.5, s.y - r * 0.5, r, r);
    }

    for (const q of this.particles) {
      if (q.kind !== "chip") continue;
      const s = this._project(q.pos);
      if (!s) continue;
      const u = q.age / q.ttl;
      const alpha = smooth(1.0, 0.72, u) * smooth(0.0, 0.03, q.age); // opaque, then a quick fade
      if (alpha <= 0.01) continue;
      this._chip(c, q, s.x, s.y, Math.max(1.6, q.size * this._pxPerWorld(q.pos)), alpha);
    }

    c.globalCompositeOperation = "lighter";
    c.lineCap = "round";
    for (const q of this.particles) {
      if (q.kind !== "spark") continue;
      const a = this._project(q.pos);
      const b = this._project(q.pos.clone().addScaledVector(q.vel, -0.022));
      if (!a || !b) continue;
      const life = 1 - q.age / q.ttl;
      c.strokeStyle = `rgba(255,214,150,${(0.75 * life).toFixed(3)})`;
      c.lineWidth = 1.1;
      c.beginPath();
      c.moveTo(b.x, b.y);
      c.lineTo(a.x, a.y);
      c.stroke();
    }
    c.globalCompositeOperation = "source-over";
  }
}
