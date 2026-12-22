import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { BG_FRAG, FRAG, VERT } from "./shaders.js?v=dent10";
import { DentField, DENT_MAX_MARKS } from "./dents.js?v=dent22";
import { StrikeFx } from "./strikefx.js?v=fx8";
import { contributorId, uuid4 } from "./contributor.js?v=wall2";
import { refreshWall, startWallPolling } from "./wall.js?v=wall2";

const canvas = document.getElementById("viewer");
const loadingEl = document.getElementById("loading");
const errorEl = document.getElementById("error");
const errorText = document.getElementById("errorText");
const metaEl = document.getElementById("meta");
const noticeEl = document.getElementById("notice");
const strikeStatusEl = document.getElementById("strikeStatus");
const resetBtn = document.getElementById("resetBtn");

const params = new URLSearchParams(window.location.search);
const geometryOnly = params.get("mode") === "geometry";
// Canonical rock = frozen Tripo rock 2 (2026-12-12). Display-only colour + normal/roughness
// volumes are always used (physics never reads them). ?rock=2 is kept as a harmless legacy alias.
const rock2 = true;
const meshBase = "/mesh";

const renderer = new THREE.WebGLRenderer({
  canvas,
  antialias: true,
  alpha: false,
  powerPreference: "high-performance",
  preserveDrawingBuffer: true,
});
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
THREE.ColorManagement.enabled = false;
renderer.outputColorSpace = THREE.LinearSRGBColorSpace;
renderer.toneMapping = THREE.NoToneMapping;

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x121214);

const camera = new THREE.PerspectiveCamera(32, 1, 0.05, 40);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.05;
// Placeholders until the volume span is known; then clamp to the clear band.
controls.minDistance = 1.7;
controls.maxDistance = 5.2;
// Allow full orbit so the underside is reachable (was locked near the horizon).
controls.minPolarAngle = 0;
controls.maxPolarAngle = Math.PI;
controls.target.set(0, 0.05, 0);

let uniforms = null;
let pivot = new THREE.Vector3();
let volumeData = null;
let volumeMeta = null;
// Which density the viewer holds: lets it ask the server for just the cells that changed.
let densityVersion = null;
let densityEpoch = null;
let densityTexture = null;
// Display scars: amplified holes every viewer paints from the server mark list (see dents.js).
// volumeData stays the real physics density; scars are shared product state, not local-only paint.
let dentField = null;
let markListTexture = null; // RGBA32F list of strike holes (x,y,z,rd); not a 3D grid
const dentsEnabled = params.get("dents") !== "0";
let strikesEnabled = false;
let strikeBusy = false;
let selectedTool = 1;
let previewMeta = null;
let strikeFx = null;
let fxHold = false; // ?fxdemo=hold freezes effect time for a deterministic review capture
const TOOL_NAMES = { 1: "Chisel", 100: "Hammer", 1000: "Drill" };
const FIX_SCALE = 65536; // backend world fixed-point scale (physics FIX)

function showError(message) {
  loadingEl.hidden = true;
  errorEl.hidden = false;
  errorText.textContent = message;
}

function resize() {
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(1, Math.floor(rect.width));
  const h = Math.max(1, Math.floor(rect.height));
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  if (uniforms) {
    uniforms.uResolution.value.set(
      w * renderer.getPixelRatio(),
      h * renderer.getPixelRatio(),
    );
  }
}
window.addEventListener("resize", resize);

function formatLife(value) {
  return Number(value ?? 0).toLocaleString("en-US");
}

function updateMetaFromStone(stone, extra = "") {
  const life = formatLife(stone?.life_remaining ?? previewMeta?.life_remaining ?? previewMeta?.L0_lifetime);
  const version = stone?.state_version ?? previewMeta?.staging_state_version;
  const mode = previewMeta?.staging_mode ? ` · ${previewMeta.staging_mode}` : "";
  const ver = version == null ? "" : ` · v${version}`;
  const modeNote = geometryOnly ? " · geometry inspection" : "";
  metaEl.textContent = `Life remaining: ${life}${ver}${mode}${modeNote}${extra}`;
}

async function loadMeta() {
  try {
    const res = await fetch("/api/preview-meta", { cache: "no-store" });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "meta unavailable");
    previewMeta = data;
    // Staging serves the frozen asset (rock 2), the same density the viewer renders.
    strikesEnabled = Boolean(data.strikes_enabled) && !geometryOnly;
    if (strikesEnabled) {
      noticeEl.textContent = data.staging_durable
        ? "Durable staging — click the frozen stone to strike"
        : "Staging — click the frozen stone to strike";
      canvas.classList.add("strike-ready");
      // Restore wipes the shared stone: only show it when the server says this client may use it.
      if (resetBtn && data.durable_reset_allowed !== false && data.reset_allowed === true) resetBtn.hidden = false;
    } else if (geometryOnly) {
      noticeEl.textContent = "Geometry inspection — strikes stay off in this view";
      if (resetBtn) resetBtn.hidden = true;
    } else {
      noticeEl.textContent = "Read-only preview — staging is offline";
      if (resetBtn) resetBtn.hidden = true;
    }
    updateMetaFromStone({ life_remaining: data.life_remaining, state_version: data.staging_state_version });
    return data;
  } catch (err) {
    metaEl.textContent = geometryOnly
      ? "Physical rock preview · geometry inspection"
      : "Physical rock preview";
    if (noticeEl) noticeEl.textContent = "Read-only preview — staging is offline";
    console.warn(err);
    return null;
  }
}

/** Content hash from /api/preview-meta, used as ?v= so big assets are cached until the bytes change. */
function assetUrl(path, name) {
  // No hash known (meta unavailable): no ?v, so the server answers "revalidate" instead of
  // "immutable" and a wrong URL can never be pinned in the browser cache.
  const ver = previewMeta?.assets?.[name];
  return ver ? `${path}?v=${ver}` : path;
}

