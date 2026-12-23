#include <metal_stdlib>
using namespace metal;

// Option A density raymarch + studio material, ported from web-preview/static/js/shaders.js.
// Authentic ISO=120 isosurface. Display scars, colour, and Tripo normals do not mutate density.
// PBR normals/roughness are shading only; hit surface remains the 72^3 density ISO.

struct RockUniforms {
    float4 origin;
    float4 span;
    float4 camPos;
    float4 camRight;
    float4 camUp;
    float4 camForward;
    float4 resolution; // xy = pixels, z = tanHalfFov, w = aspect
    float iso;
    float gridL;
    float markCount;
    float hasColor;
    float hasDetail;
    float hasDent;
    float colorGamma;
    float colorGain;
    float normEps;
    float edgeAA;
    float colorContrast;
    float colorMean;
    float colorSat;
    float underLift;
    float detailAmp;
    float detailBump;
    float detailScale;
    float geometryOnly;
    float hasNormal;
    float sharp;
};

struct VertexOut {
    float4 position [[position]];
    float2 uv;
};

vertex VertexOut rock_vertex(uint vid [[vertex_id]]) {
    float2 pos[3] = { float2(-1.0, -1.0), float2(3.0, -1.0), float2(-1.0, 3.0) };
    VertexOut vo;
    vo.position = float4(pos[vid], 0.0, 1.0);
    vo.uv = pos[vid] * 0.5 + 0.5;
    return vo;
}

constant sampler linearClamp(coord::normalized, filter::linear, address::clamp_to_edge);
// mip_filter must be stated: Metal defaults to mip_filter::none, which pins `level(1.5)` to
// mip 0. The website samples this map with LinearMipmapLinearFilter.
constant sampler linearMirror(coord::normalized, filter::linear, mip_filter::linear, address::mirrored_repeat);

// Density is r32Float. A12-A16 GPUs cannot filter 32-bit float textures, so the renderer
// builds this pipeline with true whenever MTLDevice.supports32BitFloatFiltering is false.
constant bool kManualTrilinear [[function_constant(0)]];

float latticeHash(float3 c, float seed) {
    float v = dot(c, float3(374761.393, 668265.263, 2147483.647)) + seed * 1597334.677;
    v = fract(sin(v) * 43758.5453);
    return v * 2.0 - 1.0;
}

float hashNoise(float3 p, float freq, float seed) {
    float3 xs = p * freq + float3(seed * 13.7, seed * 29.3, seed * 47.1);
    float3 i = floor(xs);
    float3 f = fract(xs);
    float3 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);

    float c000 = latticeHash(i + float3(0.0, 0.0, 0.0), seed);
    float c100 = latticeHash(i + float3(1.0, 0.0, 0.0), seed);
    float c010 = latticeHash(i + float3(0.0, 1.0, 0.0), seed);
    float c110 = latticeHash(i + float3(1.0, 1.0, 0.0), seed);
    float c001 = latticeHash(i + float3(0.0, 0.0, 1.0), seed);
    float c101 = latticeHash(i + float3(1.0, 0.0, 1.0), seed);
    float c011 = latticeHash(i + float3(0.0, 1.0, 1.0), seed);
    float c111 = latticeHash(i + float3(1.0, 1.0, 1.0), seed);

    float c00 = mix(c000, c100, u.x);
    float c10 = mix(c010, c110, u.x);
    float c01 = mix(c001, c101, u.x);
    float c11 = mix(c011, c111, u.x);
    float c0 = mix(c00, c10, u.y);
    float c1 = mix(c01, c11, u.y);
    return mix(c0, c1, u.z);
}

float3 worldToTex(float3 w, constant RockUniforms &u) {
    return (w - u.origin.xyz) / u.span.xyz;
}

float3 sampleAlbedo(float3 w, texture3d<float> colorVol, constant RockUniforms &u) {
    return pow(colorVol.sample(linearClamp, worldToTex(w, u)).rgb, float3(u.colorGamma)) * u.colorGain;
}

