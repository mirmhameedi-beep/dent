// Display-only dents. The physics density is never changed: this module takes the exact density
// from the server plus the frozen genesis rock and works out what to DRAW.
//
// Why: a real strike removes a vanishingly small amount of material (a Chisel moves the surface by
// a few thousandths of a voxel), so the true dent is far below a pixel. Showing it as it is would
// mean nothing visible ever happens. Instead the viewer finds where the real carve peaks (that is
// the strike point), scores how strong it is, and marks that spot on the stone: a tiny dark hole
// (a needle-tip for a Chisel or Hammer, a pin for a Drill) with a hair of pale chipped stone round it.
//
//   carve   c(v)  = max(0, genesis(v) - current(v))        exact, zero where nothing was touched
//   local   M(v)  = strongest carve within `rm` voxels
//   a cell is a "source" only if it IS that local maximum (c == M, c >= floor) and it stands out
//           from the mean carve around it by `prom` (a wide neighbour's tail is not a strike point).
//   strength t    = clamp(log10((c - bg) / t0) / span, 0, 1)   Chisel ~0.05, Hammer ~0.3, Drill ~0.9
//   mark          = a point ON the stone surface (the source moved onto the genesis iso surface) and a
//                   radius rd(t) in voxels: a fraction of a voxel, smaller than the grid can show by
//                   itself. So the grid stores, per cell, the exact offset of the mark inside it and
//                   the shader draws the dot analytically (see shaders.js): sharp at any size.
//   The shown density is the exact density: nothing is carved away, the hole is only drawn.
//
// Damage is bounded on purpose: the radius is capped by rd1 however many strikes
// pile up on one spot, so thousands of strikes scar the rock but do not dissolve it. The numbers below
// were tuned against the real Chisel / Hammer / Drill carves of the frozen rock; if the rock asset or
// the physics units ever change they need re-tuning (see tests/web/dents.test.mjs).

