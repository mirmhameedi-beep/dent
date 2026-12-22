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

// Identity world mapping for addMarkAtWorld tests (voxel i ↔ world i+0.5).
const ORIGIN = [0, 0, 0];
const SPAN = [L, L, L];

function carved(name) {
  const cur = new Float32Array(genesis);
  const c = fixtures.carves[name];
  c.indices.forEach((i, n) => {
    cur[i] = c.values[n];
  });
  return { cur, indices: Uint32Array.from(c.indices) };
}

function measure(field) {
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

/** Live marks the shader draws (from the persistent list, not the legacy 3D pack). */
function marks(field) {
  return field.marks.map((m) => ({ x: m.x, y: m.y, z: m.z, rd: m.rd }));
}

function rebuilt(cur) {
  const f = new DentField(genesis, L);
  f.rebuildAll(cur);
  f.cur = cur;
  return f;
}

function hit(field, x, y, z, toolK) {
  // addMarkAtWorld: world = origin + (voxel + 0.5) / L * span → voxel = world/span*L - 0.5
  return field.addMarkAtWorld([x + 0.5, y + 0.5, z + 0.5], ORIGIN, SPAN, toolK);
}

test("fixtures describe the frozen rock", () => {
  assert.equal(genesis.length, L * L * L);
  assert.equal(fixtures.grid_l, L);
  for (const name of ["chisel", "hammer", "drill"]) {
    assert.equal(fixtures.carves[name].applied, true, name);
    assert.ok(fixtures.carves[name].indices.length > 0, name);
  }
});

test("an untouched rock shows exactly the physics density and no marks", () => {
  const f = rebuilt(new Float32Array(genesis));
  assert.deepEqual(f.display, genesis);
  assert.equal(f.marks.length, 0);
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
    assert.ok(Math.abs(f._gAt(mk[0].x, mk[0].y, mk[0].z) - ISO) < 8, `${name} off the surface`);
  }
  assert.ok(m.chisel.rd >= 0.08 && m.chisel.rd <= 0.25, `chisel rd ${m.chisel.rd}`);
  assert.ok(m.hammer.rd > m.chisel.rd * 1.2 && m.hammer.rd <= 0.4, `hammer rd ${m.hammer.rd}`);
  assert.ok(m.drill.rd > m.hammer.rd * 1.4 && m.drill.rd <= 0.6, `drill rd ${m.drill.rd}`);
  for (const name of ["chisel", "hammer", "drill"]) assert.equal(pits[name].removed, 0, name);
});

test("damage is bounded: any number of strikes on one spot stays a tiny scar", () => {
  for (const name of ["chisel", "hammer", "drill"]) {
    for (const times of [1, 30, 300, 3000]) {
      const cur = new Float32Array(genesis);
      const c = fixtures.carves[name];
      c.indices.forEach((i, n) => {
        cur[i] = Math.max(0, genesis[i] - times * (genesis[i] - c.values[n]));
      });
      const f = rebuilt(cur);
      const mk = marks(f);
      assert.ok(mk.length >= 1 && mk.length <= 6, `${name} x${times}: ${mk.length} marks`);
      for (const k of mk) assert.ok(k.rd <= DENT_PARAMS.rd1 + 0.01, `${name} x${times}: rd ${k.rd}`);
      assert.equal(measure(f).removed, 0, `${name} x${times} opened cells`);
      for (let i = 0; i < genesis.length; i += 1) {
        assert.ok(f.display[i] >= 0, "display never negative");
        assert.ok(f.display[i] <= cur[i] + 1e-4, "display never adds material");
      }
    }
  }
});

test("cursor hits: nearby strikes each keep a hole; holes never move", () => {
  // This is the live-play contract. Density peaks are not involved.
  const f = new DentField(genesis, L);
  f.rebuildAll(new Float32Array(genesis));
  assert.equal(f.marks.length, 0);

  hit(f, 40, 36, 50, 1); // Chisel
  const first = { ...f.marks[0] };
  assert.equal(f.marks.length, 1);

  // Nearby (well outside sameSpot): must ADD, must not move the first hole.
  hit(f, 41.2, 36.3, 50.1, 100); // Hammer ~1.3 voxels away
  assert.equal(f.marks.length, 2, JSON.stringify(marks(f)));
  assert.equal(f.marks[0].x, first.x);
  assert.equal(f.marks[0].y, first.y);
  assert.equal(f.marks[0].z, first.z);

  hit(f, 42.5, 35.5, 49.5, 1000); // Drill nearby
  assert.equal(f.marks.length, 3, JSON.stringify(marks(f)));
  assert.equal(f.marks[0].x, first.x);
  assert.equal(f.marks[0].y, first.y);
  assert.equal(f.marks[0].z, first.z);

  // A stronger tool almost on top of the first Chisel upgrades size but does NOT move it.
  hit(f, 40.1, 36.05, 50.05, 1000);
  assert.equal(f.marks.length, 3, "same-spot must not add a fourth mark");
  assert.equal(f.marks[0].x, first.x);
  assert.equal(f.marks[0].y, first.y);
  assert.equal(f.marks[0].z, first.z);
  assert.ok(f.marks[0].rd > first.rd, "same-spot upgrade grows the hole");
});

