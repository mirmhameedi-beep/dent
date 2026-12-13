// Display-only dents. The physics density is never changed: this module takes the exact density
// from the server plus the frozen genesis rock and works out what to DRAW.
//
// Why: a real strike removes a vanishingly small amount of material (a Chisel moves the surface by
// a few thousandths of a voxel), so the true dent is far below a pixel. Showing it as it is would
// mean nothing visible ever happens. Instead the viewer reads the real carved region, scores how
// strong it is locally, and draws a soft bowl at a readable size, plus a "fresh stone" tint.
//
//   carve   c(v)  = max(0, genesis(v) - current(v))        exact, zero where nothing was touched
//   local   M(v)  = strongest carve within `rm` voxels      so every strike gets a visible core
//   a cell is a "source" if c >= floor and c >= relative * M
//   strength t    = clamp(log10(M / t0) / span, 0, 1)        Chisel ~0.2, Hammer ~0.4, Drill ~0.9
//   each source stamps a bowl of radius r(t) and depth p(t); stamps merge with max()
//   shown density = current - 240 * bowl                     (display only)
//   dent texture  = how "freshly cut" a spot is (drives a lighter stone tint in the shader)
//
// Damage is bounded on purpose. A bowl below 0.5 only strips the thin surface shell (a scuff);
// only a strong, Drill-sized core digs deeper, and merging stamps can never remove more than the
// bowls themselves, so thousands of strikes scar the rock but do not dissolve it. The numbers
// below were tuned against the real Chisel / Hammer / Drill carves of the frozen rock; if the rock
// asset or the physics units ever change they need re-tuning (see tests/web/dents.test.mjs).

export const DENT_PARAMS = Object.freeze({
  floor: 2e-5, // below this a change is float noise
  relative: 0.35, // a source must carry this fraction of the strongest nearby carve
  rm: 5, // radius (voxels) of the "strongest nearby" window
  t0: 5e-4, // carve strength that maps to t = 0
  span: 2.0, // decades above t0 that map to t = 1
  r0: 1.1, // stamp radius (voxels) at t = 0 ...
  r1: 3.2, // ... and at t = 1
  p0: 0.5, // stamp depth (fraction of full density removed) at t = 0 ...
  p1: 0.85, // ... and at t = 1
  solid: 240, // density of solid stone
  freshLo: 0.02, // bowl value where the fresh tint starts
  freshHi: 0.3, // ... and where it is full
});

function clamp01(x) {
  return x < 0 ? 0 : x > 1 ? 1 : x;
}

export class DentField {
  /**
   * @param {Float32Array} genesis frozen genesis density, texture order (x fastest)
   * @param {number} L grid size (72)
   * @param {Partial<typeof DENT_PARAMS>} [params]
   */
  constructor(genesis, L, params = {}) {
    this.g = genesis;
    this.L = L;
    this.p = { ...DENT_PARAMS, ...params };
    this.R1 = Math.ceil(this.p.r1);
    this.display = new Float32Array(L * L * L);
    this.dent = new Uint8Array(L * L * L);
  }

  /** Recompute everything from the exact current density. */
  rebuildAll(current) {
    const L = this.L;
    this._region(current, 0, L, 0, L, 0, L);
  }

  /** Recompute only what a set of changed cells can influence. `indices` are texture indices. */
  updateCells(current, indices) {
    const L = this.L;
    if (!indices.length) return;
    if (indices.length > (L * L * L) / 6) {
      this.rebuildAll(current);
      return;
    }
    let x0 = L, x1 = -1, y0 = L, y1 = -1, z0 = L, z1 = -1;
    for (let n = 0; n < indices.length; n += 1) {
      const idx = indices[n];
      const x = idx % L;
      const y = ((idx - x) / L) % L;
      const z = (idx - x - y * L) / (L * L);
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
      if (z < z0) z0 = z;
      if (z > z1) z1 = z;
    }
    const m = this.p.rm + this.R1; // a change moves M within rm, whose stamps then reach r1 further
    this._region(
      current,
      Math.max(0, x0 - m), Math.min(L, x1 + 1 + m),
      Math.max(0, y0 - m), Math.min(L, y1 + 1 + m),
      Math.max(0, z0 - m), Math.min(L, z1 + 1 + m),
    );
  }

