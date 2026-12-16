// Display-only dents. The physics density is never changed: this module takes the exact density
// from the server plus the frozen genesis rock and works out what to DRAW.
//
// Why: a real strike removes a vanishingly small amount of material (a Chisel moves the surface by
// a few thousandths of a voxel), so the true dent is far below a pixel. Showing it as it is would
// mean nothing visible ever happens. Instead each landed strike leaves a tiny dark hole at the
// cursor hit (a needle-tip for a Chisel or Hammer, a pin for a Drill) with a hair of pale chipped
// stone round it.
//
// Rules (these are the product contract; tests pin them):
//   1. A hole is stamped at the hit point and NEVER moves.
//   2. A later strike NEVER deletes an earlier hole (only Restore genesis clears them).
//   3. Nearby hits each get their own hole; only a re-hit within `sameSpot` voxels upgrades size
//      in place (position stays where the first hit landed).
//   4. Marks live in a list the shader reads directly (not one-per-grid-cell), so two holes that
//      fall in the same voxel still both draw.
//
// On a cold load / restore, marks are re-detected from carve peaks of current−genesis so a reload
// still shows scars. Live play does not re-derive from density (that was what made holes "move").

export const DENT_PARAMS = Object.freeze({
  floor: 2e-5, // below this a change is float noise
  curve: 0.6, // size grows as t^curve (<1: the middle of the range is bigger than linear)
  rm: 2, // a candidate must be the strongest high-passed carve within this many voxels ...
  rs: 2, // ... and the strongest candidate within this many
  sameSpot: 0.55, // only hits this close (voxels) count as the same hole; nearby always adds
  rb: 3, // radius (voxels) of the background window the peak must stand out from
  prom: 1.3, // ... by this factor over the mean carve there (a wide neighbour's tail is not a peak)
  t0: 1e-3, // carve strength that maps to t = 0
  span: 1.6, // decades above t0 that map to t = 1
  rd0: 0.14, // dark hole radius (voxels) at t = 0 (a Chisel: a dot)
  rd1: 0.65, // ... and at t = 1 (the cap, however hard or often it is struck)
  rdMax: 0.7, // must be >= rd1 (kept for callers / tests)
  isoLevel: 120, // iso level of the stone surface (cold-load peaks are moved onto it)
  snapIters: 6, // cold-load peaks move up to this many voxels onto the surface
  maxMarks: 256, // hard cap the shader loops over
});

