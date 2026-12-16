"""Check why the generated stone tile stores black pixels."""
import bpy
import numpy as np

size = 8
tile = bpy.data.images.new("TILE_TEST", width=size, height=size, alpha=False)
rgba = np.ones((size, size, 4), dtype=np.float32)
rgba[:, :, 0] = 0.4
rgba[:, :, 1] = 0.2
rgba[:, :, 2] = 0.1
tile.pixels.foreach_set(rgba.reshape(-1))
got = np.empty(size * size * 4, dtype=np.float32)
tile.pixels.foreach_get(got)
print("after set", got.min(), got.max(), got.mean(), got[:8])
tile.colorspace_settings.name = "Non-Color"
got = np.empty(size * size * 4, dtype=np.float32)
tile.pixels.foreach_get(got)
print("after colorspace", got.min(), got.max(), got.mean(), got[:8])
tile.update()
got = np.empty(size * size * 4, dtype=np.float32)
tile.pixels.foreach_get(got)
print("after update", got.min(), got.max(), got.mean(), got[:8])
print("done")
