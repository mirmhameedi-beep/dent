"""Shared mesh datatypes for the physical-rock preview."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TriangleMesh:
    positions: list[tuple[float, float, float]]
    normals: list[tuple[float, float, float]]
    colors: list[tuple[float, float, float]]
    indices: list[int]

    @property
    def triangle_count(self) -> int:
        return len(self.indices) // 3

    @property
    def vertex_count(self) -> int:
        return len(self.positions)
