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
  let tinted = 0;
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
    if (field.dent[i] > 8) tinted += 1;
  }
  return { removed, tinted, extent: hi.map((h, a) => (removed ? h - lo[a] + 1 : 0)) };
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

test("every tool leaves a small visible hole, and bigger tools leave bigger ones", () => {
  const m = {};
  for (const name of ["chisel", "hammer", "drill"]) m[name] = measure(rebuilt(carved(name).cur));
  // Visible but pin-sized: the single-tap Chisel opens a few surface cells and tints a patch.
  assert.ok(m.chisel.removed >= 3, `chisel removed ${m.chisel.removed}`);
  assert.ok(m.chisel.removed <= 12, `chisel removed ${m.chisel.removed}`);
  assert.ok(m.chisel.tinted >= 40, `chisel tinted ${m.chisel.tinted}`);
  // Ordering by tool, and every single strike stays small (the rock has ~81,000 solid cells).
  assert.ok(m.hammer.removed >= m.chisel.removed * 1.5, JSON.stringify(m));
  assert.ok(m.drill.removed > m.hammer.removed * 1.4, JSON.stringify(m));
  assert.ok(m.drill.tinted > m.hammer.tinted, JSON.stringify(m));
  for (const name of ["chisel", "hammer", "drill"]) {
    assert.ok(m[name].removed <= 60, `${name} opened ${m[name].removed} cells`);
    for (const e of m[name].extent) assert.ok(e <= 8, `${name} extent ${m[name].extent}`);
  }
});

test("damage is bounded: any number of strikes on one spot stays a small crater", () => {
  const base = measure(rebuilt(carved("drill").cur));
  for (const name of ["chisel", "hammer", "drill"]) {
    for (const times of [1, 30, 300, 3000]) {
      // Repeated strikes pile their carve on the same cells (cumulative density loss).
      const cur = new Float32Array(genesis);
      const c = fixtures.carves[name];
      c.indices.forEach((i, n) => {
        cur[i] = Math.max(0, genesis[i] - times * (genesis[i] - c.values[n]));
      });
      const f = rebuilt(cur);
      const m = measure(f);
      assert.ok(m.removed <= 60, `${name} x${times} opened ${m.removed} cells (a single drill: ${base.removed})`);
      for (const e of m.extent) assert.ok(e <= 8, `${name} x${times} extent ${m.extent}`);
      for (let i = 0; i < genesis.length; i += 1) {
        assert.ok(f.display[i] >= 0, "display never negative");
        assert.ok(f.display[i] <= cur[i] + 1e-4, "display never adds material");
      }
    }
  }
});

test("a Chisel next to a Hammer keeps its own hole", () => {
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
  const f = rebuilt(cur);
  let hammerSide = 0;
  let chiselSide = 0;
  for (let i = 0; i < genesis.length; i += 1) {
    if (cur[i] >= ISO && f.display[i] < ISO) {
      const x = i % L;
      if (x >= 32) hammerSide += 1;
      else chiselSide += 1;
    }
  }
  assert.ok(hammerSide >= 6, `hammer hole ${hammerSide}`);
  assert.ok(chiselSide >= 1, `chisel hole ${chiselSide}`);
  let chiselCore = 0;
  for (let i = 0; i < genesis.length; i += 1) if (f.dent[i] > 150 && i % L < 32) chiselCore += 1;
  assert.ok(chiselCore >= 6, `chisel dark core ${chiselCore}`);
});
test("nothing changes away from the strike", () => {
  const { cur, indices } = carved("drill");
  const f = rebuilt(cur);
  // Everything farther than the reach of a dent from any carved cell is untouched.
  const reach = Math.max(DENT_PARAMS.rm, DENT_PARAMS.rb) + Math.ceil(DENT_PARAMS.r1 * DENT_PARAMS.haloScale + DENT_PARAMS.haloAdd) + DENT_PARAMS.snapSteps + 1;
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
      assert.equal(f.dent[i], 0);
    }
  }
});

test("incremental updates equal a full rebuild (live polling path)", () => {
  const field = new DentField(genesis, L);
  const cur = new Float32Array(genesis);
  field.rebuildAll(cur);
  for (const name of ["chisel", "hammer", "drill"]) {
    const c = fixtures.carves[name];
    const idx = Uint32Array.from(c.indices);
    idx.forEach((i, n) => {
      cur[i] = c.values[n];
    });
    field.updateCells(cur, idx);
    const full = rebuilt(cur);
    assert.deepEqual(field.display, full.display, `${name}: display`);
    assert.deepEqual(field.dent, full.dent, `${name}: tint`);
  }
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
  assert.ok(measure(field).removed > 0);
  idx.forEach((i) => {
    cur[i] = genesis[i];
  });
  field.updateCells(cur, idx);
  assert.deepEqual(field.display, genesis);
  assert.ok(field.dent.every((v) => v === 0));
});

test("a reset applied as a whole-volume rebuild also clears the dents", () => {
  const field = rebuilt(carved("hammer").cur);
  assert.ok(measure(field).removed > 0);
  field.rebuildAll(new Float32Array(genesis));
  assert.deepEqual(field.display, genesis);
  assert.ok(field.dent.every((v) => v === 0));
});
