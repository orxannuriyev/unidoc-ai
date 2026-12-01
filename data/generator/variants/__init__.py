"""Variant specifications: ``demo`` (evaluation/demo data), ``heldout`` (generalization test) and
``blind`` (never-tuned generalization test; see data/blind/README.md)."""
from __future__ import annotations

from ..model import VariantSpec


def get_variant(name: str) -> VariantSpec:
    if name == "demo":
        from .demo import build
    elif name == "heldout":
        from .heldout import build
    elif name == "blind":
        from .blind import build
    else:
        raise ValueError(f"unknown variant {name!r} (expected demo|heldout|blind)")
    return build()
