// Display-only dents. The physics density is never changed: this module takes the exact density
// from the server plus the frozen genesis rock and works out what to DRAW.
//
// Why: a real strike removes a vanishingly small amount of material (a Chisel moves the surface by
// a few thousandths of a voxel), so the true dent is far below a pixel. Showing it as it is would
// mean nothing visible ever happens. Instead the viewer finds where the real carve peaks (that is
// the strike point), scores how strong it is, and draws ONE small crater there, plus a faint halo
// of "fresh stone". Craters stay small: a Chisel makes a pin-sized hole, a Hammer a small pit, a
// Drill a larger but still modest crater.
//
//   carve   c(v)  = max(0, genesis(v) - current(v))        exact, zero where nothing was touched
//   local   M(v)  = strongest carve within `rm` voxels
//   a cell is a "source" only if it IS that local maximum (c == M, c >= floor): the strike point.
//           (The real footprint of Hammer/Drill is wide and similar; drawing all of it made
//           huge dents, so only the peak is used.)
//   strength t    = clamp(log10(M / t0) / span, 0, 1)        Chisel ~0.05, Hammer ~0.3, Drill ~0.9
//   each source stamps a crater of radius r(t) and depth p(t); stamps merge with max()
//   shown density = current - 240 * crater                   (display only)
//   dent texture  = how "freshly cut" a spot is (drives a lighter stone tint in the shader),
//                   including a halo a little wider than the hole itself
//
// Damage is bounded on purpose: radius and depth are capped by r1 / p1 however many strikes pile
// up on one spot, and merging stamps can never remove more than the craters themselves, so even
// thousands of strikes scar the rock but do not dissolve it. The numbers below were tuned against
// the real Chisel / Hammer / Drill carves of the frozen rock; if the rock asset or the physics
// units ever change they need re-tuning (see tests/web/dents.test.mjs).