export const DENT_MAX_MARKS = DENT_PARAMS.maxMarks;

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
    this.R1 = this.p.snapIters + 1;
    this.display = new Float32Array(L * L * L);
    // Legacy packed grid (tests / debug). The shader uses markList, not this.
    this.dent = new Uint8Array(L * L * L * 4);
    /** @type {{ x: number, y: number, z: number, rd: number, str: number }[]} */
    this.marks = [];
    // RGBA32F rows for the shader: (x, y, z, rd) in voxel coordinates. Always maxMarks long.
    this.markList = new Float32Array(this.p.maxMarks * 4);
  }

  /** Cold load / Restore genesis: drop every mark and re-detect from density. */
  rebuildAll(current) {
    this.marks = [];
    this._detectIntoMarks(current, 0, this.L, 0, this.L, 0, this.L);
    this._rasterize(current);
  }

  /** Live density sync: refresh the shown density only. Marks are never touched here. */
  updateCells(current, _indices) {
    this.display.set(current);
  }

  /** Shown density equals physics (no geometry carve). */
  setDensity(current) {
    this.display.set(current);
  }

  /**
   * Stamp a mark at a world-space surface hit (the cursor point). Position is locked forever.
   * @param {number[]} point world [x,y,z]
   * @param {number[]} origin volume origin
   * @param {number[]} span volume span
   * @param {number} toolK 1 | 100 | 1000
   * @returns {boolean} true if a new mark was added (false if same-spot upgrade only)
   */
  addMarkAtWorld(point, origin, span, toolK) {
    const L = this.L;
    const x = ((point[0] - origin[0]) / span[0]) * L - 0.5;
    const y = ((point[1] - origin[1]) / span[1]) * L - 0.5;
    const z = ((point[2] - origin[2]) / span[2]) * L - 0.5;
    // Clear ladder at a glance: Chisel speck, Hammer tip, Drill pin.
    const t = toolK >= 1000 ? 0.95 : toolK >= 100 ? 0.42 : 0.08;
    const tc = Math.pow(t, this.p.curve);
    const rd = this.p.rd0 + (this.p.rd1 - this.p.rd0) * tc;
    const str = toolK >= 1000 ? 1e-1 : toolK >= 100 ? 1e-2 : 1e-3;
    const added = this._addMark({ x, y, z, rd, str });
    this._packMarkList();
    this._rasterizeMarksOnly();
    return added;
  }

  /**
   * Replace the live mark list with the server's shared scars (every viewer paints this tip).
   * @param {Array<{x:number,y:number,z:number,rd:number,str?:number}>} marks
   */
  setAuthoritativeMarks(marks) {
    const list = Array.isArray(marks) ? marks : [];
    this.marks = [];
    const n = Math.min(list.length, this.p.maxMarks);
    for (let i = 0; i < n; i += 1) {
      const m = list[i];
      if (!m || !Number.isFinite(m.x) || !Number.isFinite(m.y) || !Number.isFinite(m.z) || !Number.isFinite(m.rd)) {
        continue;
      }
      this.marks.push({
        x: m.x,
        y: m.y,
        z: m.z,
        rd: Math.min(this.p.rd1, Math.max(0, m.rd)),
        str: Number.isFinite(m.str) ? m.str : 0,
      });
    }
    this._packMarkList();
    this._rasterizeMarksOnly();
  }

  /** Find carve peaks in a region and add them (cold load only). Never moves existing marks. */
  _detectIntoMarks(cur, rx0, rx1, ry0, ry1, rz0, rz1) {
    const { L, g, p } = this;
    const m = p.rb + p.rm + p.rs + this.R1;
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
    if (!any) return;

    const bgCells = (2 * p.rb + 1) ** 3;
    const B = this._boxSum(cc, nx, ny, nz, p.rb);
    const E = new Float32Array(cc.length);
    for (let i = 0; i < cc.length; i += 1) {
      const c = cc[i];
      if (c < p.floor) continue;
      const bg = B[i] / bgCells;
      if (c >= p.prom * bg) E[i] = c - bg;
    }
    const M1 = this._boxMax(E, nx, ny, nz, p.rm);
    const Ec = new Float32Array(cc.length);
    for (let i = 0; i < cc.length; i += 1) if (E[i] > 0 && E[i] === M1[i]) Ec[i] = E[i];
    const M = this._boxMax(Ec, nx, ny, nz, p.rs);
    const pt = [0, 0, 0];
    const ax0 = Math.max(ex0, rx0 - this.R1), ax1 = Math.min(ex1, rx1 + this.R1);
    const ay0 = Math.max(ey0, ry0 - this.R1), ay1 = Math.min(ey1, ry1 + this.R1);
    const az0 = Math.max(ez0, rz0 - this.R1), az1 = Math.min(ez1, rz1 + this.R1);
    for (let z = az0; z < az1; z += 1) {
      for (let y = ay0; y < ay1; y += 1) {
        for (let x = ax0; x < ax1; x += 1) {
          const o = at(x, y, z);
          const c = Ec[o];
          if (c <= 0) continue;
          if (c < M[o]) continue;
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
          const tc = Math.pow(t, p.curve);
          const rd = p.rd0 + (p.rd1 - p.rd0) * tc;
          this._surfacePoint(x, y, z, pt);
          this._addMark({ x: pt[0], y: pt[1], z: pt[2], rd, str: c });
        }
      }
    }
  }

  /**
   * Append a mark, or if within sameSpot of an existing one, upgrade size in place.
   * Existing mark positions are NEVER changed.
   * @returns {boolean} true if a new entry was pushed
   */
  _addMark(m) {
    const same2 = this.p.sameSpot * this.p.sameSpot;
    for (let i = 0; i < this.marks.length; i += 1) {
      const o = this.marks[i];
      const dx = o.x - m.x, dy = o.y - m.y, dz = o.z - m.z;
      if (dx * dx + dy * dy + dz * dz <= same2) {
        // Same spot: grow a little toward the new size (not a sudden jump to full tool size).
        if (m.rd > o.rd) o.rd = Math.min(this.p.rd1, o.rd + (m.rd - o.rd) * 0.4);
        if (m.str > o.str) o.str = m.str;
        return false;
      }
    }
    if (this.marks.length >= this.p.maxMarks) return false;
    this.marks.push({ x: m.x, y: m.y, z: m.z, rd: m.rd, str: m.str });
    return true;
  }

  _packMarkList() {
    const { markList, marks, p } = this;
    markList.fill(0);
    const n = Math.min(marks.length, p.maxMarks);
    for (let i = 0; i < n; i += 1) {
      const m = marks[i];
      const o = i * 4;
      markList[o] = m.x;
      markList[o + 1] = m.y;
      markList[o + 2] = m.z;
      markList[o + 3] = m.rd;
    }
  }

  _rasterize(cur) {
    this.display.set(cur);
    this._packMarkList();
    this._rasterizeMarksOnly();
  }

  /** Debug/test packing into the 3D grid (shader does not use this). */
  _rasterizeMarksOnly() {
    const { L, p, dent, marks } = this;
    dent.fill(0);
    for (let n = 0; n < marks.length; n += 1) {
      const m = marks[n];
      const ix = Math.round(m.x), iy = Math.round(m.y), iz = Math.round(m.z);
      if (ix < 0 || iy < 0 || iz < 0 || ix >= L || iy >= L || iz >= L) continue;
      const code = Math.max(1, Math.min(255, Math.round((255 * m.rd) / p.rdMax)));
      const di = (ix + iy * L + iz * L * L) * 4;
      // Keep ALL marks visible in the list; for the legacy grid, prefer the first writer so a
      // later stronger neighbour cannot overwrite an earlier hole's cell (tests read marks[]).
      if (dent[di + 3] !== 0) continue;
      dent[di] = Math.round((m.x - ix + 0.5) * 255);
      dent[di + 1] = Math.round((m.y - iy + 0.5) * 255);
      dent[di + 2] = Math.round((m.z - iz + 0.5) * 255);
      dent[di + 3] = code;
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
      const n2 = (gx * gx + gy * gy + gz * gz) / (2 * h * 2 * h);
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
