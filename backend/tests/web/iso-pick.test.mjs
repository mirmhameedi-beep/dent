// The website's tap picker must agree with the server's raycast, because the server decides where the
// dent goes. Server hits come from web-preview/tools/make_pick_fixture.py on the frozen rock.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { pickIso } from "../../../web-preview/static/js/iso-pick.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const floats = (...parts) => {
  const b = fs.readFileSync(path.join(root, ...parts));
  return new Float32Array(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength));
};
const mesh = ["web-preview", "static", "mesh"];
const meta = JSON.parse(fs.readFileSync(path.join(root, ...mesh, "volume_meta.json"), "utf8"));
const density = floats(...mesh, "dent_density_f32.bin");
const rows = floats("app", "Tests", "DentTests", "fixtures", "server_pick_rays.bin");
const VOXEL = meta.span[0] / meta.grid_l;

test("picker agrees with the server on every fixture ray", () => {
  let hits = 0;
  let disagree = 0;
  let worst = 0;
  for (let i = 0; i < rows.length; i += 7) {
    const [ox, oy, oz, dx, dy, dz, server] = rows.subarray(i, i + 7);
    const len = Math.hypot(dx, dy, dz);
    const p = pickIso([ox, oy, oz], [dx / len, dy / len, dz / len], density, meta);
    if ((p === null) !== server < 0) disagree += 1;
    else if (p) {
      hits += 1;
      worst = Math.max(worst, Math.abs(Math.hypot(p[0] - ox, p[1] - oy, p[2] - oz) - server) / VOXEL);
    }
  }
  console.log(`web picker vs server: rays=${rows.length / 7} hits=${hits} hitOrMissDisagreements=${disagree} worstGapVoxels=${worst.toFixed(4)}`);
  assert.equal(rows.length / 7, 18432);
  assert.ok(hits > 5000);
  assert.equal(disagree, 0);
  assert.ok(worst < 0.02, `worst gap ${worst} voxels`);
});

test("rays that cannot reach the rock miss", () => {
  assert.equal(pickIso([8, 8, 8], [1, 0, 0], density, meta), null);
  assert.equal(pickIso([0, 0, 3.2], [0, 0, 1], density, meta), null, "rock behind the camera");
  assert.equal(pickIso([0, 0, 3.2], [0, 0, -1], new Float32Array(density.length), meta), null, "no rock");
});

test("viewer.js picks through this module", () => {
  const viewer = fs.readFileSync(path.join(root, "web-preview", "static", "js", "viewer.js"), "utf8");
  assert.match(viewer, /import \{ pickIso \} from "\.\/iso-pick\.js/);
  assert.match(viewer, /const point = pickIso\(ro, rd, data, volumeMeta\);/);
});