export const DENT_PARAMS = Object.freeze({
  floor: 2e-5, // below this a change is float noise
  curve: 0.6, // size grows as t^curve (<1: the middle of the range is bigger than linear)
  rm: 3, // a source must be the strongest carve within this many voxels: one crater per sharp peak
  rb: 3, // radius (voxels) of the background window the peak must stand out from
  prom: 1.3, // ... by this factor over the mean carve there (a wide neighbour's tail is not a peak)
  t0: 1e-3, // carve strength that maps to t = 0
  span: 1.6, // decades above t0 that map to t = 1
  r0: 1.0, // crater radius (voxels) at t = 0 (a pin-sized hole) ...
  r1: 2.9, // ... and at t = 1 (the cap, however hard or often it is struck)
  p0: 1.0, // crater depth (fraction of full density removed) at t = 0 ...
  p1: 1.0, // ... and at t = 1
  solid: 240, // density of solid stone
  snapIso: 120, // a crater centre outside the stone (genesis density below this) is moved up the ...
  snapSteps: 4, // ... density gradient, one voxel per step, at most this many, onto the surface
  freshLo: 0.02, // crater value where the fresh tint starts
  freshHi: 0.12, // ... and where it is full (low: even a shallow pit gets a full dark core)
  haloScale: 1.6, // tint-only halo radius = r * haloScale + haloAdd (voxels) ...
  haloAdd: 0.5,
  haloTint: 0.55, // ... at most this fresh-tint strength (0..1)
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
    // furthest reach of any stamp from its source cell (stamp radius plus the snap onto the surface)
    this.R1 = Math.ceil(this.p.r1 * this.p.haloScale + this.p.haloAdd) + this.p.snapSteps;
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
    const m = Math.max(this.p.rm, this.p.rb) + this.R1; // a change moves M / the background, whose stamps then reach R1 further
    this._region(
      current,
      Math.max(0, x0 - m), Math.min(L, x1 + 1 + m),
      Math.max(0, y0 - m), Math.min(L, y1 + 1 + m),
      Math.max(0, z0 - m), Math.min(L, z1 + 1 + m),
    );
  }

  _region(cur, rx0, rx1, ry0, ry1, rz0, rz1) {
    const { L, g, p } = this;
    const m = Math.max(p.rm, p.rb) + this.R1;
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
    const S = new Float32Array(sx * sy * sz); // crater value (carves the density)
    const H = new Float32Array(sx * sy * sz); // halo value (tint only)
    const sAt = (x, y, z) => (x - rx0) + (y - ry0) * sx + (z - rz0) * sx * sy;

    if (any) {
      // M = strongest carve within rm voxels (separable box max).
      const M = this._boxMax(cc, nx, ny, nz, p.rm);
      const B = this._boxSum(cc, nx, ny, nz, p.rb); // background: sum over (2rb+1)^3, zero outside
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
            if (c < mx) continue; // only a sharp local carve peak digs
            const bg = B[o] / bgCells; // mean carve around it
            if (c < p.prom * bg) continue; // ... and it must stand clear of a broad neighbour's tail
            const t = clamp01(Math.log10((c - bg) / p.t0) / p.span);
            const tc = Math.pow(t, p.curve); // concave: a mid-strength Hammer is clearly bigger than a Chisel
            const r = p.r0 + (p.r1 - p.r0) * tc;
            const depth = p.p0 + (p.p1 - p.p0) * tc;
            const rh = r * p.haloScale + p.haloAdd;
            const ri = Math.ceil(rh);
            const r2 = r * r;
            const rh2 = rh * rh;
            // The carve peak can sit a little outside the stone (density below the surface level):
            // move the crater centre onto the surface so the hole always opens there.
            let cx = x, cy = y, cz = z;
            for (let k = 0; k < p.snapSteps; k += 1) {
              const ix = Math.round(cx), iy = Math.round(cy), iz = Math.round(cz);
              const gi0 = ix + iy * L + iz * L * L;
              if (g[gi0] >= p.snapIso) break;
              const gx = g[Math.min(L - 1, ix + 1) + iy * L + iz * L * L] - g[Math.max(0, ix - 1) + iy * L + iz * L * L];
              const gy = g[ix + Math.min(L - 1, iy + 1) * L + iz * L * L] - g[ix + Math.max(0, iy - 1) * L + iz * L * L];
              const gz = g[ix + iy * L + Math.min(L - 1, iz + 1) * L * L] - g[ix + iy * L + Math.max(0, iz - 1) * L * L];
              const gn = Math.sqrt(gx * gx + gy * gy + gz * gz);
              if (gn < 1e-3) break;
              cx += gx / gn;
              cy += gy / gn;
              cz += gz / gn;
            }
            const bx0 = Math.max(rx0, Math.floor(cx - ri)), bx1 = Math.min(rx1 - 1, Math.ceil(cx + ri));
            const by0 = Math.max(ry0, Math.floor(cy - ri)), by1 = Math.min(ry1 - 1, Math.ceil(cy + ri));
            const bz0 = Math.max(rz0, Math.floor(cz - ri)), bz1 = Math.min(rz1 - 1, Math.ceil(cz + ri));
            for (let zz = bz0; zz <= bz1; zz += 1) {
              const dz = zz - cz;
              for (let yy = by0; yy <= by1; yy += 1) {
                const dy = yy - cy;
                for (let xx = bx0; xx <= bx1; xx += 1) {
                  const dx = xx - cx;
                  const d2 = dx * dx + dy * dy + dz * dz;
                  if (d2 >= rh2) continue;
                  const si = sAt(xx, yy, zz);
                  const hv = p.haloTint * (1 - d2 / rh2);
                  if (hv > H[si]) H[si] = hv;
                  if (d2 >= r2) continue;
                  const v = depth * (1 - d2 / r2); // a bowl, smooth at the centre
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
          const h = H[si];
          if (s <= 0) {
            this.display[gi] = cur[gi];
          } else {
            const v = cur[gi] - solid * s;
            this.display[gi] = v > 0 ? v : 0;
          }
          // One byte, read by the shader: 0 = untouched, up to haloTint = pale chipped rim,
          // above 0.6 = the hole itself (drawn dark, like a cavity).
          let f = h;
          if (s > 0) {
            const c = clamp01((s - p.freshLo) / span);
            const core = c * c * (3 - 2 * c);
            f = Math.max(f, 0.6 + 0.4 * core);
          }
          this.dent[gi] = Math.round(255 * f);
        }
      }
    }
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