async function loadVolumeMeta() {
  const metaRes = await fetch(`${meshBase}/volume_meta.json`, { cache: "no-cache" });
  if (!metaRes.ok) throw new Error("volume meta missing — run generate_mesh.py");
  return metaRes.json();
}

/** The frozen genesis density from disk (only needed when live staging is unavailable). */
async function loadStaticDensity(meta) {
  const binRes = await fetch(`${meshBase}/${meta.filename}?v=${meta.sha256.slice(0, 12)}`);
  if (!binRes.ok) throw new Error("volume bin missing");
  const buf = await binRes.arrayBuffer();
  const expected = meta.grid_l ** 3 * 4;
  if (buf.byteLength !== expected) {
    throw new Error(`volume size ${buf.byteLength} != ${expected}`);
  }
  return new Float32Array(buf);
}

/** Optional display-only RGBA8 3D volume. Never read by physics. */
async function loadRgbaVolume(metaName, binName, assetKey) {
  try {
    const metaRes = await fetch(`${meshBase}/${metaName}`, { cache: "no-cache" });
    if (!metaRes.ok) return null;
    const meta = await metaRes.json();
    const binRes = await fetch(assetUrl(`${meshBase}/${binName}`, assetKey));
    if (!binRes.ok) return null;
    const buf = await binRes.arrayBuffer();
    const n = meta.grid_l;
    if (buf.byteLength !== n * n * n * 4) return null;
    const tex = new THREE.Data3DTexture(new Uint8Array(buf), n, n, n);
    tex.format = THREE.RGBAFormat;
    tex.type = THREE.UnsignedByteType;
    tex.minFilter = THREE.LinearFilter;
    tex.magFilter = THREE.LinearFilter;
    tex.wrapS = tex.wrapT = tex.wrapR = THREE.ClampToEdgeWrapping;
    tex.unpackAlignment = 1;
    // 192^3 mips can leave the sampler incomplete, and WebGL then skips the rock draw.
    tex.generateMipmaps = false;
    tex.needsUpdate = true;
    return tex;
  } catch (err) {
    console.warn(`${binName} unavailable`, err);
    return null;
  }
}

/** Optional display-only colour volume (RGBA8, sRGB albedo). Never read by physics. */
async function loadColorVolume() {
  return loadRgbaVolume("color_meta.json", "dent_color_rgba8.bin", "color");
}

/** Optional display-only world-normal + roughness volume. Never read by physics. */
async function loadNormalVolume() {
  return loadRgbaVolume("normal_meta.json", "dent_normal_rgba8.bin", "normal");
}

/** Optional display-only fine-detail map taken from rock 2's own texture (mirrored repeat). */
function loadDetailTexture() {
  return new Promise((resolve) => {
    new THREE.TextureLoader().load(
      assetUrl(`${meshBase}/detail.png`, "detail"),
      (tex) => {
        tex.wrapS = tex.wrapT = THREE.MirroredRepeatWrapping;
        tex.minFilter = THREE.LinearMipmapLinearFilter;
        tex.magFilter = THREE.LinearFilter;
        tex.generateMipmaps = true;
        tex.colorSpace = THREE.NoColorSpace;
        tex.anisotropy = 4;
        tex.needsUpdate = true;
        resolve(tex);
      },
      undefined,
      () => resolve(null),
    );
  });
}

async function loadLiveDensity(meta) {
  const res = await fetch("/api/staging/density", { cache: "no-store" });
  if (!res.ok) return null;
  const buf = await res.arrayBuffer();
  const expected = meta.grid_l ** 3 * 4;
  if (buf.byteLength !== expected) return null;
  const version = Number(res.headers.get("X-Dent-State-Version"));
  const epoch = res.headers.get("X-Dent-Epoch");
  densityVersion = Number.isFinite(version) && epoch ? version : null;
  densityEpoch = densityVersion === null ? null : epoch;
  const life = res.headers.get("X-Dent-Life-Remaining");
  if (life !== null && densityVersion !== null) {
    updateMetaFromStone({ life_remaining: Number(life), state_version: densityVersion });
  }
  return new Float32Array(buf);
}

/**
 * Bring the displayed density up to the server's tip. Normally this fetches only the cells that
 * changed (a few hundred bytes to ~20 KB); the full 1.5 MB volume is the fallback when the server
 * cannot answer exactly (reset, restart, too far behind, or any error).
 */
let syncChain = Promise.resolve();
/**
 * Syncs run strictly one at a time. The viewer syncs after its own strikes AND on a timer for
 * other people's strikes; if two overlapped, an older delta could land after a newer one and put
 * stale values back. Resolves true if the displayed rock changed.
 */
function syncDensity(opts = {}) {
  const run = syncChain.then(() => syncDensityNow(opts));
  syncChain = run.catch(() => {});
  return run;
}

