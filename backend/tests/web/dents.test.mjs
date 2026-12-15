// The visual dents are display-only, but they are what the player sees for every strike, so their
// behaviour is pinned here against the REAL frozen rock and the REAL carves of one Chisel, Hammer and
// Drill strike (fixtures from web-preview/tools/make_dent_fixtures.py).
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { DENT_PARAMS, DentField } from "../../../web-preview/static/js/dents.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..", "..", "..");
const L = 72;
const ISO = 120;

const bin = fs.readFileSync(path.join(root, "web-preview", "static", "mesh", "dent_density_f32.bin"));
const genesis = new Float32Array(bin.buffer.slice(bin.byteOffset, bin.byteOffset + bin.byteLength));
const fixtures = JSON.parse(fs.readFileSync(path.join(here, "fixtures", "dent_carves.json"), "utf8"));

function carved(name) {
  const cur = new Float32Array(genesis);
  const c = fixtures.carves[name];
  c.indices.forEach((i, n) => {
    cur[i] = c.values[n];
  });
  return { cur, indices: Uint32Array.from(c.indices) };
}

function measure(field) {
  // Cells the DENT opens (solid in the physics density, empty on screen); borderline cells the real carve flips itself do not count.
  const base = field.cur || genesis;
  let removed = 0;
  const lo = [L, L, L];
  const hi = [-1, -1, -1];
  for (let i = 0; i < genesis.length; i += 1) {
    if (base[i] >= ISO && field.display[i] < ISO) {
      removed += 1;
      const c = [i % L, Math.floor(i / L) % L, Math.floor(i / (L * L))];
      for (let a = 0; a < 3; a += 1) {
        lo[a] = Math.min(lo[a], c[a]);
        hi[a] = Math.max(hi[a], c[a]);
      }
    }
  }
  return { removed, extent: hi.map((h, a) => (removed ? h - lo[a] + 1 : 0)) };
}

/** Every mark the shader would draw: voxel position (cell centres are integers) and hole radius in voxels. */
function marks(field) {
  const out = [];
  const d = field.dent;
  for (let i = 0; i < genesis.length; i += 1) {
    const a = d[i * 4 + 3];
    if (!a) continue;
    const x = i % L;
    const y = Math.floor(i / L) % L;
    const z = Math.floor(i / (L * L));
    out.push({
      x: x + d[i * 4] / 255 - 0.5,
      y: y + d[i * 4 + 1] / 255 - 0.5,
      z: z + d[i * 4 + 2] / 255 - 0.5,
      rd: (a / 255) * field.p.rdMax,
    });
  }
  return out;
}

function rebuilt(cur) {
  const f = new DentField(genesis, L);
  f.rebuildAll(cur);
  f.cur = cur;
  return f;
}

test("fixtures describe the frozen rock", () => {
  assert.equal(genesis.length, L * L * L);
  assert.equal(fixtures.grid_l, L);
  for (const name of ["chisel", "hammer", "drill"]) {
    assert.equal(fixtures.carves[name].applied, true, name);
    assert.ok(fixtures.carves[name].indices.length > 0, name);
  }
});

test("an untouched rock shows exactly the physics density and no tint", () => {
  const f = rebuilt(new Float32Array(genesis));
  assert.deepEqual(f.display, genesis);
  assert.ok(f.dent.every((v) => v === 0));
});

test("every tool leaves a tiny mark, and bigger tools leave bigger ones", () => {
  const m = {};
  const pits = {};
  for (const name of ["chisel", "hammer", "drill"]) {
    const f = rebuilt(carved(name).cur);
    const mk = marks(f);
    assert.equal(mk.length, 1, `${name} marks ${JSON.stringify(mk)}`);
    m[name] = mk[0];
    pits[name] = measure(f);
    // the mark sits on the stone surface (the genesis iso level), where the player sees the hole
    assert.ok(Math.abs(f._gAt(mk[0].x, mk[0].y, mk[0].z) - ISO) < 8, `${name} off the surface`);
  }
  // Needle-sized: a Chisel is a dot, a Hammer a needle tip, a Drill a pin. All under a voxel across.
  assert.ok(m.chisel.rd >= 0.08 && m.chisel.rd <= 0.25, `chisel rd ${m.chisel.rd}`);
  assert.ok(m.hammer.rd > m.chisel.rd * 1.2 && m.hammer.rd <= 0.4, `hammer rd ${m.hammer.rd}`);
  assert.ok(m.drill.rd > m.hammer.rd * 1.4 && m.drill.rd <= 0.6, `drill rd ${m.drill.rd}`);
  // Nothing is carved away: the shown density is exactly the physics density.
  for (const name of ["chisel", "hammer", "drill"]) assert.equal(pits[name].removed, 0, name);
});

