"""Reproducible Cython build script for backend/physics/_fast_core.pyx.

Usage (from backend/physics/):
    python setup.py build_ext --inplace
"""
from __future__ import annotations

import sys
from setuptools import Extension, setup
from Cython.Build import cythonize

extra_compile_args = ["-O3"] if sys.platform != "win32" else ["/O2"]

extensions = [
    Extension(
        name="_fast_core",
        sources=["_fast_core.pyx"],
        extra_compile_args=extra_compile_args,
    )
]

setup(
    name="dent-physics-fast-core",
    version="1.0.0",
    ext_modules=cythonize(
        extensions,
        compiler_directives={
            "language_level": "3",
            "boundscheck": False,
            "wraparound": False,
            "cdivision": True,
            "initializedcheck": False,
            "nonecheck": False,
        },
        annotate=False,
    ),
)