async function syncDensityNow({ full = false } = {}) {
  if (!volumeMeta || !volumeData) return false;
  if (!full && densityVersion !== null && densityEpoch) {
    let res;
    try {
      res = await fetch(
        `/api/staging/delta?since=${densityVersion}&epoch=${densityEpoch}`,
        { cache: "no-store" },
      );
    } catch (err) {
      console.warn(err);
      return false; // offline blip: the next check retries; never answer it with a 1.5 MB download
    }
    if (res.status === 204) return false;
    if (res.status === 200) {
      try {
        const buf = await res.arrayBuffer();
        const n = Number(res.headers.get("X-Dent-Delta-Count"));
        const version = Number(res.headers.get("X-Dent-State-Version"));
        if (Number.isInteger(n) && n >= 0 && buf.byteLength === n * 8 && Number.isFinite(version)) {
          const idx = new Uint32Array(buf, 0, n);
          const val = new Float32Array(buf, n * 4, n);
          let ok = version >= densityVersion;
          for (let i = 0; ok && i < n; i += 1) {
            if (idx[i] >= volumeData.length) ok = false;
          }
          if (ok) {
            for (let i = 0; i < n; i += 1) volumeData[idx[i]] = val[i];
            pushDensity(idx);
            densityVersion = version;
            const life = res.headers.get("X-Dent-Life-Remaining");
            if (life !== null) updateMetaFromStone({ life_remaining: Number(life), state_version: version });
            return true;
          }
        }
      } catch (err) {
        console.warn(err);
      }
      // malformed body: fall through to the full download
    } else if (res.status !== 410) {
      return false; // 429 / 5xx: try again later instead of downloading the whole volume
    }
    // 410 (reset, restart, too far behind) or a malformed delta: resync with one full download.
  }
  const live = await loadLiveDensity(volumeMeta);
  if (live) {
    applyVolume(live);
    return true;
  }
  return false;
}

/**
 * Pick up other people's strikes. Cheap by construction: only while the tab is visible, an
 * unchanged check is a ~0.3 KB 204, the interval grows up to 4x while nothing happens, and the
 * server sets the base interval (`poll_ms` in /api/preview-meta, 0 = off).
 */
function startLivePolling() {
  const base = Number(previewMeta?.poll_ms) || 0;
  // ?fxdemo is a display-only review mode that must never contact staging.
  if (!strikesEnabled || base <= 0 || params.get("fxdemo")) return;
  let quiet = 0;
  let timer = null;
  const delay = () => base * Math.min(1 + 0.5 * quiet, 4) * (0.8 + Math.random() * 0.4);
  const schedule = () => {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(check, delay());
  };
  async function check() {
    if (!document.hidden && !strikeBusy) {
      const changed = await syncDensity();
      // Density advances with accepted strikes; pull the same shared scars other viewers see.
      if (changed) await syncMarks();
      quiet = changed ? 0 : Math.min(quiet + 1, 6);
    }
    schedule();
  }
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer);
    if (!document.hidden) {
      quiet = 0;
      check(); // catch up right away when the tab comes back
    }
  });
  schedule();
}

async function loadVolume() {
  const meta = await loadVolumeMeta();
  // With live staging the current density is the only copy we need. Previously the page
  // downloaded the static genesis volume first and then the live one on top of it.
  if (strikesEnabled) {
    try {
      // The dents are "current minus genesis", so fetch the (cacheable, content-hashed) genesis
      // alongside; if it is unavailable the rock simply shows no dents.
      const [live, genesis] = await Promise.all([
        loadLiveDensity(meta),
        dentsEnabled ? loadStaticDensity(meta).catch(() => null) : Promise.resolve(null),
      ]);
      if (live) return { meta, data: live, genesis };
    } catch (err) {
      console.warn(err);
    }
  }
  return { meta, data: await loadStaticDensity(meta), genesis: null };
}

function applyVolume(data) {
  if (!densityTexture || !volumeData) return;
  volumeData.set(data);
  pushDensity(null);
}

/** What the screen shows (and what clicks pick against): physics density plus the visual dents. */
function shownData() {
  return dentField ? dentField.display : volumeData;
}

/** Upload the mark list the shader loops over (call after any add/rebuild of marks). */
function syncMarkUniforms() {
  if (!dentField || !uniforms) return;
  uniforms.uMarkCount.value = dentField.marks.length;
  if (markListTexture) {
    markListTexture.image.data = dentField.markList;
    markListTexture.needsUpdate = true;
  }
}

/**
 * Refresh the shown density from physics. Marks are NEVER cleared here — scars come from the
 * shared server list via syncMarks / applyDisplayMarks, not from density peaks mid-session.
 */
function pushDensity(changedIdx) {
  if (dentField) {
    if (changedIdx) dentField.updateCells(volumeData, changedIdx);
    else dentField.setDensity(volumeData);
    densityTexture.image.data = dentField.display;
  } else {
    densityTexture.image.data = volumeData;
  }
  densityTexture.needsUpdate = true;
}

/** Paint the authoritative scar list every viewer syncs from staging. */
function applyDisplayMarks(marks) {
  if (!dentField) return;
  // Shown density is the physics tip. DentField.display starts empty, so marks alone
  // would leave the raymarch and picker looking at a blank volume. Shared scars are
  // display-only overlays on that density tip.
  if (volumeData) dentField.setDensity(volumeData);
  dentField.setAuthoritativeMarks(marks);
  if (densityTexture) {
    densityTexture.image.data = dentField.display;
    densityTexture.needsUpdate = true;
  }
  syncMarkUniforms();
}

/**
 * Pull shared scars from staging. If the server has none and allowPeakFallback is set (cold load
 * after a process restart), fall back to density-peak detection so existing wear is still visible.
 */
function applyPeakFallbackMarks() {
  if (!dentField || !volumeData) return;
  dentField.rebuildAll(volumeData);
  if (densityTexture) {
    densityTexture.image.data = dentField.display;
    densityTexture.needsUpdate = true;
  }
  syncMarkUniforms();
}

async function syncMarks({ allowPeakFallback = false } = {}) {
  if (!dentField) return;
  if (!strikesEnabled) {
    if (allowPeakFallback) applyPeakFallbackMarks();
    return;
  }
  try {
    const res = await fetch("/api/staging/marks", { cache: "no-store" });
    if (!res.ok) {
      if (allowPeakFallback) applyPeakFallbackMarks();
      return;
    }
    const body = await res.json();
    const marks = Array.isArray(body?.marks) ? body.marks : [];
    if (marks.length > 0) {
      applyDisplayMarks(marks);
      return;
    }
    if (allowPeakFallback) {
      applyPeakFallbackMarks();
      return;
    }
    applyDisplayMarks([]);
  } catch (err) {
    console.warn(err);
    if (allowPeakFallback) applyPeakFallbackMarks();
  }
}