test("damage is bounded: any number of strikes on one spot stays a tiny scar", () => {
  for (const name of ["chisel", "hammer", "drill"]) {
    for (const times of [1, 30, 300, 3000]) {
      // Repeated strikes pile their carve on the same cells (cumulative density loss).
      const cur = new Float32Array(genesis);
      const c = fixtures.carves[name];
      c.indices.forEach((i, n) => {
        cur[i] = Math.max(0, genesis[i] - times * (genesis[i] - c.values[n]));
      });
      const f = rebuilt(cur);
      const mk = marks(f);
      assert.ok(mk.length >= 1 && mk.length <= 6, `${name} x${times}: ${mk.length} marks`);
      for (const k of mk) assert.ok(k.rd <= DENT_PARAMS.rd1 + 0.01, `${name} x${times}: rd ${k.rd}`);
      const m = measure(f);
      assert.equal(m.removed, 0, `${name} x${times} opened ${m.removed} cells`);
      for (const e of m.extent) assert.ok(e <= 6, `${name} x${times} extent ${m.extent}`);
      for (let i = 0; i < genesis.length; i += 1) {
        assert.ok(f.display[i] >= 0, "display never negative");
        assert.ok(f.display[i] <= cur[i] + 1e-4, "display never adds material");
      }
    }
  }
});

test("a Chisel next to a Hammer keeps its own mark", () => {
  // The Hammer's carve has a wide, low tail; a nearby Chisel must still count as its own peak.
  const cur = new Float32Array(genesis);
  for (const [name, dx, dy, dz] of [["hammer", 0, 0, 0], ["chisel", -7, 5, 7]]) {
    const c = fixtures.carves[name];
    c.indices.forEach((i, n) => {
      const x = (i % L) + dx;
      const y = (Math.floor(i / L) % L) + dy;
      const z = Math.floor(i / (L * L)) + dz;
      const j = x + y * L + z * L * L;
      cur[j] = Math.max(0, cur[j] - (genesis[i] - c.values[n]));
    });
  }
  const mk = marks(rebuilt(cur));
  assert.equal(mk.length, 2, JSON.stringify(mk));
  const [a, b] = mk.sort((p, q) => p.x - q.x);
  assert.ok(a.x < 32 && b.x >= 32, JSON.stringify(mk));
  assert.ok(a.rd < b.rd, "the chisel mark is the smaller one");
});

test("nearby strikes on the same face each keep their own hole", () => {
  // A fresh hit a few voxels from an earlier one must ADD a mark, not move the old one.
  for (const [dx, dy, dz] of [[-3, 2, 2], [-5, 3, 4], [4, -3, -4]]) {
    const cur = new Float32Array(genesis);
    for (const [name, ox, oy, oz] of [["chisel", 0, 0, 0], ["hammer", dx, dy, dz]]) {
      const c = fixtures.carves[name];
      c.indices.forEach((i, n) => {
        const x = (i % L) + ox;
        const y = (Math.floor(i / L) % L) + oy;
        const z = Math.floor(i / (L * L)) + oz;
        const j = x + y * L + z * L * L;
        cur[j] = Math.max(0, cur[j] - (genesis[i] - c.values[n]));
      });
    }
    const mk = marks(rebuilt(cur));
    assert.equal(mk.length, 2, `offset ${dx},${dy},${dz}: ${JSON.stringify(mk)}`);
  }
});
test("a Hammer on the flank of a Drill keeps its own mark", () => {
  // Real play: a Hammer lands 8-10 voxels from an earlier Drill, on the slope of the Drill's wide carve.
  const cur = new Float32Array(genesis);
  for (const [name, dx, dy, dz] of [["drill", 0, 0, 0], ["hammer", -8, 4, 7]]) {
    const c = fixtures.carves[name];
    c.indices.forEach((i, n) => {
      const x = (i % L) + dx;
      const y = (Math.floor(i / L) % L) + dy;
      const z = Math.floor(i / (L * L)) + dz;
      const j = x + y * L + z * L * L;
      cur[j] = Math.max(0, cur[j] - (genesis[i] - c.values[n]));
    });
  }
  const mk = marks(rebuilt(cur));
  assert.equal(mk.length, 2, JSON.stringify(mk));
  const sizes = mk.map((k) => k.rd).sort((a, b) => a - b);
  assert.ok(sizes[0] < sizes[1], `sizes ${sizes}`);
});
test("nothing changes away from the strike", () => {
  const { cur, indices } = carved("drill");
  const f = rebuilt(cur);
  // Everything farther than the reach of a dent from any carved cell is untouched.
  const reach = DENT_PARAMS.rb + DENT_PARAMS.rm + DENT_PARAMS.rs + DENT_PARAMS.snapIters + 1;
  const near = new Uint8Array(genesis.length);
  for (const idx of indices) {
    const x = idx % L;
    const y = Math.floor(idx / L) % L;
    const z = Math.floor(idx / (L * L));
    for (let dz = -reach; dz <= reach; dz += 1) {
      for (let dy = -reach; dy <= reach; dy += 1) {
        for (let dx = -reach; dx <= reach; dx += 1) {
          const X = x + dx;
          const Y = y + dy;
          const Z = z + dz;
          if (X >= 0 && Y >= 0 && Z >= 0 && X < L && Y < L && Z < L) near[X + Y * L + Z * L * L] = 1;
        }
      }
    }
  }
  for (let i = 0; i < genesis.length; i += 1) {
    if (!near[i]) {
      assert.equal(f.display[i], genesis[i]);
      assert.equal(f.dent.subarray(i * 4, i * 4 + 4).every((v) => v === 0), true);
    }
  }
});

