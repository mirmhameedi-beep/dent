import sys
from pathlib import Path
from PIL import Image

d = Path(__file__).parent
old, new, out = sys.argv[1], sys.argv[2], sys.argv[3]
views = ["three_quarter", "closeup", "front", "rear", "bottom"]
W, H = 500, 380
sheet = Image.new("RGB", (W * len(views), H * 2))
for r, pre in enumerate((old, new)):
    for c, v in enumerate(views):
        im = Image.open(d / f"{pre}_{v}.png").convert("RGB")
        # crop UI chrome: keep the canvas area
        im = im.crop((28, 105, 972, 668)).resize((W, H), Image.LANCZOS)
        sheet.paste(im, (c * W, r * H))
sheet.save(d / out)
print("ok", out)
