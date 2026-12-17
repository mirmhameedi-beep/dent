"""Locked Stage 1 physical, grid, and product constants for Dent.

All constants here match STAGE1_ENGINEERING_DESIGN.md and FOUNDER_DECISIONS_V1.md.
Founder locks D3–D8 live in ``product_locks.py`` (single source of truth) and are
re-exported here for the physics product path.
No floating-point runtime dependencies are required by the physics core.
"""
from __future__ import annotations

from .product_locks import (
    D3_PERMANENT_UUID_RETENTION,
    D4_GRID_L,
    D5_GRAINED_LATTICE_ENABLED,
    D6_CAP_SAFETY_MARGIN_PERCENT,
    D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS,
    D7_FRAGMENTS_HITTABLE,
    D8_ADAPTIVE_TARGETING_ENABLED,
    apply_cap_safety_margin,
)

# Grid dimensions and fixed-point scale (D4: production L locked to 72)
GRID_L: int = D4_GRID_L
if GRID_L != 72:
    raise RuntimeError(f"D4 product lock violated: GRID_L={GRID_L} (must be 72)")
GRID_L2: int = GRID_L * GRID_L          # 5,184
GRID_N: int = GRID_L * GRID_L * GRID_L  # 373,248

# Padded grid stride (1-cell zero border on all 6 faces for branchless 6-neighbor BFS)
PAD_L: int = GRID_L + 2                 # 74
PAD_L2: int = PAD_L * PAD_L             # 5,476
PAD_N: int = PAD_L * PAD_L * PAD_L      # 405,224

# Fixed-point denominators
FIX: int = 65536                        # 2^16 world fixed-point scale
DFIX: int = 65536                       # 2^16 density fixed-point scale
Q16_ONE: int = 1 << 16                  # 65,536
HARDNESS_QBITS: int = 8                 # Q8.8 fixed-point hardness LUT

# Exact world-fixed bounding box contract (span = 2.10, origin = -1.05)
ORIGIN_FIX: int = -68813                # round(-1.05 * 65536)
SPAN_FIX: int = 137626                  # round(2.10 * 65536)

# Exact grid-scaled integer cell width:
# World coord w_fix maps to exact node-scaled integer g = (w_fix - ORIGIN_FIX) * (2 * GRID_L)
# Cell i center sits at exact integer (2 * i + 1) * SPAN_FIX; 1 cell == CELL_SCALED == 2 * SPAN_FIX.
CELL_SCALED: int = 2 * SPAN_FIX         # 275,252

# Density thresholds (dfix units)
DENS_MAX: int = 240
DENS_ISO: int = 120
DENS_MAX_DFIX: int = DENS_MAX * DFIX    # 15,728,640
ISO_THRESH_DFIX: int = DENS_ISO * DFIX  # 7,864,320

# Locked V1 product rules
L0_LIFETIME: int = 1_000_000_000
PERMITTED_TOOLS: tuple[int, ...] = (1, 100, 1000)

# Founder locks D3–D8 (see product_locks.py — do not redefine elsewhere)
assert D3_PERMANENT_UUID_RETENTION is True
assert D5_GRAINED_LATTICE_ENABLED is False
assert D6_CAP_SAFETY_MARGIN_PERCENT == 12
assert D7_FRAGMENTS_HITTABLE is True
assert D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS is True
assert D8_ADAPTIVE_TARGETING_ENABLED is False

# Carving impact kernel parameters (fixed-point Q16.16)
R_IMPACT_Q16: int = 170394              # round(2.6 * 65536)
MAX_SCALE_Q16: int = 4 << 16            # cap at 4.0x (10.40 cells)
MIN_SCALE_Q16: int = 1 << 16            # floor at 1.0x (2.60 cells)

# Binary asset format header constants
ASSET_MAGIC: bytes = b"DENTSTN1"
ASSET_FORMAT_VERSION: int = 1
ASSET_HEADER_SIZE: int = 144

# Frozen canonical genesis (Tripo rock 2 → 72³ bake, founder freeze 2026-12-12).
# Prior canonical (Tripo H3.5 v2, 2026-12-09, fingerprint 9efc8783...) and the Stage 1
# provisional pickle asset are archived under assets/archive/.
EXPECTED_FINGERPRINT_HEX: str = (
    "0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13"
)
EXPECTED_OCCUPIED_COUNT: int = 81_431
EXPECTED_ISO_COUNT: int = 74_222
EXPECTED_SUB_ISO_COUNT: int = 7_209
EXPECTED_M0_DFIX: int = 1_088_192_643_072
EXPECTED_Q_BASE_DFIX: int = 1088
EXPECTED_REMAINDER_DFIX: int = 192_643_072

# Snapshot binary format constants
SNAPSHOT_MAGIC: bytes = b"DENTSNP1"
SNAPSHOT_FORMAT_VERSION: int = 1


def ijk_to_p(i: int, j: int, k: int) -> int:
    """Lexicographic (i, j, k) flat index in [0, GRID_N - 1]."""
    return (i * GRID_L + j) * GRID_L + k


def p_to_ijk(p: int) -> tuple[int, int, int]:
    """Inverse of ijk_to_p."""
    i, rem = divmod(p, GRID_L2)
    j, k = divmod(rem, GRID_L)
    return i, j, k


def ijk_to_spec_idx(i: int, j: int, k: int) -> int:
    """Canonical spec cell index: c = i + 72*j + 5184*k."""
    return i + GRID_L * j + GRID_L2 * k


def spec_idx_to_ijk(c: int) -> tuple[int, int, int]:
    """Inverse of ijk_to_spec_idx."""
    k, rem = divmod(c, GRID_L2)
    j, i = divmod(rem, GRID_L)
    return i, j, k


def ijk_to_pad(i: int, j: int, k: int) -> int:
    """Padded 74^3 flat index for interior cell (i, j, k) in [0..71]^3."""
    return ((i + 1) * PAD_L + (j + 1)) * PAD_L + (k + 1)


def pad_to_ijk(q: int) -> tuple[int, int, int]:
    """Inverse of ijk_to_pad for interior cell."""
    ip, rem = divmod(q, PAD_L2)
    jp, kp = divmod(rem, PAD_L)
    return ip - 1, jp - 1, kp - 1


def p_to_pad(p: int) -> int:
    """Convert lex flat index p -> padded 74^3 index q."""
    i, rem = divmod(p, GRID_L2)
    j, k = divmod(rem, GRID_L)
    return ((i + 1) * PAD_L + (j + 1)) * PAD_L + (k + 1)


def pad_to_p(q: int) -> int:
    """Convert padded 74^3 index q -> lex flat index p."""
    ip, rem = divmod(q, PAD_L2)
    jp, kp = divmod(rem, PAD_L)
    return ((ip - 1) * GRID_L + (jp - 1)) * GRID_L + (kp - 1)
