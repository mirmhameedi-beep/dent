import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { BG_FRAG, FRAG, VERT } from "./shaders.js?v=bottomLight2";

const canvas = document.getElementById("viewer");
const loadingEl = document.getElementById("loading");
const errorEl = document.getElementById("error");
const errorText = document.getElementById("errorText");
const metaEl = document.getElementById("meta");

const params = new URLSearchParams(window.location.search);
const geometryOnly = params.get("mode") === "geometry";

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
controls.minDistance = 1.15;
controls.maxDistance = 8.0;
// Allow full orbit so the underside is reachable (was locked near the horizon).
controls.minPolarAngle = 0;
controls.maxPolarAngle = Math.PI;
controls.target.set(0, 0.05, 0);

let uniforms = null;
let pivot = new THREE.Vector3();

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

async function loadMeta() {
  try {
    const res = await fetch("/api/preview-meta", { cache: "no-store" });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "meta unavailable");
    const life = Number(data.life_remaining ?? data.L0_lifetime).toLocaleString("en-US");
    const modeNote = geometryOnly ? " · geometry inspection" : "";
    metaEl.textContent = `Initial life: ${life} units · read-only genesis state${modeNote}`;
    return data;
  } catch (err) {
    metaEl.textContent = geometryOnly
      ? "Physical rock preview · geometry inspection"
      : "Physical rock preview";
    console.warn(err);
    return null;
  }
}

async function loadVolume() {
  const metaRes = await fetch("/mesh/volume_meta.json", { cache: "no-store" });
  if (!metaRes.ok) throw new Error("volume meta missing — run generate_mesh.py");
  const meta = await metaRes.json();
  const binRes = await fetch(`/mesh/${meta.filename}?v=${meta.sha256.slice(0, 12)}`, {
    cache: "no-store",
  });
  if (!binRes.ok) throw new Error("volume bin missing");
  const buf = await binRes.arrayBuffer();
  const expected = meta.grid_l ** 3 * 4;
  if (buf.byteLength !== expected) {
    throw new Error(`volume size ${buf.byteLength} != ${expected}`);
  }
  return { meta, data: new Float32Array(buf) };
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
    closeup: { azim: 28, elev: THREE.MathUtils.degToRad(8), radius: R * 0.72 },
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

async function main() {
  await loadMeta();
  const { meta, data } = await loadVolume();
  const L = meta.grid_l;

  const texture = new THREE.Data3DTexture(data, L, L, L);
  texture.format = THREE.RedFormat;
  texture.type = THREE.FloatType;
  texture.minFilter = THREE.LinearFilter;
  texture.magFilter = THREE.LinearFilter;
  texture.unpackAlignment = 1;
  texture.needsUpdate = true;

  const origin = meta.origin;
  const span = meta.span;
  uniforms = {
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

  pivot = frameHero(origin, span);
  resize();
  loadingEl.hidden = true;

  // Review / capture helpers (console + ?view=)
  window.__dentPreview = {
    setView: (name) => setNamedView(name, origin, span),
    setGeometryOnly: (on) => {
      uniforms.uGeometryOnly.value = on ? 1.0 : 0.0;
    },
    captureDataUrl: () => canvas.toDataURL("image/png"),
    origin,
    span,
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

  const clock = new THREE.Clock();
  function tick() {
    const dt = clock.getDelta();
    if (idle && !params.get("view") && !params.get("still")) {
      const off = camera.position.clone().sub(pivot);
      off.applyAxisAngle(new THREE.Vector3(0, 1, 0), dt * 0.08);
      camera.position.copy(pivot).add(off);
      camera.lookAt(pivot);
      controls.target.copy(pivot);
    }
    controls.update();
    uniforms.uCamPos.value.copy(camera.position);
    renderer.render(scene, camera);
    requestAnimationFrame(tick);
  }
  tick();
}

main().catch((err) => {
  console.error(err);
  showError(err.message || "Could not load physical rock volume.");
});