/** Keep orbit zoom inside the distances where the 192³ colour volume still reads clearly. */
function applyClearZoomLimits(span) {
  const R = Math.max(span[0], span[1], span[2]);
  // Closest stop is 30% more zoom than the first clear-band clamp (R*1.05 / 1.3).
  // Farther than ~R*2.45 shrinks facets into a muddy silhouette.
  controls.minDistance = (R * 1.05) / 1.3;
  controls.maxDistance = R * 2.45;
  const dist = camera.position.distanceTo(controls.target);
  if (dist < controls.minDistance || dist > controls.maxDistance) {
    const dir = camera.position.clone().sub(controls.target);
    if (dir.lengthSq() < 1e-10) dir.set(0, 0, 1);
    dir.setLength(THREE.MathUtils.clamp(dist, controls.minDistance, controls.maxDistance));
    camera.position.copy(controls.target).add(dir);
  }
  controls.update();
}

/** Three-quarter elevated hero framing — broad base + off-centre peak visible. */
function frameHero(origin, span) {
  const center = new THREE.Vector3(
    origin[0] + span[0] * 0.5,
    origin[1] + span[1] * 0.38,
    origin[2] + span[2] * 0.5,
  );
  controls.target.copy(center);
  const elev = THREE.MathUtils.degToRad(18);
  const azim = THREE.MathUtils.degToRad(36);
  // ~70–80% of viewer area for the monolith
  const radius = Math.max(span[0], span[1], span[2]) * 1.48;
  camera.position.set(
    center.x + radius * Math.sin(azim) * Math.cos(elev),
    center.y + radius * Math.sin(elev),
    center.z + radius * Math.cos(azim) * Math.cos(elev),
  );
  controls.update();
  return center;
}

/** Named review poses for founder multi-angle capture. */
function setNamedView(name, origin, span) {
  const center = new THREE.Vector3(
    origin[0] + span[0] * 0.5,
    origin[1] + span[1] * 0.38,
    origin[2] + span[2] * 0.5,
  );
  const R = Math.max(span[0], span[1], span[2]);
  const elev = THREE.MathUtils.degToRad(12);
  const poses = {
    front: { azim: 0, elev, radius: R * 1.55 },
    rear: { azim: 180, elev, radius: R * 1.55 },
    left: { azim: -90, elev, radius: R * 1.55 },
    right: { azim: 90, elev, radius: R * 1.55 },
    three_quarter: { azim: 36, elev: THREE.MathUtils.degToRad(18), radius: R * 1.48 },
    closeup: { azim: 28, elev: THREE.MathUtils.degToRad(8), radius: (R * 1.05) / 1.3 },
    top: { azim: 20, elev: THREE.MathUtils.degToRad(68), radius: R * 1.7 },
    bottom: { azim: 20, elev: THREE.MathUtils.degToRad(-78), radius: R * 1.75 },
  };
  const pose = poses[name] || poses.three_quarter;
  const az = THREE.MathUtils.degToRad(pose.azim);
  controls.target.copy(center);
  if (name === "closeup") {
    controls.target.y += span[1] * 0.12;
    controls.target.x += span[0] * 0.08;
  }
  if (name === "bottom") {
    // Aim slightly above the resting plane so the underside fills the frame.
    controls.target.y = origin[1] + span[1] * 0.18;
  }
  camera.position.set(
    controls.target.x + pose.radius * Math.sin(az) * Math.cos(pose.elev),
    controls.target.y + pose.radius * Math.sin(pose.elev),
    controls.target.z + pose.radius * Math.cos(az) * Math.cos(pose.elev),
  );
  controls.update();
  pivot.copy(controls.target);
}

function sampleDens(x, y, z) {
  const data = shownData();
  if (!data || !volumeMeta) return 0;
  const origin = volumeMeta.origin;
  const span = volumeMeta.span;
  const L = volumeMeta.grid_l;
  const tx = (x - origin[0]) / span[0];
  const ty = (y - origin[1]) / span[1];
  const tz = (z - origin[2]) / span[2];
  if (tx < 0 || ty < 0 || tz < 0 || tx > 1 || ty > 1 || tz > 1) return 0;
  const i = Math.min(L - 1, Math.max(0, Math.floor(tx * L)));
  const j = Math.min(L - 1, Math.max(0, Math.floor(ty * L)));
  const k = Math.min(L - 1, Math.max(0, Math.floor(tz * L)));
  return data[i + j * L + k * L * L];
}

function hitAabb(ro, rd, bmin, bmax) {
  let t0 = 0;
  let t1 = Infinity;
  for (const axis of ["x", "y", "z"]) {
    const inv = 1 / (rd[axis] || 1e-12);
    let tmin = (bmin[axis] - ro[axis]) * inv;
    let tmax = (bmax[axis] - ro[axis]) * inv;
    if (tmin > tmax) {
      const tmp = tmin;
      tmin = tmax;
      tmax = tmp;
    }
    t0 = Math.max(t0, tmin);
    t1 = Math.min(t1, tmax);
    if (t1 < t0) return null;
  }
  return { t0, t1 };
}

