// Display-only strike feedback: a transparent 2D canvas laid over the WebGL viewer.
// Every effect is anchored to a WORLD-space hit point and re-projected each frame, so it
// follows the rock while you orbit. Nothing here touches physics, density or the staging API.
//
//   spark  - a few short warm streaks, ~150 ms (the "tick" of metal on stone)
//   dust   - fine grey particles that drift out of the hit and settle, ~1-1.6 s
//   mark   - a faint copper ring on the surface that fades over ~8 s (a trace of where it landed)
//   reject - a brief cool-grey ring when a strike was refused (split guard, no material)
//
// Restrained on purpose: the rock is quiet and geological, so the effects are small and fade fast.

const TOOL_SCALE = { 1: 1.0, 100: 1.6, 1000: 2.4 };
const DUST_COUNT = { 1: 6, 100: 11, 1000: 18 };
const SPARK_COUNT = { 1: 3, 100: 5, 1000: 7 };
const MARK_LIFE = 8.0;
const REJECT_LIFE = 1.4;
const MAX_MARKS = 28;
const GRAVITY = -0.38; // world units / s^2 (dust settles)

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
    this.marks = [];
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
    // Tangent basis on the surface for rings and the sideways spread of particles.
    const helper = Math.abs(n.y) < 0.9 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0);
    const t1 = new THREE.Vector3().crossVectors(n, helper).normalize();
    const t2 = new THREE.Vector3().crossVectors(n, t1).normalize();
    const s = scaleFor(TOOL_SCALE, k);

    if (kind === "reject") {
      this.rejects.push({ p, n, t1, t2, r: 0.045 * s, age: 0 });
      if (this.rejects.length > 6) this.rejects.shift();
      return;
    }

    this.marks.push({ p, n, t1, t2, r: 0.04 * s, age: 0 });
    if (this.marks.length > MAX_MARKS) this.marks.shift();

    const nSpark = scaleFor(SPARK_COUNT, k);
    for (let i = 0; i < nSpark; i++) {
      const sp = Math.sqrt(s); // sparks barely scale with the tool; only their number does
      const v = n
        .clone()
        .multiplyScalar(rand(0.25, 0.6) * sp)
        .addScaledVector(t1, rand(-0.5, 0.5) * sp)
        .addScaledVector(t2, rand(-0.5, 0.5) * sp);
      this.particles.push({ kind: "spark", pos: p.clone(), vel: v, age: 0, ttl: rand(0.07, 0.13), size: 1 });
    }
    const nDust = scaleFor(DUST_COUNT, k);
    for (let i = 0; i < nDust; i++) {
      const v = n
        .clone()
        .multiplyScalar(rand(0.04, 0.22) * s)
        .addScaledVector(t1, rand(-0.2, 0.2) * s)
        .addScaledVector(t2, rand(-0.2, 0.2) * s);
      this.particles.push({
        kind: "dust",
        pos: p.clone().addScaledVector(n, 0.004),
        vel: v,
        age: 0,
        ttl: rand(0.8, 1.6),
        size: rand(0.0025, 0.0065) * Math.sqrt(s),
      });
    }
  }

  /** True while anything is animating (the viewer renders at full rate only then). */
  get active() {
    return this.marks.length > 0 || this.rejects.length > 0 || this.particles.length > 0;
  }

  clear() {
    this.marks.length = 0;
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
    return this._h / (2 * Math.tan(fov / 2) * Math.max(dist, 0.05));
  }

  /** 0..1: how squarely the surface at p faces the camera (hide marks on the far side). */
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

  /** Advance by dt seconds and repaint. Call once per animation frame. */
  update(dt) {
    dt = Math.min(Math.max(dt, 0), 0.1);
    this._syncSize();
    const c = this.ctx;
    const dpr = this._dpr || 1;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, this._w, this._h);
    if (!this.marks.length && !this.rejects.length && !this.particles.length) return;

    // Marks: faint copper rings that settle and fade.
    for (const m of this.marks) m.age += dt;
    this.marks = this.marks.filter((m) => m.age < MARK_LIFE);
    for (const m of this.marks) {
      const k = m.age / MARK_LIFE;
      const grow = 1 + 0.25 * (1 - Math.exp(-m.age * 6)); // a quick settle outward, then still
      const saved = m.r;
      m.r = saved * grow;
      const fade = (1 - k) * (1 - k);
      this._ring(c, m, 0.38 * fade, [196, 128, 64], 1.2);
      this._ring(c, { ...m, r: m.r * 0.4 }, 0.2 * fade, [196, 128, 64], 0.9);
      m.r = saved;
    }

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

    // Particles.
    for (const q of this.particles) {
      q.age += dt;
      if (q.kind === "dust") {
        q.vel.y += GRAVITY * dt;
        q.vel.multiplyScalar(Math.max(0, 1 - 2.2 * dt)); // air drag: puffs, then hangs
      } else {
        q.vel.y += GRAVITY * 0.6 * dt;
      }
      q.prev = (q.prev || q.pos.clone()).copy(q.pos);
      q.pos.addScaledVector(q.vel, dt);
    }
    this.particles = this.particles.filter((q) => q.age < q.ttl);

    for (const q of this.particles) {
      if (q.kind !== "dust") continue;
      const s = this._project(q.pos);
      if (!s) continue;
      const life = 1 - q.age / q.ttl;
      const a = 0.17 * life * smooth(0.0, 0.12, q.age);
      const rad = Math.max(0.6, q.size * this._pxPerWorld(q.pos) * (1.0 + 0.5 * (1 - life)));
      c.fillStyle = `rgba(176,168,158,${a.toFixed(3)})`;
      c.beginPath();
      c.arc(s.x, s.y, rad, 0, Math.PI * 2);
      c.fill();
    }

    c.globalCompositeOperation = "lighter";
    c.lineCap = "round";
    for (const q of this.particles) {
      if (q.kind !== "spark") continue;
      const a = this._project(q.pos);
      const b = this._project(q.pos.clone().addScaledVector(q.vel, -0.022));
      if (!a || !b) continue;
      const life = 1 - q.age / q.ttl;
      c.strokeStyle = `rgba(255,214,150,${(0.7 * life).toFixed(3)})`;
      c.lineWidth = 1.0;
      c.beginPath();
      c.moveTo(b.x, b.y);
      c.lineTo(a.x, a.y);
      c.stroke();
    }
    c.globalCompositeOperation = "source-over";
  }
}
