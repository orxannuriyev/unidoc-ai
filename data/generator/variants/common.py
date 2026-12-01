"""Reusable building blocks for variant specs (failure-mode / sensor libraries)."""
from __future__ import annotations

from ..model import FailureMode, SensorSpec


def fm(mode: str, comp: str, w: float = 1.0, *, pre: str | None = None, days: float = 3.0, gain: float = 2.5,
       rep: float = 150.0, code: str = "MECH", cost: tuple[float, float] = (150.0, 900.0)) -> FailureMode:
    return FailureMode(mode=mode, component=comp, weight=w, precursor=pre, precursor_days=days, precursor_gain=gain,
                       repair_median_min=rep, reason_code=code, parts_cost=cost)


def vib(base: float = 2.6, hi: float = 7.1, idle: float = 0.3, suffix: str = "VT1") -> SensorSpec:
    return SensorSpec(suffix, "vibration", base, base * 0.07, 0.0, hi, "mm/s", idle=idle)


def temp(base: float, lo: float, hi: float, unit: str = "°C", *, idle: float | None = None, noise: float = 1.0,
         daily: float = 0.0, seasonal: float = 0.0, suffix: str = "TT1") -> SensorSpec:
    return SensorSpec(suffix, "temperature", base, noise, lo, hi, unit, idle=idle, daily_amp=daily,
                      seasonal_amp=seasonal)


def pres(base: float, lo: float, hi: float, unit: str = "bar", *, idle: float | None = None, noise: float = 0.3,
         suffix: str = "PT1") -> SensorSpec:
    return SensorSpec(suffix, "pressure", base, noise, lo, hi, unit, idle=idle)


def curr(base: float, hi: float, *, idle: float | None = 0.0, noise: float = 3.0, suffix: str = "CT1") -> SensorSpec:
    return SensorSpec(suffix, "current", base, noise, 0.0, hi, "A", idle=idle)