function pickIsoHit(ndcX, ndcY) {
  if (!volumeMeta) return null;
  const origin = volumeMeta.origin;
  const span = volumeMeta.span;
  const iso = volumeMeta.iso_level;
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(new THREE.Vector2(ndcX, ndcY), camera);
  const ro = raycaster.ray.origin;
  const rd = raycaster.ray.direction.clone().normalize();
  const bmin = new THREE.Vector3(origin[0], origin[1], origin[2]);
  const bmax = new THREE.Vector3(origin[0] + span[0], origin[1] + span[1], origin[2] + span[2]);
  const hit = hitAabb(ro, rd, bmin, bmax);
  if (!hit) return null;
  const steps = 220;
  const dt = Math.max(1e-4, (hit.t1 - hit.t0) / steps);
  let prev = sampleDens(
    ro.x + rd.x * hit.t0,
    ro.y + rd.y * hit.t0,
    ro.z + rd.z * hit.t0,
  );
  for (let t = hit.t0 + dt; t <= hit.t1; t += dt) {
    const p = new THREE.Vector3(ro.x + rd.x * t, ro.y + rd.y * t, ro.z + rd.z * t);
    const dens = sampleDens(p.x, p.y, p.z);
    if (prev < iso && dens >= iso) {
      const u = Math.min(1, Math.max(0, (p.x - origin[0]) / span[0]));
      const v = Math.min(1, Math.max(0, (p.y - origin[1]) / span[1]));
      const w = Math.min(1, Math.max(0, (p.z - origin[2]) / span[2]));
      return {
        u,
        v,
        w,
        origin_world: [ro.x, ro.y, ro.z],
        dir_world: [rd.x, rd.y, rd.z],
        point: [p.x, p.y, p.z],
      };
    }
    prev = dens;
  }
  return null;
}

/** Trilinear density (smooth, unlike sampleDens' nearest voxel) for normals. */
function sampleDensSmooth(x, y, z) {
  const data = shownData();
  if (!data || !volumeMeta) return 0;
  const { origin, span, grid_l: L } = volumeMeta;
  const fx = ((x - origin[0]) / span[0]) * L - 0.5;
  const fy = ((y - origin[1]) / span[1]) * L - 0.5;
  const fz = ((z - origin[2]) / span[2]) * L - 0.5;
  const i0 = Math.floor(fx);
  const j0 = Math.floor(fy);
  const k0 = Math.floor(fz);
  const ax = fx - i0;
  const ay = fy - j0;
  const az = fz - k0;
  const at = (i, j, k) => {
    if (i < 0 || j < 0 || k < 0 || i >= L || j >= L || k >= L) return 0;
    return data[i + j * L + k * L * L];
  };
  let acc = 0;
  for (let dk = 0; dk < 2; dk++) {
    for (let dj = 0; dj < 2; dj++) {
      for (let di = 0; di < 2; di++) {
        const w = (di ? ax : 1 - ax) * (dj ? ay : 1 - ay) * (dk ? az : 1 - az);
        acc += w * at(i0 + di, j0 + dj, k0 + dk);
      }
    }
  }
  return acc;
}

/** Outward surface normal at a world point from the density gradient (display-only). */
function surfaceNormal(p, fallbackDir) {
  const e = (volumeMeta ? volumeMeta.span[0] / volumeMeta.grid_l : 0.03) * 0.8;
  const gx = sampleDensSmooth(p[0] + e, p[1], p[2]) - sampleDensSmooth(p[0] - e, p[1], p[2]);
  const gy = sampleDensSmooth(p[0], p[1] + e, p[2]) - sampleDensSmooth(p[0], p[1] - e, p[2]);
  const gz = sampleDensSmooth(p[0], p[1], p[2] + e) - sampleDensSmooth(p[0], p[1], p[2] - e);
  const len = Math.hypot(gx, gy, gz);
  if (len > 1e-6) return [-gx / len, -gy / len, -gz / len];
  if (fallbackDir) return [-fallbackDir[0], -fallbackDir[1], -fallbackDir[2]];
  return [0, 1, 0];
}

function strikeMessage(payload, tool, applied) {
  const name = TOOL_NAMES[tool] || `Tool ${tool}`;
  const reason = payload.reason || payload.outcome_kind || "";
  if (applied) {
    const spent = payload.k_eff == null ? tool : payload.k_eff;
    return `${name} landed · ${Number(spent).toLocaleString()} life spent`;
  }
  switch (reason) {
    case "topology_reject":
      return "Refused — that strike would split the stone. Nothing was spent.";
    case "miss":
      return "Missed — click on the stone.";
    case "insufficient_local_capacity":
      return "Too little material there for that tool. Nothing was spent.";
    case "invalid_tool":
      return "That tool isn't available.";
    default:
      return `No change${reason ? ` (${reason})` : ""}. Nothing was spent.`;
  }
}

