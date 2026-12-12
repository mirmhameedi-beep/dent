import sys
from pathlib import Path
BACKEND = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\backend")
sys.path.insert(0, str(BACKEND))
from physics.asset import load_stone_binary
from physics.state import StoneState
from physics.constants import FIX, ORIGIN_FIX, SPAN_FIX

asset = load_stone_binary(
    Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\bake_72\out_rock2\dent_stone_tripo_rock2_bake.bin"),
    verify_connectivity=True,
)
st = StoneState.from_asset(asset, verify_invariants=True)
ox, oy, oz = 0, ORIGIN_FIX - SPAN_FIX // 2, 0
prop = st.evaluate_strike((ox, oy, oz), (0, FIX, 0), 1)
print("type", type(prop).__name__)
for name in sorted(a for a in dir(prop) if not a.startswith("_")):
    val = getattr(prop, name)
    if callable(val):
        continue
    print(f"{name}={val!r}"[:200])