export const DENT_PARAMS = Object.freeze({
  floor: 2e-5, // below this a change is float noise
  curve: 0.6, // size grows as t^curve (<1: the middle of the range is bigger than linear)
  rm: 2, // a candidate must be the strongest high-passed carve within this many voxels ...
  rs: 2, // ... and the strongest candidate within this many (small: nearby strikes each keep a hole)
  rb: 3, // radius (voxels) of the background window the peak must stand out from
  prom: 1.3, // ... by this factor over the mean carve there (a wide neighbour's tail is not a peak)
  t0: 1e-3, // carve strength that maps to t = 0
  span: 1.6, // decades above t0 that map to t = 1
  rd0: 0.14, // dark hole radius (voxels) at t = 0 (a Chisel: a dot)
  rd1: 0.65, // ... and at t = 1 (the cap, however hard or often it is struck)
  rdMax: 0.7, // radius that the stored size byte 255 stands for (must be >= rd1)
  isoLevel: 120, // iso level of the stone surface (marks are moved onto it)
  snapIters: 6, // marks move up to this many voxels (one per step) onto the surface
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
    // furthest a mark can sit from the source cell that makes it (the snap onto the surface)
    this.R1 = this.p.snapIters + 1;
    this.display = new Float32Array(L * L * L);
    // RGBA8 per cell, read by the shader with exact fetches (no filtering). A = size code (0 = no mark,
    // else 1..255 -> radius rd), RGB = where in the cell the mark sits (0.5 = the cell centre).
    this.dent = new Uint8Array(L * L * L * 4);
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
    const m = this.p.rb + this.p.rm + this.p.rs + this.R1; // a change moves the background, then E, then which cell is a peak
    this._region(
      current,
      Math.max(0, x0 - m), Math.min(L, x1 + 1 + m),
      Math.max(0, y0 - m), Math.min(L, y1 + 1 + m),
      Math.max(0, z0 - m), Math.min(L, z1 + 1 + m),
    );
  }

  _region(cur, rx0, rx1, ry0, ry1, rz0, rz1) {
    const { L, g, p } = this;
    const m = p.rb + p.rm + p.rs + this.R1;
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

    const bgCells = (2 * p.rb + 1) ** 3;
    const sx = rx1 - rx0, sy = ry1 - ry0, sz = rz1 - rz0;
    const dent = this.dent;
    // No marks from this region survive: they are all re-derived below.
    for (let z = rz0; z < rz1; z += 1) {
      for (let y = ry0; y < ry1; y += 1) {
        const a = (rx0 + y * L + z * L * L) * 4;
        dent.fill(0, a, a + sx * 4);
      }
    }

    if (any) {
      // E = how far a cell's carve stands above the mean carve around it (window rb): a high-pass, so a
      // small strike sitting on the flank of a much stronger one still shows as its own peak.
      const B = this._boxSum(cc, nx, ny, nz, p.rb); // sum over (2rb+1)^3, zero outside
      const E = new Float32Array(cc.length);
      for (let i = 0; i < cc.length; i += 1) {
        const c = cc[i];
        if (c < p.floor) continue;
        const bg = B[i] / bgCells;
        if (c >= p.prom * bg) E[i] = c - bg; // ... and it must clearly stand out of that mean
      }
      // Candidates: the local peaks of E (strongest within rm voxels) ...
      const M1 = this._boxMax(E, nx, ny, nz, p.rm);
      const Ec = new Float32Array(cc.length);
      for (let i = 0; i < cc.length; i += 1) if (E[i] > 0 && E[i] === M1[i]) Ec[i] = E[i];
      // ... and of those, the strongest within rs voxels is THE strike point (one mark per strike).
      const M = this._boxMax(Ec, nx, ny, nz, p.rs);
      const ax0 = Math.max(0, rx0 - this.R1), ax1 = Math.min(L, rx1 + this.R1);
      const ay0 = Math.max(0, ry0 - this.R1), ay1 = Math.min(L, ry1 + this.R1);
      const az0 = Math.max(0, rz0 - this.R1), az1 = Math.min(L, rz1 + this.R1);
      const pt = [0, 0, 0];
      for (let z = az0; z < az1; z += 1) {
        for (let y = ay0; y < ay1; y += 1) {
          for (let x = ax0; x < ax1; x += 1) {
            const o = at(x, y, z);
            const c = Ec[o];
            if (c <= 0) continue;
            const mx = M[o];
            if (c < mx) continue; // only a sharp local carve peak marks the stone
            // Exactly equal neighbours (a plateau) are one peak: only the first in scan order marks.
            let tie = false;
            for (let zz = Math.max(ez0, z - p.rs); zz <= z && !tie; zz += 1) {
              for (let yy = Math.max(ey0, y - p.rs); yy <= Math.min(ey1 - 1, y + p.rs) && !tie; yy += 1) {
                for (let xx = Math.max(ex0, x - p.rs); xx <= Math.min(ex1 - 1, x + p.rs); xx += 1) {
                  if (zz === z && (yy > y || (yy === y && xx >= x))) break;
                  if (Ec[at(xx, yy, zz)] === c) { tie = true; break; }
                }
              }
            }
            if (tie) continue;
            const t = clamp01(Math.log10(c / p.t0) / p.span);
            const tc = Math.pow(t, p.curve); // concave: a mid-strength Hammer is clearly bigger than a Chisel
            const rd = p.rd0 + (p.rd1 - p.rd0) * tc; // dark hole radius, voxels
            // The carve peak can sit a little outside (or inside) the stone: put the mark ON the surface.
            this._surfacePoint(x, y, z, pt);
            const cx = pt[0], cy = pt[1], cz = pt[2];

            // 1) the mark: stored in the cell that contains it, with the exact offset inside that cell
            const ix = Math.round(cx), iy = Math.round(cy), iz = Math.round(cz);
            if (ix >= rx0 && ix < rx1 && iy >= ry0 && iy < ry1 && iz >= rz0 && iz < rz1
              && ix >= 0 && ix < L && iy >= 0 && iy < L && iz >= 0 && iz < L) {
              const code = Math.max(1, Math.min(255, Math.round((255 * rd) / p.rdMax)));
              const di = (ix + iy * L + iz * L * L) * 4;
              if (code >= dent[di + 3]) {
                dent[di] = Math.round((cx - ix + 0.5) * 255);
                dent[di + 1] = Math.round((cy - iy + 0.5) * 255);
                dent[di + 2] = Math.round((cz - iz + 0.5) * 255);
                dent[di + 3] = code;
              }
            }

          }
        }
      }
    }

    // The shown density is the exact density: the dots are drawn by the shader, the geometry is untouched.
    for (let z = rz0; z < rz1; z += 1) {
      for (let y = ry0; y < ry1; y += 1) {
        const gi = rx0 + y * L + z * L * L;
        this.display.set(cur.subarray(gi, gi + sx), gi);
      }
    }
  }
  /** Trilinear genesis density at a continuous voxel position (cells outside the grid read as empty). */
  _gAt(x, y, z) {
    const { L, g } = this;
    const x0 = Math.floor(x), y0 = Math.floor(y), z0 = Math.floor(z);
    const fx = x - x0, fy = y - y0, fz = z - z0;
    let s = 0;
    for (let k = 0; k < 2; k += 1) {
      const zz = z0 + k;
      if (zz < 0 || zz >= L) continue;
      const wz = k ? fz : 1 - fz;
      for (let j = 0; j < 2; j += 1) {
        const yy = y0 + j;
        if (yy < 0 || yy >= L) continue;
        const wy = j ? fy : 1 - fy;
        for (let i = 0; i < 2; i += 1) {
          const xx = x0 + i;
          if (xx < 0 || xx >= L) continue;
          s += (i ? fx : 1 - fx) * wy * wz * g[xx + yy * L + zz * L * L];
        }
      }
    }
    return s;
  }

  /**
   * Move a point onto the genesis iso surface (Newton steps along the density gradient, at most one
   * voxel each). Deterministic: depends on the frozen genesis only.
   */
  _surfacePoint(x, y, z, out) {
    const { p } = this;
    let cx = x, cy = y, cz = z;
    for (let k = 0; k < p.snapIters; k += 1) {
      const v = this._gAt(cx, cy, cz) - p.isoLevel;
      if (Math.abs(v) < 0.5) break;
      const h = 0.5;
      const gx = this._gAt(cx + h, cy, cz) - this._gAt(cx - h, cy, cz);
      const gy = this._gAt(cx, cy + h, cz) - this._gAt(cx, cy - h, cz);
      const gz = this._gAt(cx, cy, cz + h) - this._gAt(cx, cy, cz - h);
      const n2 = (gx * gx + gy * gy + gz * gz) / (2 * h * 2 * h); // |grad|^2 per voxel
      if (n2 < 1e-6) break;
      let sx = (-v * gx) / (2 * h) / n2;
      let sy = (-v * gy) / (2 * h) / n2;
      let sz = (-v * gz) / (2 * h) / n2;
      const sl = Math.sqrt(sx * sx + sy * sy + sz * sz);
      if (sl > 1) {
        sx /= sl;
        sy /= sl;
        sz /= sl;
      }
      cx += sx;
      cy += sy;
      cz += sz;
    }
    out[0] = cx;
    out[1] = cy;
    out[2] = cz;
  }

  /** Separable box SUM with half-width r (cells outside the array count as zero). */
  _boxSum(a, nx, ny, nz, r) {
    const t1 = new Float32Array(a.length);
    const t2 = new Float32Array(a.length);
    for (let z = 0; z < nz; z += 1) {
      for (let y = 0; y < ny; y += 1) {
        const row = (z * ny + y) * nx;
        for (let x = 0; x < nx; x += 1) {
          let s = 0;
          const lo = Math.max(0, x - r), hi = Math.min(nx - 1, x + r);
          for (let k = lo; k <= hi; k += 1) s += a[row + k];
          t1[row + x] = s;
        }
      }
    }
    for (let z = 0; z < nz; z += 1) {
      for (let y = 0; y < ny; y += 1) {
        const lo = Math.max(0, y - r), hi = Math.min(ny - 1, y + r);
        for (let x = 0; x < nx; x += 1) {
          let s = 0;
          for (let k = lo; k <= hi; k += 1) s += t1[(z * ny + k) * nx + x];
          t2[(z * ny + y) * nx + x] = s;
        }
      }
    }
    for (let z = 0; z < nz; z += 1) {
      const lo = Math.max(0, z - r), hi = Math.min(nz - 1, z + r);
      for (let y = 0; y < ny; y += 1) {
        for (let x = 0; x < nx; x += 1) {
          let s = 0;
          for (let k = lo; k <= hi; k += 1) s += t2[(k * ny + y) * nx + x];
          t1[(z * ny + y) * nx + x] = s;
        }
      }
    }
    return t1;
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
