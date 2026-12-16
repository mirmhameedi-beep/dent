# modeling/_history

Superseded modeling work, kept for provenance. Nothing here is read by the site,
the backend, the tests, CI or the deploy (`modeling/` is excluded from the image).

Moved here (rename-only commit, history preserved; use `git log --follow <path>`):

| Folder | What it was |
| --- | --- |
| `v2_review`, `v2_1_review` ... `v2_5_review`, `v2_3_audit`, `v2_build` | Blender-built rock rounds V2 to V2.5 (renders, audits, reports) |
| `v3_review`, `v4_review`, `review_renders` | V3 / V4 review rounds and renders |
| `exports/` | Visual GLB exports of V2 rounds |
| `root_scripts/` | The Blender build/refine/audit scripts that lived at `modeling/` root |
| `review_web/` | Old browser review screenshots (formerly `web-preview/review/`) |
| `blender_verify/` | Blender smoke-test scripts (hard-coded local paths; dead) |

Still live and deliberately NOT here:

- `../current_rock/` - rock 2 source GLB (named by the frozen asset manifest), renders, site-preview tools.
- `../image_to_3d_pilot/` - Tripo pilot, including `bake_72/` (the rock 2 bake) and `candidates/tripo/raw_v2/`
  (named by the archived v2 manifests).
- `../IMAGE_TO_3D_WORKFLOW_ASSESSMENT.md` - referenced by `image_to_3d_pilot/PILOT_PLAN.md`.

Ignored scratch (for example `review/_chrome_profile`, `*.blend`) was left where it was.
