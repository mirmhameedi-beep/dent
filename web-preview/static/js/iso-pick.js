/** Where a ray first meets the rock.
 *
 * Same surface and same cell-by-cell walk as the server's raycast (backend/physics/raycast.py):
 * trilinear density on voxel centres, zero outside the grid, first point at or above ISO. The ray is
 * rounded as the server rounds it, because a grazing ray can meet a different ridge without that.
 * The server still decides every strike. RockVolumePicker.swift is the same algorithm.
 */

const FIX = 65536; // the server's fixed-point scale
const BISECTIONS = 40;

/** First s in [0, 1] where c3 s^3 + c2 s^2 + c1 s + c0 >= iso, or -1. */
function firstCrossing(c0, c1, c2, c3, iso) {
  const f = (s) => ((c3 * s + c2) * s + c1) * s + c0;
  if (c0 >= iso) return 0;
  // Between turning points the cubic is monotone, so each piece crosses at most once.
  const cuts = [];
  const a = 3 * c3;
  const b = 2 * c2;
  if (a !== 0) {
    const disc = b * b - 4 * a * c1;
    if (disc >= 0) {
      const root = Math.sqrt(disc);
      cuts.push((-b - root) / (2 * a), (-b + root) / (2 * a));
    }
  } else if (b !== 0) {
    cuts.push(-c1 / b);
  }
  const ends = cuts.filter((s) => s > 0 && s < 1).sort((x, y) => x - y);
  ends.push(1);
  let lo = 0;
  for (let hi of ends) {
    if (f(hi) >= iso) {
      for (let n = 0; n < BISECTIONS; n++) {
        const mid = 0.5 * (lo + hi);
        if (f(mid) >= iso) hi = mid;
        else lo = mid;
      }
      return hi;
    }
    lo = hi;
  }
  return -1;
}

/**
 * World point [x, y, z] where the ray meets the rock, or null for a miss. `rd` is a unit vector.
 * `data` is the density grid with x fastest; `meta` is volume_meta.json.
 */
export function pickIso(origin3, dir3, data, meta) {
  const ro = origin3.map((x) => Math.round(x * FIX) / FIX);
  const rd = dir3.map((x) => Math.round(x * FIX) / FIX);
  const { origin, span, grid_l: L, iso_level: iso } = meta;
  // Voxel coordinates: node i sits exactly at i.
  const p = [0, 1, 2].map((a) => ((ro[a] - origin[a]) / span[a]) * L - 0.5);
  const v = [0, 1, 2].map((a) => (rd[a] / span[a]) * L);

  let t = 0;
  let tEnd = Infinity;
  for (let a = 0; a < 3; a++) {
    if (v[a] === 0) {
      if (p[a] < -1 || p[a] > L) return null;
      continue;
    }
    const t0 = (-1 - p[a]) / v[a];
    const t1 = (L - p[a]) / v[a];
    t = Math.max(t, Math.min(t0, t1));
    tEnd = Math.min(tEnd, Math.max(t0, t1));
  }
  if (!(t < tEnd) || tEnd === Infinity) return null;

  const cell = [0, 1, 2].map((a) => {
    const x = p[a] + v[a] * t;
    const i = Math.floor(x);
    return v[a] < 0 && x === i ? i - 1 : i;
  });
  const nextPlane = (a) =>
    v[a] === 0 ? Infinity : (cell[a] + (v[a] > 0 ? 1 : 0) - p[a]) / v[a];
  const next = [nextPlane(0), nextPlane(1), nextPlane(2)];
  const at = (i, j, k) =>
    i < 0 || j < 0 || k < 0 || i >= L || j >= L || k >= L ? 0 : data[i + j * L + k * L * L];
  const inCell = (a, time) => Math.min(1, Math.max(0, p[a] + v[a] * time - cell[a]));

  for (let n = 0; n < 4 * L + 32; n++) {
    const tOut = Math.max(t, Math.min(next[0], next[1], next[2], tEnd));
    const [i, j, k] = cell;
    const d000 = at(i, j, k);
    const d100 = at(i + 1, j, k);
    const d010 = at(i, j + 1, k);
    const d110 = at(i + 1, j + 1, k);
    const d001 = at(i, j, k + 1);
    const d101 = at(i + 1, j, k + 1);
    const d011 = at(i, j + 1, k + 1);
    const d111 = at(i + 1, j + 1, k + 1);
    // Trilinear density never exceeds its largest corner.
    if (Math.max(d000, d100, d010, d110, d001, d101, d011, d111) >= iso) {
      const x = inCell(0, t);
      const y = inCell(1, t);
      const z = inCell(2, t);
      const dx = inCell(0, tOut) - x;
      const dy = inCell(1, tOut) - y;
      const dz = inCell(2, tOut) - z;
      const kx = d100 - d000;
      const ky = d010 - d000;
      const kz = d001 - d000;
      const kxy = d110 - d100 - d010 + d000;
      const kxz = d101 - d100 - d001 + d000;
      const kyz = d011 - d010 - d001 + d000;
      const kxyz = d111 - d110 - d101 - d011 + d100 + d010 + d001 - d000;
      const c0 = d000 + kx * x + ky * y + kz * z + kxy * x * y + kxz * x * z + kyz * y * z + kxyz * x * y * z;
      const c1 =
        kx * dx + ky * dy + kz * dz +
        kxy * (x * dy + y * dx) + kxz * (x * dz + z * dx) + kyz * (y * dz + z * dy) +
        kxyz * (dx * y * z + x * dy * z + x * y * dz);
      const c2 =
        kxy * dx * dy + kxz * dx * dz + kyz * dy * dz +
        kxyz * (x * dy * dz + y * dx * dz + z * dx * dy);
      const c3 = kxyz * dx * dy * dz;
      const s = firstCrossing(c0, c1, c2, c3, iso);
      if (s >= 0) {
        const tHit = t + (tOut - t) * s;
        return ro.map((x, a) => x + rd[a] * tHit);
      }
    }
    if (tOut >= tEnd) return null;
    for (let a = 0; a < 3; a++) {
      if (next[a] <= tOut) {
        cell[a] += v[a] > 0 ? 1 : -1;
        next[a] = nextPlane(a);
      }
    }
    t = tOut;
  }
  return null;
}
