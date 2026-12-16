# Physical Rock Preview — Visual Review Pack

## Local inspection (do not deploy until approved)

- Material: `http://127.0.0.1:8080/`
- Geometry-only: `http://127.0.0.1:8080/?mode=geometry`
- Named stills: `?view=front|rear|left|right|three_quarter|closeup&still=1`

## Root cause

1. Canonical provisional density asset **matches** the approved V2 silhouette
   (fingerprint `aab34781…`, ISO count `50989`, occupied `57268`).
2. Prior browser preview applied a **display-only sculpt** (fake corner
   extensions + raised peaks) plus **gold veins / over-bright grey studio**,
   diverging from approved charcoal + muted copper.
3. Presentation is corrected in `static/js/shaders.js` and `static/js/viewer.js`.
   Density values were not modified.

## Evidence files

| File | Purpose |
|------|---------|
| `compare_silhouette_front.png` | Approved geometry vs exported density ISO silhouette |
| `compare_current_vs_approved_hero.png` | Approved research hero vs corrected local CDP capture |
| `cdp_three_quarter.png` | Corrected browser three-quarter (CDP) |
| `01_front.png` … `07_geometry.png` | Multi-angle captures (headless; softer than GPU) |
| `ref_*.png` | Approved research reference stills |
| `sil_*.png` | Raw density orthographic silhouettes |

## Remaining visual notes

- 72³ Option A is inherently somewhat terraced; approved research sheets show the same class of detail.
- Copper/rust is restrained (per spec), not gold.
- No Railway redeploy until founder approval of this local look.
- Production `dent` service was not touched.
