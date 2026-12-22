/** Option A density raymarch + approved studio material (GLSL).
 *
 * Authentic ISO=120 isosurface only — no display-only geometry sculpt.
 * Material / lighting aligned to research/v1-decision-baseline render_approved_rock.py.
 */
export const VERT = /* glsl */ `
varying vec3 vWorldPos;
void main() {
  vec4 wp = modelMatrix * vec4(position, 1.0);
  vWorldPos = wp.xyz;
  gl_Position = projectionMatrix * viewMatrix * wp;
}
`;

export const FRAG = /* glsl */ `
precision highp float;
precision highp sampler3D;

uniform sampler3D uDensity;
uniform sampler3D uColor;    // optional display-only baked colour (rock 2)
uniform float uHasColor;     // 1.0 = use uColor as albedo
uniform sampler3D uNormal;   // display-only world normal (rgb) + roughness (a)
uniform float uHasNormal;    // 1.0 = shade with baked Tripo normals / roughness
uniform sampler2D uMarkList;  // display-only strike holes: RGBA32F rows (x,y,z,rd) in voxels
uniform float uMarkCount;     // how many rows are live (0 = none)
uniform float uGridL;         // density grid size (72): world→voxel uses the same mapping as dents.js
uniform float uHasDent;       // 1.0 = marks are in use
uniform float uColorGamma;   // sRGB-encoded colour -> albedo (2.2 = linearise)
uniform float uColorGain;    // albedo multiplier for the baked-colour path
uniform float uNormEps;       // normal sampling distance as a fraction of |span| (0.0018 = old)
uniform float uEdgeAA;        // silhouette anti-aliasing strength (0 = off)
uniform float uSharp;         // zoom-out colour unsharp amount (0 = off)
uniform float uColorContrast; // <1 compresses tone variation (soften dark stains)
uniform float uColorMean;     // luminance the compression pivots on
uniform float uColorSat;      // colour saturation (1 = baked)
uniform float uUnderLift;     // extra underside/ambient fill for the baked-colour path
uniform sampler2D uDetail;   // rock-2 fine-grain detail (high-pass luminance, 0.5 = neutral)
uniform float uHasDetail;
uniform float uDetailAmp;    // albedo modulation amount
uniform float uDetailBump;   // shading-normal relief amount (display only; density unchanged)
uniform float uDetailScale;  // world units -> detail tiles
uniform float uIso;
uniform vec3 uOrigin;
uniform vec3 uSpan;
uniform vec3 uCamPos;
uniform vec2 uResolution;
uniform float uGeometryOnly; // 1.0 = limestone albedo inspection; 0.0 = charcoal/copper

varying vec3 vWorldPos;

float latticeHash(vec3 c, float seed) {
  float v = dot(c, vec3(374761.393, 668265.263, 2147483.647)) + seed * 1597334.677;
  v = fract(sin(v) * 43758.5453);
  return v * 2.0 - 1.0;
}

float hashNoise(vec3 p, float freq, float seed) {
  vec3 xs = p * freq + vec3(seed * 13.7, seed * 29.3, seed * 47.1);
  vec3 i = floor(xs);
  vec3 f = fract(xs);
  vec3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);

  float c000 = latticeHash(i + vec3(0.0, 0.0, 0.0), seed);
  float c100 = latticeHash(i + vec3(1.0, 0.0, 0.0), seed);
  float c010 = latticeHash(i + vec3(0.0, 1.0, 0.0), seed);
  float c110 = latticeHash(i + vec3(1.0, 1.0, 0.0), seed);
  float c001 = latticeHash(i + vec3(0.0, 0.0, 1.0), seed);
  float c101 = latticeHash(i + vec3(1.0, 0.0, 1.0), seed);
  float c011 = latticeHash(i + vec3(0.0, 1.0, 1.0), seed);
  float c111 = latticeHash(i + vec3(1.0, 1.0, 1.0), seed);

  float c00 = mix(c000, c100, u.x);
  float c10 = mix(c010, c110, u.x);
  float c01 = mix(c001, c101, u.x);
  float c11 = mix(c011, c111, u.x);
  float c0 = mix(c00, c10, u.y);
  float c1 = mix(c01, c11, u.y);
  return mix(c0, c1, u.z);
}

vec3 worldToTex(vec3 w) {
  return (w - uOrigin) / uSpan;
}

vec3 sampleAlbedo(vec3 w) {
  return pow(texture(uColor, worldToTex(w)).rgb, vec3(uColorGamma)) * uColorGain;
}

float sampleDens(vec3 w) {
  vec3 t = worldToTex(w);
  if (any(lessThan(t, vec3(0.0))) || any(greaterThan(t, vec3(1.0)))) return 0.0;
  return texture(uDensity, t).r;
}

vec3 densGrad(vec3 w) {
  // ~0.5 voxel: sub-voxel central differences on a trilinear field give per-cell facets.
  float e = length(uSpan) * uNormEps;
  return vec3(
    sampleDens(w + vec3(e, 0.0, 0.0)) - sampleDens(w - vec3(e, 0.0, 0.0)),
    sampleDens(w + vec3(0.0, e, 0.0)) - sampleDens(w - vec3(0.0, e, 0.0)),
    sampleDens(w + vec3(0.0, 0.0, e)) - sampleDens(w - vec3(0.0, 0.0, e))
  ) / (2.0 * e);
}

bool hitAabb(vec3 ro, vec3 rd, vec3 bmin, vec3 bmax, out float t0, out float t1) {
  vec3 inv = 1.0 / rd;
  vec3 tmin = (bmin - ro) * inv;
  vec3 tmax = (bmax - ro) * inv;
  vec3 t1v = min(tmin, tmax);
  vec3 t2v = max(tmin, tmax);
  t0 = max(max(t1v.x, t1v.y), t1v.z);
  t1 = min(min(t2v.x, t2v.y), t2v.z);
  return t1 >= max(t0, 0.0);
}

float facetedH(vec3 q) {
  float r1 = 1.0 - abs(hashNoise(q, 14.0, 941.0));
  float r2 = 1.0 - abs(hashNoise(q, 34.0, 977.0));
  float r3 = hashNoise(q, 78.0, 997.0);
  return 0.55 * r1 + 0.30 * r2 + 0.15 * r3;
}

vec3 evalAlbedo(vec3 w, vec3 n, float ao) {
  float X = w.x;
  float Y = w.y;
  float Z = w.z;
  float u = 0.78 * X + 0.44 * Y - 0.44 * Z;
  float v = -0.34 * X + 0.88 * Y + 0.33 * Z;
  float ww = 0.52 * X - 0.12 * Y + 0.85 * Z;
  vec3 p = vec3(u, v, ww);
  vec3 pw = vec3(X, Y, Z);

  float n_broad = hashNoise(p, 2.8, 401.0);
  float n_med = hashNoise(p, 8.5, 509.0);
  float n_fine = hashNoise(p, 24.0, 617.0);
  float n_grain = hashNoise(pw, 62.0, 733.0);
  float n_micro = hashNoise(p, 115.0, 857.0);

  float base_tone = 0.5 + 0.5 * n_broad;
  float grain_var = 4.2 * n_med + 4.6 * n_fine + 3.8 * n_grain + 2.6 * n_micro;
  // Deep charcoal / near-black basalt (kept dark even under key light)
  vec3 albedo = vec3(
    16.0 + 12.0 * base_tone + grain_var,
    16.0 + 11.0 * base_tone + grain_var * 0.96,
    18.0 + 12.0 * base_tone + grain_var * 0.94
  );

  float warp = hashNoise(p, 5.2, 821.0);
  float ox_zone = clamp(
    0.5 + 0.65 * hashNoise(p + vec3(0.25 * warp, -0.20 * warp, 0.22 * warp), 3.4, 443.0),
    0.0, 1.0
  );
  float seam_field = exp(-pow(abs(n_med + 0.42 * n_fine + 0.18 * warp) / 0.22, 2.0));
  float band_a = 0.5 + 0.5 * sin((2.4 * u + 1.7 * ww + 0.55 * warp) * 6.2831853);
  float band_b = 0.5 + 0.5 * sin((1.1 * v - 2.0 * u + 0.35 * n_med) * 6.2831853 * 1.7);
  float band = pow(clamp(band_a * 0.65 + band_b * 0.45, 0.0, 1.0), 1.35);
  float crevice_bias = clamp((0.92 - ao) * 2.1, 0.0, 1.0);
  float height_bias = clamp(1.05 - (Y + 0.20) / 0.95, 0.22, 1.0);
  float rust_raw =
    0.58 * ox_zone * (0.30 + 0.70 * crevice_bias) * height_bias
    + 0.48 * seam_field * ox_zone * (0.35 + 0.65 * height_bias)
    + 0.22 * abs(n_fine)
    + 0.16 * band * (0.40 + 0.60 * ox_zone);
  float rust_mask = clamp((rust_raw - 0.28) * 2.7, 0.0, 1.0);
  rust_mask = clamp(rust_mask * (0.70 + 0.42 * clamp(0.5 + 0.5 * n_grain, 0.0, 1.0)), 0.0, 0.72);

  float rv = clamp(0.5 + 0.45 * n_med + 0.35 * n_fine + 0.20 * n_grain, 0.0, 1.0);
  // Muted oxidised copper / burnt-umber (not gold / not bright orange)
  vec3 copper_col = vec3(110.0 + 58.0 * rv, 48.0 + 34.0 * rv, 22.0 + 16.0 * rv);
  albedo = mix(albedo, copper_col, rust_mask);

  float deep_crevice = clamp((0.76 - ao) * 3.8, 0.0, 1.0);
  float quartz_pocket = clamp(0.55 + 0.70 * hashNoise(p, 5.2, 661.0), 0.0, 1.0);
  float quartz_grains = clamp(0.45 + 0.65 * n_grain + 0.45 * n_micro, 0.0, 1.0);
  float quartz_mask = clamp((deep_crevice * quartz_pocket * quartz_grains - 0.12) * 2.8, 0.0, 0.92);
  vec3 quartz_col = vec3(202.0 + 26.0 * n_grain, 192.0 + 24.0 * n_grain, 178.0 + 22.0 * n_grain);
  albedo = mix(albedo, quartz_col, quartz_mask);

  float exposed_ridge = clamp((ao - 0.80) * 4.6, 0.0, 1.0) * clamp(0.45 + 0.60 * n_fine, 0.0, 1.0);
  albedo = mix(albedo, vec3(114.0, 110.0, 108.0), 0.42 * exposed_ridge);

  return clamp(albedo, 10.0, 240.0) / 255.0;
}

/** Triplanar (mirrored-repeat) fine detail in [0,1]; 0.5 neutral. */
float detailTri(vec3 w, vec3 n) {
  vec3 a = pow(abs(n), vec3(4.0));
  a /= (a.x + a.y + a.z + 1e-5);
  vec3 p = w * uDetailScale;
  float dx = textureLod(uDetail, p.yz, 1.5).r;
  float dy = textureLod(uDetail, p.xz, 1.5).r;
  float dz = textureLod(uDetail, p.xy, 1.5).r;
  return dx * a.x + dy * a.y + dz * a.z;
}

vec3 shadeStudio(vec3 w, vec3 n, vec3 rd, float tHit) {
  float ao = 0.0;
  for (int i = 0; i < 6; i++) {
    float fi = float(i) + 1.0;
    vec3 dir = normalize(n + 0.55 * vec3(
      hashNoise(w + fi, 3.1, 11.0),
      hashNoise(w + fi, 3.1, 23.0),
      hashNoise(w + fi, 3.1, 37.0)
    ));
    float d = sampleDens(w + dir * (0.035 * fi));
    ao += (d < uIso) ? 1.0 : 0.25;
  }
  ao = clamp(ao / 6.0, 0.2, 1.0);
  ao = mix(ao, clamp(0.45 + 0.55 * n.y, 0.2, 1.0), 0.35);

  float eps = 0.006;
  float h0 = facetedH(w);
  vec3 grad = vec3(
    facetedH(w + vec3(eps, 0.0, 0.0)) - h0,
    facetedH(w + vec3(0.0, eps, 0.0)) - h0,
    facetedH(w + vec3(0.0, 0.0, eps)) - h0
  ) / eps;
  grad -= dot(grad, n) * n;
  bool geoOnly = uGeometryOnly > 0.5;
  // Baked-colour mode (rock 2): the colour already carries the rock's own detail, so skip the
  // procedural bump and use soft neutral studio light instead of the charcoal-tuned dramatic light.
  bool colorMode = (uHasColor > 0.5) && !geoOnly;
  bool pbrMode = colorMode && (uHasNormal > 0.5);
  float detailV = 0.5;
  float roughSample = 0.78;
  if (pbrMode) {
    vec4 nPack = texture(uNormal, worldToTex(w));
    vec3 nTex = nPack.xyz * 2.0 - 1.0;
    float nLen = length(nTex);
    roughSample = clamp(nPack.a, 0.04, 1.0);
    // Keep the hittable 72^3 ISO normal as the lighting base. The 192^3 Tripo
    // normal volume is display detail only, and only when the trilinear sample
    // is long and agrees with the density surface (mixed facets otherwise blotch).
    if (nLen > 0.72) {
      nTex /= nLen;
      float agree = dot(nTex, n);
      if (agree > 0.45) {
        vec3 nDetail = nTex - n * agree;
        n = normalize(n + 0.70 * nDetail);
      }
    }
  } else if (!colorMode) {
    n = normalize(n - 0.028 * grad);
  } else if (uHasDetail > 0.5) {
    float de = 0.0022;
    float d0 = detailTri(w, n);
    vec3 dg = vec3(
      detailTri(w + vec3(de, 0.0, 0.0), n) - d0,
      detailTri(w + vec3(0.0, de, 0.0), n) - d0,
      detailTri(w + vec3(0.0, 0.0, de), n) - d0
    ) / de;
    dg -= dot(dg, n) * n;
    n = normalize(n - uDetailBump * dg);
    detailV = d0;
  }
  vec3 albedo;
  if (geoOnly) {
    albedo = vec3(190.0, 187.0, 182.0) / 255.0;
  } else if (colorMode) {
    albedo = sampleAlbedo(w);
    if (pbrMode && uSharp > 0.001) {
      // Zoomed-out views minify the 192^3 colour volume into a soft wash. Restore
      // local contrast from neighbouring voxels; close-ups stay unsharpened.
      float px = max(length(dFdx(w)), length(dFdy(w)));
      float voxel = length(uSpan) / 192.0;
      float foot = px / max(voxel, 1e-5);
      float sharp = clamp((foot - 0.08) * 1.45, 0.0, 0.85) * uSharp;
      if (sharp > 0.01) {
        float e = voxel * 0.90;
        vec3 blur = (
          sampleAlbedo(w + vec3(e, 0.0, 0.0)) + sampleAlbedo(w - vec3(e, 0.0, 0.0)) +
          sampleAlbedo(w + vec3(0.0, e, 0.0)) + sampleAlbedo(w - vec3(0.0, e, 0.0)) +
          sampleAlbedo(w + vec3(0.0, 0.0, e)) + sampleAlbedo(w - vec3(0.0, 0.0, e))
        ) / 6.0;
        albedo = clamp(albedo + sharp * (albedo - blur), 0.0, 1.0);
      }
    }
    if (!pbrMode) {
      // Legacy polish path: compress the patchy dark stains toward the rock's mean tone.
      float lum = dot(albedo, vec3(0.299, 0.587, 0.114));
      float lumT = uColorMean + (lum - uColorMean) * uColorContrast;
      float ratio = clamp(lumT / max(lum, 1e-3), 0.0, 3.0);
      vec3 grey = vec3(lum);
      albedo = mix(grey, albedo, uColorSat) * ratio;
      albedo *= 1.0 + uDetailAmp * (detailV - 0.5) * 2.0;
    } else if (uColorContrast < 0.999 || uColorSat < 0.999) {
      float lum = dot(albedo, vec3(0.299, 0.587, 0.114));
      float lumT = uColorMean + (lum - uColorMean) * uColorContrast;
      float ratio = clamp(lumT / max(lum, 1e-3), 0.0, 3.0);
      vec3 grey = vec3(lum);
      albedo = mix(grey, albedo, uColorSat) * ratio;
    }
    albedo = clamp(albedo, 0.0, 1.0);
  } else {
    albedo = evalAlbedo(w, n, ao);
  }
  // Struck stone: a tiny dark hole with a hair of pale, warm chipped stone round it. Exactly a no-op
  // where nothing was struck and when the viewer has no dent field (uHasDent = 0).
  // Marks are a list (not one-per-grid-cell), so two nearby hits each keep their own hole forever.
  if (uHasDent > 0.5 && uMarkCount > 0.5) {
    vec3 wt = worldToTex(w) * uGridL - 0.5; // same voxel frame as dents.js addMarkAtWorld
    float dcore = 0.0;
    float drim = 0.0;
    int n = int(uMarkCount + 0.5);
    for (int i = 0; i < 256; i++) {
      if (i >= n) break;
      vec4 mk = texelFetch(uMarkList, ivec2(i, 0), 0);
      float rdm = mk.a;
      if (rdm < 1e-4) continue;
      float dd = length(wt - mk.xyz);
      // Soft cavity + thin chipped rim (stone, not an ink blot).
      dcore = max(dcore, 1.0 - smoothstep(rdm * 0.5, rdm * 1.05, dd));
      drim = max(drim, 1.0 - smoothstep(rdm * 0.8, rdm + 0.32 * rdm + 0.07, dd));
    }
    vec3 fresh = clamp(albedo * 1.28 + vec3(0.05, 0.045, 0.036), 0.0, 1.0);
    albedo = mix(albedo, fresh, 0.52 * drim * (1.0 - dcore));
    albedo *= 1.0 - 0.55 * dcore;
  }

  vec3 keyDir = normalize(vec3(-0.62, 0.72, 0.31));
  vec3 rimDir = normalize(vec3(0.64, 0.66, -0.39));
  vec3 fillDir = normalize(vec3(0.45, 0.25, 0.85));
  // Under-fill so Bottom view is readable (studio lights alone black out the underside).
  vec3 underDir = normalize(vec3(0.15, -0.92, 0.28));
  vec3 viewDir = normalize(-rd);

  float ndotl_key = max(0.0, dot(n, keyDir));
  float ndotl_fill = max(0.0, dot(n, fillDir));
  float ndotl_rim = max(0.0, dot(n, rimDir));
  float ndotl_under = max(0.0, dot(n, underDir));

  vec3 h_key = normalize(keyDir + viewDir);
  vec3 h_rim = normalize(rimDir + viewDir);
  float ndotv = max(0.02, dot(n, viewDir));
  float fresnel = 0.04 + 0.42 * pow(1.0 - ndotv, 3.6);
  float rough = pbrMode ? roughSample : clamp(0.74 + 0.16 * hashNoise(w, 24.0, 617.0), 0.56, 0.94);
  float spec_exp = clamp(2.0 / max(pow(rough, 4.0), 0.07) - 2.0, 5.0, 36.0);
  float spec_key = pow(max(0.0, dot(n, h_key)), spec_exp) * fresnel * (geoOnly ? 0.25 : 1.25);
  float spec_rim = pow(max(0.0, dot(n, h_rim)), spec_exp * 0.75) * fresnel * (geoOnly ? 0.16 : 0.95);

  vec3 keyCol = vec3(1.18, 1.09, 0.96);
  vec3 fillCol = vec3(0.70, 0.76, 0.88);
  vec3 rimCol = vec3(0.96, 0.98, 1.08);
  vec3 ambCol = vec3(0.72, 0.75, 0.82);

  float ao_deep = pow(ao, 1.65);
  vec3 diff;
  vec3 spec;
  vec3 underCol = vec3(0.88, 0.90, 0.96);
  if (geoOnly) {
    diff =
        (0.20 * ambCol) * ao
      + (0.78 * ndotl_key * keyCol) * (0.30 + 0.70 * ao)
      + (0.15 * ndotl_fill * fillCol) * ao
      + (0.16 * ndotl_rim * rimCol) * ao
      + (0.55 * ndotl_under * underCol) * ao;
    spec = (0.08 * spec_key * keyCol);
  } else if (pbrMode) {
    vec3 sAmb = vec3(0.80, 0.81, 0.84);
    vec3 sKey = vec3(1.12, 1.06, 0.98);
    vec3 sFill = vec3(0.76, 0.80, 0.86);
    diff =
        (0.34 * sAmb) * mix(ao_deep, ao, 0.5 * uUnderLift)
      + (0.98 * ndotl_key * sKey) * (0.24 + 0.76 * ao)
      + (0.18 * ndotl_fill * sFill) * ao
      + (0.22 * ndotl_rim * rimCol) * (0.30 + 0.70 * ao)
      + (0.30 * (1.0 + 1.4 * uUnderLift) * ndotl_under * underCol) * (0.50 + 0.50 * ao)
      + (0.06 * uUnderLift * sAmb);
    spec = ((0.08 + 0.12 * (1.0 - roughSample)) * spec_key * keyCol) * (0.24 + 0.76 * ao);
  } else if (colorMode) {
    vec3 sAmb = vec3(0.86, 0.87, 0.90);
    vec3 sKey = vec3(1.06, 1.01, 0.95);
    vec3 sFill = vec3(0.82, 0.85, 0.90);
    diff =
        (0.46 * sAmb) * mix(ao_deep, ao, 0.5 * uUnderLift)
      + (0.78 * ndotl_key * sKey) * (0.30 + 0.70 * ao)
      + (0.22 * ndotl_fill * sFill) * ao
      + (0.20 * ndotl_rim * rimCol) * (0.35 + 0.65 * ao)
      + (0.34 * (1.0 + 1.6 * uUnderLift) * ndotl_under * underCol) * (0.55 + 0.45 * ao)
      + (0.10 * uUnderLift * sAmb);
    spec = (0.05 * spec_key * keyCol) * (0.28 + 0.72 * ao);
  } else {
    diff =
        (0.18 * ambCol) * ao_deep
      + (1.65 * ndotl_key * keyCol) * (0.18 + 0.82 * ao)
      + (0.22 * ndotl_fill * fillCol) * ao_deep
      + (0.62 * ndotl_rim * rimCol) * (0.35 + 0.65 * ao)
      + (0.85 * ndotl_under * underCol) * (0.40 + 0.60 * ao_deep);
    spec =
      (0.40 * spec_key * keyCol + 0.32 * spec_rim * rimCol) * (0.28 + 0.72 * ao);
  }

  vec3 rgb = albedo * diff + spec;
  float depthCue = pbrMode ? 1.0 : (1.05 - 0.10 * clamp(tHit / 4.0, 0.0, 1.0));
  rgb *= depthCue;

  // ACES-ish tonemap (matches research renderer intent)
  rgb = clamp(rgb, 0.0, 4.5);
  rgb = (rgb * (2.51 * rgb + 0.03)) / (rgb * (2.43 * rgb + 0.59) + 0.14);
  rgb = pow(clamp(rgb, 0.0, 1.0), vec3(1.06));
  return rgb;
}

vec3 studioBg(vec2 uv) {
  vec2 p = uv * 2.0 - 1.0;
  p.x *= uResolution.x / max(uResolution.y, 1.0);
  float r2 = dot(p, p);
  float vig = clamp(1.0 - 0.42 * r2, 0.45, 1.0);
  // Dark neutral geological studio
  vec3 base = vec3(18.0, 18.0, 20.0) / 255.0;
  vec3 c = base * vig;
  float floor_m = smoothstep(-0.05, -0.90, p.y);
  c = mix(c, vec3(28.0, 26.0, 24.0) / 255.0, 0.35 * floor_m);
  return c;
}

void main() {
  vec2 uv = gl_FragCoord.xy / uResolution;
  vec3 ro = uCamPos;
  vec3 rd = normalize(vWorldPos - uCamPos);

  vec3 bmin = uOrigin;
  vec3 bmax = uOrigin + uSpan;
  float tEnter;
  float tExit;
  if (!hitAabb(ro, rd, bmin, bmax, tEnter, tExit)) {
    gl_FragColor = vec4(studioBg(uv), 1.0);
    return;
  }
  tEnter = max(tEnter, 0.0);

  float t = tEnter;
  float dt = length(uSpan) / 320.0;
  float prev = sampleDens(ro + rd * t);
  bool hit = false;
  float tHit = t;
  float maxD = prev;   // highest density seen along the ray (silhouette coverage)
  float tMax = t;
  for (int i = 0; i < 480; i++) {
    t += dt;
    if (t > tExit) break;
    float d = sampleDens(ro + rd * t);
    if (d > maxD) { maxD = d; tMax = t; }
    if (prev < uIso && d >= uIso) {
      float a = t - dt;
      float b = t;
      for (int k = 0; k < 12; k++) {
        float m = 0.5 * (a + b);
        if (sampleDens(ro + rd * m) >= uIso) b = m; else a = m;
      }
      tHit = b;
      hit = true;
      break;
    }
    prev = d;
  }

  vec3 bg = studioBg(uv);
  // World size of one pixel at the volume (derivatives of the box-surface position).
  float px = max(length(dFdx(vWorldPos)), length(dFdy(vWorldPos)));
  bool aa = uEdgeAA > 0.0 && !(uGeometryOnly > 0.5);

  if (!hit) {
    // Silhouette coverage: how far outside the iso-surface the ray's closest approach is,
    // in pixels. Half-plane coverage cov = 0.5 - dist/px, so edge pixels blend smoothly.
    if (aa && maxD > 1e-3) {
      vec3 pm = ro + rd * tMax;
      vec3 gm = densGrad(pm);
      float gl = length(gm);
      if (gl > 1e-4) {
        float dist = (uIso - maxD) / gl;                 // world distance outside the surface
        float cov = clamp(0.5 - dist / (px * 1.15), 0.0, 1.0) * uEdgeAA;
        if (cov > 0.004) {
          vec3 colE = shadeStudio(pm, normalize(-gm), rd, tMax);
          gl_FragColor = vec4(mix(bg, colE, 0.99 * cov), 1.0);
          return;
        }
      }
    }
    gl_FragColor = vec4(bg, 1.0);
    return;
  }

  vec3 pos = ro + rd * tHit;
  vec3 g = densGrad(pos);
  vec3 n = normalize(-g);
  if (length(g) < 1e-6) n = normalize(-rd);

  float cov = 1.0;
  if (aa) {
    // Grazing hits: keep marching a few steps; if the ray barely enters the rock the pixel is
    // only partly covered (inside half of the same half-plane model).
    float mD = uIso;
    float tt = tHit;
    for (int k = 0; k < 6; k++) {
      tt += dt;
      mD = max(mD, sampleDens(ro + rd * tt));
    }
    float gl = max(length(g), 1e-4);
    float depth = (mD - uIso) / gl;                       // world penetration depth
    cov = clamp(0.5 + depth / (px * 1.15), 0.0, 1.0);
    cov = mix(1.0, cov, uEdgeAA);
  }

  vec3 col = shadeStudio(pos, n, rd, tHit);
  gl_FragColor = vec4(mix(bg, col, 0.99 * cov), 1.0);
}
`;

export const BG_FRAG = /* glsl */ `
precision highp float;
uniform vec2 uResolution;
void main() {
  vec2 uv = gl_FragCoord.xy / uResolution;
  vec2 p = uv * 2.0 - 1.0;
  p.x *= uResolution.x / max(uResolution.y, 1.0);
  float r2 = dot(p, p);
  float vig = clamp(1.0 - 0.42 * r2, 0.45, 1.0);
  vec3 base = vec3(18.0, 18.0, 20.0) / 255.0 * vig;
  float floor_m = smoothstep(-0.05, -0.90, p.y);
  base = mix(base, vec3(28.0, 26.0, 24.0) / 255.0, 0.35 * floor_m);
  gl_FragColor = vec4(base, 1.0);
}
`;