// Exact trilinear from eight unfiltered reads. Same convention as the linear sampler: voxel i
// is centred at (i + 0.5) / L, and neighbours past the edge clamp to the edge voxel.
float densityTrilinear(float3 t, texture3d<float> density) {
    int3 last = int3(density.get_width(), density.get_height(), density.get_depth()) - 1;
    float3 p = t * float3(last + 1) - 0.5;
    float3 cell = floor(p);
    float3 f = p - cell;
    uint3 a = uint3(clamp(int3(cell), int3(0), last));
    uint3 b = uint3(clamp(int3(cell) + 1, int3(0), last));
    float c00 = mix(density.read(uint3(a.x, a.y, a.z)).r, density.read(uint3(b.x, a.y, a.z)).r, f.x);
    float c10 = mix(density.read(uint3(a.x, b.y, a.z)).r, density.read(uint3(b.x, b.y, a.z)).r, f.x);
    float c01 = mix(density.read(uint3(a.x, a.y, b.z)).r, density.read(uint3(b.x, a.y, b.z)).r, f.x);
    float c11 = mix(density.read(uint3(a.x, b.y, b.z)).r, density.read(uint3(b.x, b.y, b.z)).r, f.x);
    return mix(mix(c00, c10, f.y), mix(c01, c11, f.y), f.z);
}

// The only density read in this file: march, refinement, normal, AO, and edge coverage all use it.
float sampleDens(float3 w, texture3d<float> density, constant RockUniforms &u) {
    float3 t = worldToTex(w, u);
    if (any(t < float3(0.0)) || any(t > float3(1.0))) return 0.0;
    if (kManualTrilinear) return densityTrilinear(t, density);
    return density.sample(linearClamp, t).r;
}

float3 densGrad(float3 w, texture3d<float> density, constant RockUniforms &u) {
    float e = length(u.span.xyz) * u.normEps;
    return float3(
        sampleDens(w + float3(e, 0.0, 0.0), density, u) - sampleDens(w - float3(e, 0.0, 0.0), density, u),
        sampleDens(w + float3(0.0, e, 0.0), density, u) - sampleDens(w - float3(0.0, e, 0.0), density, u),
        sampleDens(w + float3(0.0, 0.0, e), density, u) - sampleDens(w - float3(0.0, 0.0, e), density, u)
    ) / (2.0 * e);
}

bool hitAabb(float3 ro, float3 rd, float3 bmin, float3 bmax, thread float &t0, thread float &t1) {
    float3 inv = 1.0 / rd;
    float3 tmin = (bmin - ro) * inv;
    float3 tmax = (bmax - ro) * inv;
    float3 t1v = min(tmin, tmax);
    float3 t2v = max(tmin, tmax);
    t0 = max(max(t1v.x, t1v.y), t1v.z);
    t1 = min(min(t2v.x, t2v.y), t2v.z);
    return t1 >= max(t0, 0.0);
}

struct RockMarch {
    bool hit;
    float tHit;
    float maxD;
    float tMax;
};

RockMarch marchIso(float3 ro, float3 rd, float tEnter, float tExit, texture3d<float> density, constant RockUniforms &u) {
    float t = tEnter;
    float dt = length(u.span.xyz) / 320.0;
    float prev = sampleDens(ro + rd * t, density, u);
    RockMarch m;
    m.hit = false;
    m.tHit = t;
    m.maxD = prev;
    m.tMax = t;
    for (int i = 0; i < 480; i++) {
        t += dt;
        if (t > tExit) break;
        float d = sampleDens(ro + rd * t, density, u);
        if (d > m.maxD) { m.maxD = d; m.tMax = t; }
        if (prev < u.iso && d >= u.iso) {
            float a = t - dt;
            float b = t;
            for (int k = 0; k < 12; k++) {
                float mid = 0.5 * (a + b);
                if (sampleDens(ro + rd * mid, density, u) >= u.iso) b = mid; else a = mid;
            }
            m.tHit = b;
            m.hit = true;
            break;
        }
        prev = d;
    }
    return m;
}

// World size of one pixel where the ray leaves the volume box. The website takes this from
// dFdx/dFdy of the box back-face position. Deriving it from the surface hit instead jumps at
// every depth discontinuity and smears background into silhouettes and interior ridges.
float exitFacePixel(float3 ro, float3 dir, float3 stepX, float3 stepY, float3 bmin, float3 bmax) {
    float3 faces = select(bmin, bmax, dir > float3(0.0));
    float3 t = (faces - ro) / dir;
    int axis = t.x <= t.y ? (t.x <= t.z ? 0 : 2) : (t.y <= t.z ? 1 : 2);
    float reach = faces[axis] - ro[axis];
    float3 p = dir * (reach / dir[axis]);
    float3 dx = dir + stepX;
    float3 dy = dir + stepY;
    return max(length(dx * (reach / dx[axis]) - p), length(dy * (reach / dy[axis]) - p));
}