test("incremental updates equal a full rebuild for one strike", () => {
  // A single strike's updateCells must match rebuildAll. (Several strikes in a row intentionally
  // KEEP earlier marks under updateCells; rebuildAll re-detects from density alone and may drop
  // a weak hole under a later Hammer — that is why marks are persistent across live updates.)
  for (const name of ["chisel", "hammer", "drill"]) {
    const field = new DentField(genesis, L);
    field.rebuildAll(new Float32Array(genesis));
    const cur = new Float32Array(genesis);
    const c = fixtures.carves[name];
    const idx = Uint32Array.from(c.indices);
    idx.forEach((i, n) => { cur[i] = c.values[n]; });
    field.updateCells(cur, idx);
    const full = rebuilt(cur);
    assert.deepEqual(field.display, full.display, `${name}: display`);
    assert.deepEqual(field.dent, full.dent, `${name}: marks`);
  }
});

test("a later Hammer on the same face does not erase earlier Chisel holes", () => {
  const field = new DentField(genesis, L);
  const cur = new Float32Array(genesis);
  field.rebuildAll(cur);
  for (const [name, dx, dy, dz] of [["chisel", 0, 0, 0], ["chisel", -5, 3, 4], ["hammer", 2, -1, -2]]) {
    const c = fixtures.carves[name];
    const touched = [];
    c.indices.forEach((i, n) => {
      const x = (i % L) + dx, y = (Math.floor(i / L) % L) + dy, z = Math.floor(i / (L * L)) + dz;
      const j = x + y * L + z * L * L;
      cur[j] = Math.max(0, cur[j] - (genesis[i] - c.values[n]));
      touched.push(j);
    });
    field.updateCells(cur, Uint32Array.from(touched));
  }
  assert.ok(marks(field).length >= 2, JSON.stringify(marks(field)));
});

test("restoring genesis removes every dent", () => {
  const field = new DentField(genesis, L);
  const cur = new Float32Array(genesis);
  field.rebuildAll(cur);
  const c = fixtures.carves.drill;
  const idx = Uint32Array.from(c.indices);
  idx.forEach((i, n) => {
    cur[i] = c.values[n];
  });
  field.updateCells(cur, idx);
  assert.ok(marks(field).length > 0);
  // Restore is a whole-volume rebuild (the staging reset path), not a partial updateCells.
  field.rebuildAll(new Float32Array(genesis));
  assert.deepEqual(field.display, genesis);
  assert.ok(field.dent.every((v) => v === 0));
  assert.equal(field.marks.length, 0);
});

test("a reset applied as a whole-volume rebuild also clears the dents", () => {
  const field = rebuilt(carved("hammer").cur);
  assert.ok(marks(field).length > 0);
  field.rebuildAll(new Float32Array(genesis));
  assert.deepEqual(field.display, genesis);
  assert.ok(field.dent.every((v) => v === 0));
});