async function strikeAim(aim) {
  if (!strikesEnabled || strikeBusy || !aim) return null;
  strikeBusy = true;
  strikeStatusEl.textContent = "Striking…";
  // Surface normal BEFORE the strike changes the density (effects fly out of this surface).
  const hitNormal = aim.point ? surfaceNormal(aim.point, aim.dir_world) : null;
  const toolAtClick = selectedTool;
  // Hit FX only after the server confirms applied — never optimistic. A pre-response chip burst
  // looked like a successful strike even when the engine later refused; reject FX still plays for
  // topology_reject / insufficient_local_capacity once the response arrives.
  try {
    const res = await fetch("/api/staging/strike_aim", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        u: aim.u,
        v: aim.v,
        w: aim.w,
        tool_k: selectedTool,
        client_strike_uuid: uuid4(),
        contributor_id: contributorId(),
        origin_world: aim.origin_world,
        dir_world: aim.dir_world,
      }),
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 429) {
        const wait = Number(payload.retry_after) || 1;
        strikeStatusEl.textContent = `Too fast — wait ${wait}s. Nothing was spent.`;
        return payload;
      }
      if (res.status === 413 || res.status === 422) {
        strikeStatusEl.textContent = "That strike wasn't valid. Nothing was spent.";
        return payload;
      }
      const detail = payload.detail || payload.error || `HTTP ${res.status}`;
      strikeStatusEl.textContent = `Strike rejected: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`;
      return payload;
    }
    const landed = Boolean(payload.applied);
    strikeStatusEl.textContent = strikeMessage(payload, toolAtClick, landed);
    if (strikeFx && aim.point) {
      // Prefer the engine's exact hit point; fall back to the clicked surface point.
      const hp = Array.isArray(payload.hit_point_fix) && payload.hit_point_fix.length === 3
        ? payload.hit_point_fix.map((v) => v / FIX_SCALE)
        : aim.point;
      const reason = payload.reason || payload.outcome_kind || "";
      if (landed) {
        strikeFx.strike({ point: hp, normal: hitNormal, k: payload.k_eff || toolAtClick, kind: "hit" });
      } else if (reason === "topology_reject" || reason === "insufficient_local_capacity") {
        strikeFx.strike({ point: aim.point, normal: hitNormal, k: toolAtClick, kind: "reject" });
      }
    }
    // The strike response already carries the new life/version, so no separate /stone request.
    if (payload.after) updateMetaFromStone(payload.after);
    // Only a strike that landed changed the rock; a refusal costs no extra download at all.
    if (landed) await syncDensity();
    // Shared scars: every viewer paints the server tip list (not a local-only stamp).
    if (landed && dentField) {
      if (Array.isArray(payload.display_marks)) {
        applyDisplayMarks(payload.display_marks);
      } else {
        const before = dentField.marks.length;
        await syncMarks();
        // Older staging can accept the strike and omit the mark list. Stamp the
        // confirmed hit so the hole still appears; a later shared tip replaces it.
        if (dentField.marks.length <= before && volumeMeta) {
          const hp = Array.isArray(payload.hit_point_fix) && payload.hit_point_fix.length === 3
            ? payload.hit_point_fix.map((v) => v / FIX_SCALE)
            : aim.point;
          if (hp) {
            dentField.addMarkAtWorld(hp, volumeMeta.origin, volumeMeta.span, payload.k_eff || toolAtClick);
            applyDisplayMarks(dentField.marks);
          }
        }
      }
    }
    if (landed) await refreshWall();
    window.__dentPreview.lastStrike = payload;
    return payload;
  } catch (err) {
    strikeStatusEl.textContent = `Strike failed: ${err.message || err}`;
    return null;
  } finally {
    strikeBusy = false;
  }
}

async function strikeFromPointer(clientX, clientY) {
  const rect = canvas.getBoundingClientRect();
  const ndcX = ((clientX - rect.left) / rect.width) * 2 - 1;
  const ndcY = -(((clientY - rect.top) / rect.height) * 2 - 1);
  const aim = pickIsoHit(ndcX, ndcY);
  if (!aim) {
    strikeStatusEl.textContent = "No stone under that click";
    return null;
  }
  return strikeAim(aim);
}