float facetedH(float3 q) {
    float r1 = 1.0 - abs(hashNoise(q, 14.0, 941.0));
    float r2 = 1.0 - abs(hashNoise(q, 34.0, 977.0));
    float r3 = hashNoise(q, 78.0, 997.0);
    return 0.55 * r1 + 0.30 * r2 + 0.15 * r3;
}

float3 evalAlbedo(float3 w, float3 n, float ao) {
    float X = w.x;
    float Y = w.y;
    float Z = w.z;
    float uu = 0.78 * X + 0.44 * Y - 0.44 * Z;
    float vv = -0.34 * X + 0.88 * Y + 0.33 * Z;
    float ww = 0.52 * X - 0.12 * Y + 0.85 * Z;
    float3 p = float3(uu, vv, ww);
    float3 pw = float3(X, Y, Z);

    float n_broad = hashNoise(p, 2.8, 401.0);
    float n_med = hashNoise(p, 8.5, 509.0);
    float n_fine = hashNoise(p, 24.0, 617.0);
    float n_grain = hashNoise(pw, 62.0, 733.0);
    float n_micro = hashNoise(p, 115.0, 857.0);

    float base_tone = 0.5 + 0.5 * n_broad;
    float grain_var = 4.2 * n_med + 4.6 * n_fine + 3.8 * n_grain + 2.6 * n_micro;
    float3 albedo = float3(
        16.0 + 12.0 * base_tone + grain_var,
        16.0 + 11.0 * base_tone + grain_var * 0.96,
        18.0 + 12.0 * base_tone + grain_var * 0.94
    );

    float warp = hashNoise(p, 5.2, 821.0);
    float ox_zone = clamp(
        0.5 + 0.65 * hashNoise(p + float3(0.25 * warp, -0.20 * warp, 0.22 * warp), 3.4, 443.0),
        0.0, 1.0
    );
    float seam_field = exp(-pow(abs(n_med + 0.42 * n_fine + 0.18 * warp) / 0.22, 2.0));
    float band_a = 0.5 + 0.5 * sin((2.4 * uu + 1.7 * ww + 0.55 * warp) * 6.2831853);
    float band_b = 0.5 + 0.5 * sin((1.1 * vv - 2.0 * uu + 0.35 * n_med) * 6.2831853 * 1.7);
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
    float3 copper_col = float3(110.0 + 58.0 * rv, 48.0 + 34.0 * rv, 22.0 + 16.0 * rv);
    albedo = mix(albedo, copper_col, rust_mask);

    float deep_crevice = clamp((0.76 - ao) * 3.8, 0.0, 1.0);
    float quartz_pocket = clamp(0.55 + 0.70 * hashNoise(p, 5.2, 661.0), 0.0, 1.0);
    float quartz_grains = clamp(0.45 + 0.65 * n_grain + 0.45 * n_micro, 0.0, 1.0);
    float quartz_mask = clamp((deep_crevice * quartz_pocket * quartz_grains - 0.12) * 2.8, 0.0, 0.92);
    float3 quartz_col = float3(202.0 + 26.0 * n_grain, 192.0 + 24.0 * n_grain, 178.0 + 22.0 * n_grain);
    albedo = mix(albedo, quartz_col, quartz_mask);

    float exposed_ridge = clamp((ao - 0.80) * 4.6, 0.0, 1.0) * clamp(0.45 + 0.60 * n_fine, 0.0, 1.0);
    albedo = mix(albedo, float3(114.0, 110.0, 108.0), 0.42 * exposed_ridge);

    return clamp(albedo, 10.0, 240.0) / 255.0;
}

float detailTri(float3 w, float3 n, texture2d<float> detail, constant RockUniforms &u) {
    float3 a = pow(abs(n), float3(4.0));
    a /= (a.x + a.y + a.z + 1e-5);
    float3 p = w * u.detailScale;
    float dx = detail.sample(linearMirror, p.yz, level(1.5)).r;
    float dy = detail.sample(linearMirror, p.xz, level(1.5)).r;
    float dz = detail.sample(linearMirror, p.xy, level(1.5)).r;
    return dx * a.x + dy * a.y + dz * a.z;
}