test("two hits in the same voxel cell both stay in the mark list", () => {
  // The old 3D pack could only store one mark per cell; the shader list must keep both.
  const f = new DentField(genesis, L);
  f.rebuildAll(new Float32Array(genesis));
  hit(f, 30.1, 30.1, 30.1, 1);
  hit(f, 30.4, 30.2, 30.3, 1); // same rounded cell, > sameSpot apart (~0.37? check)
  // 0.3,0.1,0.2 → dist ~= 0.37 < 0.55 sameSpot — use a clearer split
  f.marks = [];
  f._packMarkList();
  hit(f, 30.0, 30.0, 30.0, 1);
  hit(f, 30.8, 30.0, 30.0, 1); // 0.8 voxels: same cell if rounded from 30.0/30.8 → 30/31 actually
  hit(f, 30.2, 30.2, 30.2, 100); // may sameSpot with first
  assert.ok(f.marks.length >= 2, JSON.stringify(marks(f)));
  // Explicit: positions 0.7 apart in one axis, both round to different or same — list length 2
  f.marks = [];
  hit(f, 20.0, 20.0, 20.0, 1);
  hit(f, 20.7, 20.0, 20.0, 1);
  assert.equal(f.marks.length, 2);
  assert.ok(Math.abs(f.markList[0] - f.marks[0].x) < 1e-5);
  assert.ok(Math.abs(f.markList[4] - f.marks[1].x) < 1e-5);
  assert.ok(f.markList[3] > 0 && f.markList[7] > 0, "both rows packed for the shader");
});

test("live density sync does not erase or move marks", () => {
  const f = new DentField(genesis, L);
  f.rebuildAll(new Float32Array(genesis));
  hit(f, 40, 36, 50, 1);
  hit(f, 42, 37, 51, 100);
  const before = marks(f).map((m) => ({ ...m }));
  const cur = carved("drill").cur;
  f.updateCells(cur, carved("drill").indices);
  assert.deepEqual(marks(f), before);
  assert.deepEqual(f.display, cur);
});

test("a later Hammer stamp does not erase earlier Chisel stamps", () => {
  const f = new DentField(genesis, L);
  f.rebuildAll(new Float32Array(genesis));
  hit(f, 40, 36, 50, 1);
  hit(f, 41.5, 36.5, 50.5, 1);
  hit(f, 43, 35, 49, 100);
  hit(f, 45, 34, 48, 1000);
  assert.equal(f.marks.length, 4, JSON.stringify(marks(f)));
});

test("cold-load: a Chisel next to a Hammer still shows two peaks", () => {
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
});

test("cold-load: a Hammer on the flank of a Drill keeps its own mark", () => {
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
});

test("setAuthoritativeMarks replaces the list with the shared server tip", () => {
  const f = new DentField(genesis, L);
  f.rebuildAll(new Float32Array(genesis));
  hit(f, 40, 36, 50, 1);
  hit(f, 45, 34, 48, 100);
  assert.equal(f.marks.length, 2);
  f.setAuthoritativeMarks([
    { x: 10.5, y: 20.25, z: 30.0, rd: 0.4 },
    { x: 12.0, y: 21.0, z: 31.0, rd: 0.55 },
  ]);
  assert.deepEqual(marks(f), [
    { x: 10.5, y: 20.25, z: 30.0, rd: 0.4 },
    { x: 12.0, y: 21.0, z: 31.0, rd: 0.55 },
  ]);
  f.setAuthoritativeMarks([]);
  assert.equal(f.marks.length, 0);
});

test("shared marks keep the physics density once it has been copied in", () => {
  const f = new DentField(genesis, L);
  f.setDensity(genesis);
  f.setAuthoritativeMarks([
    { x: 10.5, y: 20.25, z: 30.0, rd: 0.4 },
    { x: 12.0, y: 21.0, z: 31.0, rd: 0.55 },
  ]);
  assert.deepEqual(f.display, genesis);
  assert.equal(f.marks.length, 2);
});

test("restoring genesis removes every dent", () => {
  const field = new DentField(genesis, L);
  field.rebuildAll(new Float32Array(genesis));
  hit(field, 40, 36, 50, 1000);
  assert.ok(field.marks.length > 0);
  field.rebuildAll(new Float32Array(genesis));
  assert.deepEqual(field.display, genesis);
  assert.equal(field.marks.length, 0);
  assert.ok(field.dent.every((v) => v === 0));
});

test("a reset applied as a whole-volume rebuild also clears the dents", () => {
  const field = rebuilt(carved("hammer").cur);
  assert.ok(marks(field).length > 0);
  field.rebuildAll(new Float32Array(genesis));
  assert.deepEqual(field.display, genesis);
  assert.equal(field.marks.length, 0);
});

test("shared marks do not fill shown density; the viewer must copy the physics tip", () => {
  const field = new DentField(genesis, L);
  assert.ok(field.display.every((v) => v === 0));
  field.setAuthoritativeMarks([
    { x: 35.5, y: 8.56, z: 35.5, rd: 0.25 },
    { x: 43.3, y: 40.6, z: 60.1, rd: 0.25 },
  ]);
  assert.equal(field.marks.length, 2);
  assert.ok(field.display.every((v) => v === 0));
  field.setDensity(genesis);
  assert.deepEqual(field.display, genesis);
  const viewer = fs.readFileSync(path.join(root, "web-preview", "static", "js", "viewer.js"), "utf8");
  assert.match(
    viewer,
    /dentField = new DentField\(genesis, L\);[\s\S]*await syncMarks\(\{ allowPeakFallback: true \}\);[\s\S]*dentField\.setDensity\(volumeData\);/,
  );
  assert.match(viewer, /if \(volumeData\) dentField\.setDensity\(volumeData\);/);
});