async function main() {
  await loadMeta();
  // Start the big optional downloads now so they overlap with the density fetch, instead of
  // running one after another (the page used to wait for the sum of all of them).
  const colorPromise = rock2 && !geometryOnly ? loadColorVolume() : Promise.resolve(null);
  const normalPromise = rock2 && !geometryOnly ? loadNormalVolume() : Promise.resolve(null);
  // Original PBR normals replace the synthetic grain overlay. ?detail=1 keeps the old map.
  const detailPromise = rock2 && !geometryOnly && params.get("detail") === "1"
    ? loadDetailTexture()
    : Promise.resolve(null);
  const { meta, data, genesis } = await loadVolume();
  volumeMeta = meta;
  volumeData = data;
  const L = meta.grid_l;
  if (genesis && genesis.length === data.length) {
    dentField = new DentField(genesis, L);
    dentField.setDensity(data);
    // Prefer the shared server scar list; peak-detect only if staging has no marks yet.
    await syncMarks({ allowPeakFallback: true });
    // Cold load must copy the live tip into the shown field. Existing shared marks take
    // the setAuthoritativeMarks path, which does not fill display by itself.
    dentField.setDensity(volumeData);
  }

  const texture = new THREE.Data3DTexture(dentField ? dentField.display : data, L, L, L);
  densityTexture = texture;
  texture.format = THREE.RedFormat;
  texture.type = THREE.FloatType;
  texture.minFilter = THREE.LinearFilter;
  texture.magFilter = THREE.LinearFilter;
  texture.unpackAlignment = 1;
  texture.generateMipmaps = false;
  texture.needsUpdate = true;

  const [colorTex, normalTex, detailTex] = await Promise.all([colorPromise, normalPromise, detailPromise]);
  const dummyDetail = new THREE.DataTexture(new Uint8Array([128, 128, 128, 255]), 1, 1);
  dummyDetail.needsUpdate = true;
  const dummyColor = new THREE.Data3DTexture(new Uint8Array([128, 128, 128, 255]), 1, 1, 1);
  dummyColor.format = THREE.RGBAFormat;
  dummyColor.type = THREE.UnsignedByteType;
  dummyColor.generateMipmaps = false;
  dummyColor.minFilter = THREE.LinearFilter;
  dummyColor.magFilter = THREE.LinearFilter;
  dummyColor.needsUpdate = true;
  const dummyNormal = new THREE.Data3DTexture(new Uint8Array([128, 255, 128, 200]), 1, 1, 1);
  dummyNormal.format = THREE.RGBAFormat;
  dummyNormal.type = THREE.UnsignedByteType;
  dummyNormal.generateMipmaps = false;
  dummyNormal.minFilter = THREE.LinearFilter;
  dummyNormal.magFilter = THREE.LinearFilter;
  dummyNormal.needsUpdate = true;
  const pbrReady = Boolean(colorTex && normalTex);
  // Re-upload density after the large colour/normal volumes so the ISO surface stays bound.
  texture.needsUpdate = true;

  // Strike holes as an RGBA32F list (x,y,z,rd). Not a 3D grid: nearby hits must not share one cell.
  markListTexture = new THREE.DataTexture(
    dentField ? dentField.markList : new Float32Array(DENT_MAX_MARKS * 4),
    DENT_MAX_MARKS,
    1,
    THREE.RGBAFormat,
    THREE.FloatType,
  );
  markListTexture.minFilter = THREE.NearestFilter;
  markListTexture.magFilter = THREE.NearestFilter;
  markListTexture.needsUpdate = true;

  const origin = meta.origin;
  const span = meta.span;
  uniforms = {
    uMarkList: { value: markListTexture },
    uMarkCount: { value: dentField ? dentField.marks.length : 0 },
    uGridL: { value: L },
    uHasDent: { value: dentField ? 1.0 : 0.0 },
    uColor: { value: colorTex || dummyColor },
    uHasColor: { value: colorTex ? 1.0 : 0.0 },
    uNormal: { value: normalTex || dummyNormal },
    uHasNormal: { value: pbrReady ? 1.0 : 0.0 },
    uDetail: { value: detailTex || dummyDetail },
    uHasDetail: { value: detailTex ? 1.0 : 0.0 },
    uDetailAmp: { value: params.get("damp") != null ? Number(params.get("damp")) : 0.10 },
    uDetailBump: { value: params.get("dbump") != null ? Number(params.get("dbump")) : 0.0035 },
    uDetailScale: { value: Number(params.get("dscale")) || 2.2 },
    uColorGamma: { value: Number(params.get("cgamma")) || 1.0 },
    uColorGain: { value: Number(params.get("cgain")) || (pbrReady ? 1.0 : 0.8) },
    uNormEps: { value: params.get("neps") != null ? Number(params.get("neps")) : 0.003 },
    uEdgeAA: { value: params.get("aa") != null ? Number(params.get("aa")) : 1.0 },
    uSharp: { value: params.get("sharp") != null ? Number(params.get("sharp")) : 1.0 },
    uColorContrast: { value: params.get("ccon") != null ? Number(params.get("ccon")) : (pbrReady ? 1.0 : 0.6) },
    uColorMean: { value: params.get("cmean") != null ? Number(params.get("cmean")) : 0.36 },
    uColorSat: { value: params.get("csat") != null ? Number(params.get("csat")) : (pbrReady ? 1.0 : 0.85) },
    uUnderLift: { value: params.get("ulift") != null ? Number(params.get("ulift")) : 0.6 },
    uDensity: { value: texture },
    uIso: { value: meta.iso_level },
    uOrigin: { value: new THREE.Vector3().fromArray(origin) },
    uSpan: { value: new THREE.Vector3().fromArray(span) },
    uCamPos: { value: new THREE.Vector3() },
    uResolution: { value: new THREE.Vector2() },
    uGeometryOnly: { value: geometryOnly ? 1.0 : 0.0 },
  };

  const mat = new THREE.ShaderMaterial({
    vertexShader: VERT,
    fragmentShader: FRAG,
    uniforms,
    side: THREE.BackSide,
  });

  // Exact volume AABB — authentic density only (no display sculpt padding)
  const box = new THREE.Mesh(
    new THREE.BoxGeometry(span[0], span[1], span[2]),
    mat,
  );
  box.position.set(
    origin[0] + span[0] * 0.5,
    origin[1] + span[1] * 0.5,
    origin[2] + span[2] * 0.5,
  );
  scene.add(box);

  const bg = new THREE.Mesh(
    new THREE.SphereGeometry(20, 16, 12),
    new THREE.ShaderMaterial({
      side: THREE.BackSide,
      uniforms: { uResolution: uniforms.uResolution },
      vertexShader: `void main(){ gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }`,
      fragmentShader: BG_FRAG,
    }),
  );
  scene.add(bg);

  applyClearZoomLimits(span);
  pivot = frameHero(origin, span);
  resize();
  loadingEl.hidden = true;

  strikeFx = new StrikeFx({ viewer: canvas, camera, THREE });

  // Review / capture helpers (console + ?view=)
  window.__dentPreview = {
    strikeFx,
    /** Testing: the density the viewer currently displays, and which server version it is. */
    density: () => ({ data: volumeData, version: densityVersion, epoch: densityEpoch }),
    /** Testing: the display-only dent field (null with ?dents=0): genesis `g`, shown `display`, tint `dent`. */
    dentField: () => dentField,
    /** Testing: change dent tuning on the fly (e.g. { rd1: 0.4 }) and redraw. */
    retuneDents: (over) => {
      if (!dentField) return false;
      Object.assign(dentField.p, over);
      dentField._packMarkList();
      syncMarkUniforms();
      return true;
    },
    /** Testing: number of frames rendered so far (to verify the idle cap). */
    frames: () => renderer.info.render.frame,
    /** Fire the feedback effects at a clicked surface point without striking (testing). */
    previewFx: (ndcX, ndcY, k = 1, kind = "hit") => {
      const aim = pickIsoHit(ndcX, ndcY);
      if (!aim) return false;
      strikeFx.strike({ point: aim.point, normal: surfaceNormal(aim.point, aim.dir_world), k, kind });
      return true;
    },
    setView: (name) => setNamedView(name, origin, span),
    setGeometryOnly: (on) => {
      uniforms.uGeometryOnly.value = on ? 1.0 : 0.0;
    },
    captureDataUrl: () => canvas.toDataURL("image/png"),
    camera,
    target: controls.target,
    minDistance: () => controls.minDistance,
    maxDistance: () => controls.maxDistance,
    origin,
    span,
    lastStrike: null,
    pickIsoHit,
    strikeFromNdc: async (ndcX, ndcY) => strikeAim(pickIsoHit(ndcX, ndcY)),
    strikeFromPointer,
    getMetaText: () => metaEl.textContent,
    getStatusText: () => strikeStatusEl.textContent,
    strikesEnabled: () => strikesEnabled,
  };

  const initialView = params.get("view");
  if (initialView) setNamedView(initialView, origin, span);

  let idle = true;
  const markActive = () => {
    idle = false;
    clearTimeout(markActive._t);
    markActive._t = setTimeout(() => {
      idle = true;
    }, 2800);
  };
  controls.addEventListener("start", markActive);

  document.querySelectorAll(".view-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const name = btn.getAttribute("data-view");
      if (!name) return;
      setNamedView(name, origin, span);
      markActive();
      clearTimeout(markActive._t);
      markActive._t = setTimeout(() => {
        idle = true;
      }, 5000);
    });
  });

  document.querySelectorAll(".tool-btn[data-tool]").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedTool = Number(btn.getAttribute("data-tool")) || 1;
      document.querySelectorAll(".tool-btn[data-tool]").forEach((other) => {
        other.classList.toggle("active", other === btn);
      });
      markActive();
    });
  });

  if (resetBtn) {
    resetBtn.addEventListener("click", async () => {
      if (!strikesEnabled) return;
      strikeStatusEl.textContent = "Restoring genesis…";
      try {
        const res = await fetch("/api/staging/reset", { method: "POST" });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          strikeStatusEl.textContent = res.status === 403
            ? "Restore isn't available from here."
            : res.status === 429
              ? `Too fast — wait ${Number(payload.retry_after) || 1}s.`
              : `Reset rejected: ${payload.detail || payload.error || res.status}`;
          return;
        }
        strikeStatusEl.textContent = "Genesis restored";
        if (strikeFx) strikeFx.clear();
        if (payload.state) updateMetaFromStone(payload.state);
        await syncDensity({ full: true });
        // Reset clears the server mark log; sync the empty shared tip (no peak fallback).
        await syncMarks({ allowPeakFallback: false });
      } catch (err) {
        strikeStatusEl.textContent = `Reset failed: ${err.message || err}`;
      }
    });
  }

  let pointerDown = null;
  canvas.addEventListener("pointerdown", (ev) => {
    pointerDown = { x: ev.clientX, y: ev.clientY, t: Date.now() };
  });
  canvas.addEventListener("pointerup", async (ev) => {
    if (!pointerDown) return;
    const dx = ev.clientX - pointerDown.x;
    const dy = ev.clientY - pointerDown.y;
    const moved = Math.hypot(dx, dy);
    pointerDown = null;
    if (moved > 7) return;
    if (!strikesEnabled) return;
    markActive();
    await strikeFromPointer(ev.clientX, ev.clientY);
  });

  // Idle frame cap. The raymarch is the expensive part of the page; while nobody is touching the
  // rock a still view looks identical at 30 fps and costs half the GPU/battery. Full rate
  // whenever the user interacts (drag, wheel, damping), a strike is in flight, or effects play.
  // Ambient auto-spin is OFF by default (aiming strikes); opt in with ?spin=1 for a showcase.
  const IDLE_FRAME_S = 1 / 30;
  const ambientSpin = params.get("spin") === "1" || params.get("spin") === "true";
  let held = false; // a pointer is down on the canvas (orbiting)
  canvas.addEventListener("pointerdown", () => { held = true; });
  const release = () => { if (held) { held = false; markActive(); } };
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  canvas.addEventListener("wheel", markActive, { passive: true });

  const clock = new THREE.Clock();
  let pending = 0; // time since the last rendered frame
  function tick() {
    requestAnimationFrame(tick);
    pending += clock.getDelta();
    const calm = idle && !held && !strikeBusy && !(strikeFx && strikeFx.active);
    if (calm && pending < IDLE_FRAME_S - 0.004) return;
    const dt = pending;
    pending = 0;
    if (ambientSpin && idle && !params.get("view") && !strikeBusy) {
      const off = camera.position.clone().sub(pivot);
      off.applyAxisAngle(new THREE.Vector3(0, 1, 0), dt * 0.08);
      camera.position.copy(pivot).add(off);
      camera.lookAt(pivot);
      controls.target.copy(pivot);
    }
    controls.update();
    uniforms.uCamPos.value.copy(camera.position);
    renderer.render(scene, camera);
    if (strikeFx) strikeFx.update(fxHold ? 0 : dt);
  }

  // ?fxdemo=1 : cycle sample effects (all three tools, plus a refused strike) for visual review.
  // Display-only; never contacts staging.
  if (params.get("fxdemo")) {
    const spots = [
      [0.0, 0.05, 1], [-0.25, -0.05, 100], [0.3, 0.15, 1000],
      [0.05, -0.3, 100], [-0.12, 0.2, 1], [0.2, -0.12, 1000],
    ];
    const fire = (i, kind) => {
      const [x, y, k] = spots[i % spots.length];
      const aim = pickIsoHit(x, y);
      if (!aim) return;
      strikeFx.strike({ point: aim.point, normal: surfaceNormal(aim.point, aim.dir_world), k, kind });
    };
    if (params.get("fxdemo") === "hold") {
      // Deterministic still: one burst per tool, advanced a fixed 0.1 s, then frozen for capture.
      // Waits for the volume to be ready; fires once.
      window.__fxHoldPending = true;
      setTimeout(() => {
        spots.forEach((_, i) => fire(i, i === 5 ? "reject" : "hit"));
        strikeFx.update(0.05);
        strikeFx.update(0.05);
        fxHold = true;
      }, 1500);
    } else {
      let n = 0;
      setInterval(() => {
        fire(n, n % 7 === 6 ? "reject" : "hit");
        n += 1;
      }, 650);
    }
  }
  tick();
  startLivePolling();
  if (geometryOnly) {
    const wall = document.getElementById("wall");
    if (wall) wall.hidden = true;
  } else {
    contributorId();
    startWallPolling();
  }
}

main().catch((err) => {
  console.error(err);
  showError(err.message || "Could not load physical rock volume.");
});