float3 shadeStudio(
    float3 w,
    float3 n,
    float3 rd,
    float tHit,
    texture3d<float> density,
    texture3d<float> colorVol,
    texture3d<float> normalVol,
    texture2d<float> detail,
    texture2d<float> marks,
    constant RockUniforms &u
) {
    float ao = 0.0;
    for (int i = 0; i < 6; i++) {
        float fi = float(i) + 1.0;
        float3 dir = normalize(n + 0.55 * float3(
            hashNoise(w + fi, 3.1, 11.0),
            hashNoise(w + fi, 3.1, 23.0),
            hashNoise(w + fi, 3.1, 37.0)
        ));
        float d = sampleDens(w + dir * (0.035 * fi), density, u);
        ao += (d < u.iso) ? 1.0 : 0.25;
    }
    ao = clamp(ao / 6.0, 0.2, 1.0);
    ao = mix(ao, clamp(0.45 + 0.55 * n.y, 0.2, 1.0), 0.35);

    float eps = 0.006;
    float h0 = facetedH(w);
    float3 grad = float3(
        facetedH(w + float3(eps, 0.0, 0.0)) - h0,
        facetedH(w + float3(0.0, eps, 0.0)) - h0,
        facetedH(w + float3(0.0, 0.0, eps)) - h0
    ) / eps;
    grad -= dot(grad, n) * n;
    bool geoOnly = u.geometryOnly > 0.5;
    bool colorMode = (u.hasColor > 0.5) && !geoOnly;
    bool pbrMode = colorMode && (u.hasNormal > 0.5);
    float detailV = 0.5;
    float roughSample = 0.78;
    if (pbrMode) {
        float4 nPack = normalVol.sample(linearClamp, worldToTex(w, u));
        float3 nTex = nPack.xyz * 2.0 - 1.0;
        float nLen = length(nTex);
        roughSample = clamp(nPack.a, 0.04, 1.0);
        // Keep the hittable 72^3 ISO normal as the lighting base. The 192^3 Tripo
        // normal volume is display detail only, and only when the trilinear sample
        // is long and agrees with the density surface (mixed facets otherwise blotch).
        if (nLen > 0.72) {
            nTex /= nLen;
            float agree = dot(nTex, n);
            if (agree > 0.45) {
                float3 nDetail = nTex - n * agree;
                n = normalize(n + 0.70 * nDetail);
            }
        }
    } else if (!colorMode) {
        n = normalize(n - 0.028 * grad);
    } else if (u.hasDetail > 0.5) {
        float de = 0.0022;
        float d0 = detailTri(w, n, detail, u);
        float3 dg = float3(
            detailTri(w + float3(de, 0.0, 0.0), n, detail, u) - d0,
            detailTri(w + float3(0.0, de, 0.0), n, detail, u) - d0,
            detailTri(w + float3(0.0, 0.0, de), n, detail, u) - d0
        ) / de;
        dg -= dot(dg, n) * n;
        n = normalize(n - u.detailBump * dg);
        detailV = d0;
    }
    float3 albedo;
    if (geoOnly) {
        albedo = float3(190.0, 187.0, 182.0) / 255.0;
    } else if (colorMode) {
        albedo = sampleAlbedo(w, colorVol, u);
        if (pbrMode && u.sharp > 0.001) {
            // Zoomed-out views minify the 192^3 colour volume into a soft wash. Restore
            // local contrast from neighbouring voxels; close-ups stay unsharpened.
            float px = max(length(dfdx(w)), length(dfdy(w)));
            float voxel = length(u.span.xyz) / 192.0;
            float foot = px / max(voxel, 1e-5);
            float sharpAmt = clamp((foot - 0.08) * 1.45, 0.0, 0.85) * u.sharp;
            if (sharpAmt > 0.01) {
                float e = voxel * 0.90;
                float3 blur = (
                    sampleAlbedo(w + float3(e, 0.0, 0.0), colorVol, u) + sampleAlbedo(w - float3(e, 0.0, 0.0), colorVol, u) +
                    sampleAlbedo(w + float3(0.0, e, 0.0), colorVol, u) + sampleAlbedo(w - float3(0.0, e, 0.0), colorVol, u) +
                    sampleAlbedo(w + float3(0.0, 0.0, e), colorVol, u) + sampleAlbedo(w - float3(0.0, 0.0, e), colorVol, u)
                ) / 6.0;
                albedo = clamp(albedo + sharpAmt * (albedo - blur), 0.0, 1.0);
            }
        }
        if (!pbrMode) {
            float lum = dot(albedo, float3(0.299, 0.587, 0.114));
            float lumT = u.colorMean + (lum - u.colorMean) * u.colorContrast;
            float ratio = clamp(lumT / max(lum, 1e-3), 0.0, 3.0);
            float3 grey = float3(lum);
            albedo = mix(grey, albedo, u.colorSat) * ratio;
            albedo *= 1.0 + u.detailAmp * (detailV - 0.5) * 2.0;
        } else if (u.colorContrast < 0.999 || u.colorSat < 0.999) {
            float lum = dot(albedo, float3(0.299, 0.587, 0.114));
            float lumT = u.colorMean + (lum - u.colorMean) * u.colorContrast;
            float ratio = clamp(lumT / max(lum, 1e-3), 0.0, 3.0);
            float3 grey = float3(lum);
            albedo = mix(grey, albedo, u.colorSat) * ratio;
        }
        albedo = clamp(albedo, 0.0, 1.0);
    } else {
        albedo = evalAlbedo(w, n, ao);
    }

    if (u.hasDent > 0.5 && u.markCount > 0.5) {
        float3 wt = worldToTex(w, u) * u.gridL - 0.5;
        float dcore = 0.0;
        float drim = 0.0;
        int nMarks = int(u.markCount + 0.5);
        for (int i = 0; i < 256; i++) {
            if (i >= nMarks) break;
            float4 mk = marks.read(uint2(i, 0));
            float rdm = mk.a;
            if (rdm < 1e-4) continue;
            float dd = length(wt - mk.xyz);
            dcore = max(dcore, 1.0 - smoothstep(rdm * 0.5, rdm * 1.05, dd));
            drim = max(drim, 1.0 - smoothstep(rdm * 0.8, rdm + 0.32 * rdm + 0.07, dd));
        }
        float3 fresh = clamp(albedo * 1.28 + float3(0.05, 0.045, 0.036), 0.0, 1.0);
        albedo = mix(albedo, fresh, 0.52 * drim * (1.0 - dcore));
        albedo *= 1.0 - 0.55 * dcore;
    }

    float3 keyDir = normalize(float3(-0.62, 0.72, 0.31));
    float3 rimDir = normalize(float3(0.64, 0.66, -0.39));
    float3 fillDir = normalize(float3(0.45, 0.25, 0.85));
    float3 underDir = normalize(float3(0.15, -0.92, 0.28));
    float3 viewDir = normalize(-rd);

    float ndotl_key = max(0.0, dot(n, keyDir));
    float ndotl_fill = max(0.0, dot(n, fillDir));
    float ndotl_rim = max(0.0, dot(n, rimDir));
    float ndotl_under = max(0.0, dot(n, underDir));

    float3 h_key = normalize(keyDir + viewDir);
    float3 h_rim = normalize(rimDir + viewDir);
    float ndotv = max(0.02, dot(n, viewDir));
    float fresnel = 0.04 + 0.42 * pow(1.0 - ndotv, 3.6);
    float rough = pbrMode ? roughSample : clamp(0.74 + 0.16 * hashNoise(w, 24.0, 617.0), 0.56, 0.94);
    float spec_exp = clamp(2.0 / max(pow(rough, 4.0), 0.07) - 2.0, 5.0, 36.0);
    float spec_key = pow(max(0.0, dot(n, h_key)), spec_exp) * fresnel * (geoOnly ? 0.25 : 1.25);
    float spec_rim = pow(max(0.0, dot(n, h_rim)), spec_exp * 0.75) * fresnel * (geoOnly ? 0.16 : 0.95);

    float3 keyCol = float3(1.18, 1.09, 0.96);
    float3 fillCol = float3(0.70, 0.76, 0.88);
    float3 rimCol = float3(0.96, 0.98, 1.08);
    float3 ambCol = float3(0.72, 0.75, 0.82);

    float ao_deep = pow(ao, 1.65);
    float3 diff;
    float3 spec;
    float3 underCol = float3(0.88, 0.90, 0.96);
    if (geoOnly) {
        diff =
            (0.20 * ambCol) * ao
            + (0.78 * ndotl_key * keyCol) * (0.30 + 0.70 * ao)
            + (0.15 * ndotl_fill * fillCol) * ao
            + (0.16 * ndotl_rim * rimCol) * ao
            + (0.55 * ndotl_under * underCol) * ao;
        spec = (0.08 * spec_key * keyCol);
    } else if (pbrMode) {
        float3 sAmb = float3(0.80, 0.81, 0.84);
        float3 sKey = float3(1.12, 1.06, 0.98);
        float3 sFill = float3(0.76, 0.80, 0.86);
        diff =
            (0.34 * sAmb) * mix(ao_deep, ao, 0.5 * u.underLift)
            + (0.98 * ndotl_key * sKey) * (0.24 + 0.76 * ao)
            + (0.18 * ndotl_fill * sFill) * ao
            + (0.22 * ndotl_rim * rimCol) * (0.30 + 0.70 * ao)
            + (0.30 * (1.0 + 1.4 * u.underLift) * ndotl_under * underCol) * (0.50 + 0.50 * ao)
            + (0.06 * u.underLift * sAmb);
        spec = ((0.08 + 0.12 * (1.0 - roughSample)) * spec_key * keyCol) * (0.24 + 0.76 * ao);
    } else if (colorMode) {
        float3 sAmb = float3(0.86, 0.87, 0.90);
        float3 sKey = float3(1.06, 1.01, 0.95);
        float3 sFill = float3(0.82, 0.85, 0.90);
        diff =
            (0.46 * sAmb) * mix(ao_deep, ao, 0.5 * u.underLift)
            + (0.78 * ndotl_key * sKey) * (0.30 + 0.70 * ao)
            + (0.22 * ndotl_fill * sFill) * ao
            + (0.20 * ndotl_rim * rimCol) * (0.35 + 0.65 * ao)
            + (0.34 * (1.0 + 1.6 * u.underLift) * ndotl_under * underCol) * (0.55 + 0.45 * ao)
            + (0.10 * u.underLift * sAmb);
        spec = (0.05 * spec_key * keyCol) * (0.28 + 0.72 * ao);
    } else {
        diff =
            (0.18 * ambCol) * ao_deep
            + (1.65 * ndotl_key * keyCol) * (0.18 + 0.82 * ao)
            + (0.22 * ndotl_fill * fillCol) * ao_deep
            + (0.62 * ndotl_rim * rimCol) * (0.35 + 0.65 * ao)
            + (0.85 * ndotl_under * underCol) * (0.40 + 0.60 * ao_deep);
        spec = (0.40 * spec_key * keyCol + 0.32 * spec_rim * rimCol) * (0.28 + 0.72 * ao);
    }

    float3 rgb = albedo * diff + spec;
    float depthCue = pbrMode ? 1.0 : (1.05 - 0.10 * clamp(tHit / 4.0, 0.0, 1.0));
    rgb *= depthCue;

    rgb = clamp(rgb, 0.0, 4.5);
    rgb = (rgb * (2.51 * rgb + 0.03)) / (rgb * (2.43 * rgb + 0.59) + 0.14);
    rgb = pow(clamp(rgb, 0.0, 1.0), float3(1.06));
    return rgb;
}