  _region(cur, rx0, rx1, ry0, ry1, rz0, rz1) {
    const { L, g, p } = this;
    const m = p.rm + this.R1;
    // E: where carve values are needed (R grown by stamp reach + window); A: where sources live.
    const ex0 = Math.max(0, rx0 - m), ex1 = Math.min(L, rx1 + m);
    const ey0 = Math.max(0, ry0 - m), ey1 = Math.min(L, ry1 + m);
    const ez0 = Math.max(0, rz0 - m), ez1 = Math.min(L, rz1 + m);
    const nx = ex1 - ex0, ny = ey1 - ey0, nz = ez1 - ez0;
    const cc = new Float32Array(nx * ny * nz);
    const at = (x, y, z) => (x - ex0) + (y - ey0) * nx + (z - ez0) * nx * ny;
    let any = false;
    for (let z = ez0; z < ez1; z += 1) {
      for (let y = ey0; y < ey1; y += 1) {
        let o = at(ex0, y, z);
        let gi = ex0 + y * L + z * L * L;
        for (let x = ex0; x < ex1; x += 1, o += 1, gi += 1) {
          const d = g[gi] - cur[gi];
          if (d >= p.floor) {
            cc[o] = d;
            any = true;
          }
        }
      }
    }

    const sx = rx1 - rx0, sy = ry1 - ry0, sz = rz1 - rz0;
    const S = new Float32Array(sx * sy * sz);
    const sAt = (x, y, z) => (x - rx0) + (y - ry0) * sx + (z - rz0) * sx * sy;

    if (any) {
      // M = strongest carve within rm voxels (separable box max).
      const M = this._boxMax(cc, nx, ny, nz, p.rm);
      const ax0 = Math.max(0, rx0 - this.R1), ax1 = Math.min(L, rx1 + this.R1);
      const ay0 = Math.max(0, ry0 - this.R1), ay1 = Math.min(L, ry1 + this.R1);
      const az0 = Math.max(0, rz0 - this.R1), az1 = Math.min(L, rz1 + this.R1);
      for (let z = az0; z < az1; z += 1) {
        for (let y = ay0; y < ay1; y += 1) {
          for (let x = ax0; x < ax1; x += 1) {
            const o = at(x, y, z);
            const c = cc[o];
            if (c < p.floor) continue;
            const mx = M[o];
            if (c < p.relative * mx) continue;
            const t = clamp01(Math.log10(mx / p.t0) / p.span);
            const r = p.r0 + (p.r1 - p.r0) * t;
            const depth = p.p0 + (p.p1 - p.p0) * t;
            const ri = Math.ceil(r);
            const r2 = r * r;
            const bx0 = Math.max(rx0, x - ri), bx1 = Math.min(rx1 - 1, x + ri);
            const by0 = Math.max(ry0, y - ri), by1 = Math.min(ry1 - 1, y + ri);
            const bz0 = Math.max(rz0, z - ri), bz1 = Math.min(rz1 - 1, z + ri);
            for (let zz = bz0; zz <= bz1; zz += 1) {
              const dz = zz - z;
              for (let yy = by0; yy <= by1; yy += 1) {
                const dy = yy - y;
                for (let xx = bx0; xx <= bx1; xx += 1) {
                  const dx = xx - x;
                  const d2 = dx * dx + dy * dy + dz * dz;
                  if (d2 >= r2) continue;
                  const v = depth * (1 - d2 / r2); // a bowl, smooth at the centre
                  const si = sAt(xx, yy, zz);
                  if (v > S[si]) S[si] = v;
                }
              }
            }
          }
        }
      }
    }

    const solid = p.solid;
    const span = p.freshHi - p.freshLo;
    for (let z = rz0; z < rz1; z += 1) {
      for (let y = ry0; y < ry1; y += 1) {
        let si = sAt(rx0, y, z);
        let gi = rx0 + y * L + z * L * L;
        for (let x = rx0; x < rx1; x += 1, si += 1, gi += 1) {
          const s = S[si];
          if (s <= 0) {
            this.display[gi] = cur[gi];
            this.dent[gi] = 0;
          } else {
            const v = cur[gi] - solid * s;
            this.display[gi] = v > 0 ? v : 0;
            const f = clamp01((s - p.freshLo) / span);
            this.dent[gi] = Math.round(255 * f * f * (3 - 2 * f));
          }
        }
      }
    }
  }

  /** Separable box maximum with half-width r over a (nx, ny, nz) array. */
  _boxMax(a, nx, ny, nz, r) {
    const tmp = new Float32Array(a.length);
    const out = new Float32Array(a.length);
    for (let z = 0; z < nz; z += 1) {
      for (let y = 0; y < ny; y += 1) {
        const row = (z * ny + y) * nx;
        for (let x = 0; x < nx; x += 1) {
          let m = 0;
          const lo = Math.max(0, x - r), hi = Math.min(nx - 1, x + r);
          for (let k = lo; k <= hi; k += 1) if (a[row + k] > m) m = a[row + k];
          tmp[row + x] = m;
        }
      }
    }
    for (let z = 0; z < nz; z += 1) {
      for (let y = 0; y < ny; y += 1) {
        const lo = Math.max(0, y - r), hi = Math.min(ny - 1, y + r);
        for (let x = 0; x < nx; x += 1) {
          let m = 0;
          for (let k = lo; k <= hi; k += 1) {
            const v = tmp[(z * ny + k) * nx + x];
            if (v > m) m = v;
          }
          out[(z * ny + y) * nx + x] = m;
        }
      }
    }
    for (let z = 0; z < nz; z += 1) {
      const lo = Math.max(0, z - r), hi = Math.min(nz - 1, z + r);
      for (let y = 0; y < ny; y += 1) {
        for (let x = 0; x < nx; x += 1) {
          let m = 0;
          for (let k = lo; k <= hi; k += 1) {
            const v = out[(k * ny + y) * nx + x];
            if (v > m) m = v;
          }
          tmp[(z * ny + y) * nx + x] = m;
        }
      }
    }
    return tmp;
  }
}