// uv has its origin at the bottom left, like gl_FragCoord on the website.
float3 studioBg(float2 uv, constant RockUniforms &u) {
    float2 p = uv * 2.0 - 1.0;
    p.x *= u.resolution.x / max(u.resolution.y, 1.0);
    float r2 = dot(p, p);
    float vig = clamp(1.0 - 0.42 * r2, 0.45, 1.0);
    float3 base = float3(18.0, 18.0, 20.0) / 255.0;
    float3 c = base * vig;
    float floor_m = 1.0 - smoothstep(-0.90, -0.05, p.y);
    c = mix(c, float3(28.0, 26.0, 24.0) / 255.0, 0.35 * floor_m);
    return c;
}

fragment float4 rock_fragment(
    VertexOut vin [[stage_in]],
    constant RockUniforms &u [[buffer(0)]],
    texture3d<float> density [[texture(0)]],
    texture3d<float> colorVol [[texture(1)]],
    texture2d<float> detail [[texture(2)]],
    texture2d<float> marks [[texture(3)]],
    texture3d<float> normalVol [[texture(4)]]
) {
    // Metal pixel coordinates start at the top left.
    float2 fragUv = vin.position.xy / max(u.resolution.xy, float2(1.0));
    fragUv.y = 1.0 - fragUv.y;
    float2 ndc = fragUv * 2.0 - 1.0;
    float tanHalf = u.resolution.z;
    float aspect = u.resolution.w;
    float3 ro = u.camPos.xyz;
    float3 dir = u.camForward.xyz
        + ndc.x * aspect * tanHalf * u.camRight.xyz
        + ndc.y * tanHalf * u.camUp.xyz;
    float3 rd = normalize(dir);

    float3 bmin = u.origin.xyz;
    float3 bmax = u.origin.xyz + u.span.xyz;
    float tEnter;
    float tExit;
    float3 bg = studioBg(fragUv, u);
    if (!hitAabb(ro, rd, bmin, bmax, tEnter, tExit)) {
        return float4(bg, 1.0);
    }
    tEnter = max(tEnter, 0.0);

    RockMarch m = marchIso(ro, rd, tEnter, tExit, density, u);
    bool hit = m.hit;
    float tHit = m.tHit;
    float maxD = m.maxD;
    float tMax = m.tMax;
    float dt = length(u.span.xyz) / 320.0;

    float3 pixelX = u.camRight.xyz * (2.0 * aspect * tanHalf / max(u.resolution.x, 1.0));
    float3 pixelY = u.camUp.xyz * (2.0 * tanHalf / max(u.resolution.y, 1.0));
    float px = exitFacePixel(ro, dir, pixelX, pixelY, bmin, bmax);
    bool aa = u.edgeAA > 0.0 && !(u.geometryOnly > 0.5);

    if (!hit) {
        if (aa && maxD > 1e-3) {
            float3 pm = ro + rd * tMax;
            float3 gm = densGrad(pm, density, u);
            float gl = length(gm);
            if (gl > 1e-4) {
                float dist = (u.iso - maxD) / gl;
                float cov = clamp(0.5 - dist / (px * 1.15), 0.0, 1.0) * u.edgeAA;
                if (cov > 0.004) {
                    float3 colE = shadeStudio(pm, normalize(-gm), rd, tMax, density, colorVol, normalVol, detail, marks, u);
                    return float4(mix(bg, colE, 0.99 * cov), 1.0);
                }
            }
        }
        return float4(bg, 1.0);
    }

    float3 pos = ro + rd * tHit;
    float3 g = densGrad(pos, density, u);
    float3 n = normalize(-g);
    if (length(g) < 1e-6) n = normalize(-rd);

    float cov = 1.0;
    if (aa) {
        float mD = u.iso;
        float tt = tHit;
        for (int k = 0; k < 6; k++) {
            tt += dt;
            mD = max(mD, sampleDens(ro + rd * tt, density, u));
        }
        float gl = max(length(g), 1e-4);
        float depth = (mD - u.iso) / gl;
        cov = clamp(0.5 + depth / (px * 1.15), 0.0, 1.0);
        cov = mix(1.0, cov, u.edgeAA);
    }

    float3 col = shadeStudio(pos, n, rd, tHit, density, colorVol, normalVol, detail, marks, u);
    return float4(mix(bg, col, 0.99 * cov), 1.0);
}

struct RockProbeRay {
    float4 origin;
    float4 direction;
};

// Numeric readback of the drawn surface for tests: same march and density read as the fragment.
// out = (hit, distance along the ray, density at the ray origin, 0).
kernel void rock_probe(
    device const RockProbeRay *rays [[buffer(0)]],
    device float4 *out [[buffer(1)]],
    constant RockUniforms &u [[buffer(2)]],
    texture3d<float> density [[texture(0)]],
    uint id [[thread_position_in_grid]]
) {
    float3 ro = rays[id].origin.xyz;
    float3 rd = rays[id].direction.xyz;
    float atOrigin = sampleDens(ro, density, u);
    float tEnter;
    float tExit;
    if (!hitAabb(ro, rd, u.origin.xyz, u.origin.xyz + u.span.xyz, tEnter, tExit)) {
        out[id] = float4(0.0, 0.0, atOrigin, 0.0);
        return;
    }
    RockMarch m = marchIso(ro, rd, max(tEnter, 0.0), tExit, density, u);
    out[id] = float4(m.hit ? 1.0 : 0.0, m.tHit, atOrigin, 0.0);
}
