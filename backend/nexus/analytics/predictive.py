"""Predictive analytics with leakage-free validation (deterministic, evidence-linked).

Tools (also callable directly with ``(ctx, params)``):

* ``failure_risk`` — per-equipment risk of a failure in the next H days. An equipment-day panel
  is built from the canonical tables (sensor features from daily aggregates against a *lagged*
  robust baseline, maintenance history, age). Candidate scorers: constant base rate, smoothed
  per-equipment failure rate, Weibull hazard (censored MLE on time since last failure), logistic
  regression and LightGBM. Validation is rolling-origin with a gap of H days between the last
  training label and the first test day; metrics (PR-AUC, ROC-AUC, Brier, lift@10%) carry
  day-cluster bootstrap CIs. An ML model is used for the ranking **only if** its PR-AUC beats the
  best baseline (95% CI of the paired difference above 0); otherwise the best baseline ranking is
  returned and the result says so. Scores are shown as probabilities **only if** calibration was
  evaluated and passed (Brier skill > 0 and ECE ≤ max(0.02, half the observed rate)); else ranks.
* ``production_forecast`` — daily line output: seasonal naive vs Holt-Winters (statsmodels ETS)
  vs regression (day-of-week + trend + planned downtime), chosen by rolling-origin backtest MASE;
  empirical prediction intervals from the pooled backtest errors.
* ``quality_risk`` — defect-rate risk by material lot / supplier / line / product: Beta-Binomial
  empirical-Bayes smoothing within peer groups (default: same line), 95% credible intervals,
  p-chart violations. Association language only.
* ``order_delay_risk`` — open orders whose due-date demand exceeds projected availability
  (on hand + expected production − earlier-due orders), deterministic with stated assumptions.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
import warnings as _warnings
from datetime import datetime, timedelta
from typing import Any, Literal, Sequence
from zoneinfo import ZoneInfo

import duckdb
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator
from scipy import optimize, stats as sps

from nexus.core.evidence import CauseBasis, Finding, FindingStatus, ToolResult
from nexus.core.tooling import tool

from .stats import (
    ASSOCIATION_NOTE,
    bh_adjust,
    LINEAGE,
    DataAccess,
    EvidenceBuilder,
    _jsonable,
    finding,
    guarded,
    not_dup,
    qident,
    resolve_access,
    rnd,
    table_columns,
)

__all__ = [
    "FailureRiskParams", "failure_risk", "build_failure_panel", "fit_weibull", "kaplan_meier",
    "ForecastParams", "production_forecast", "forecast_lines",
    "QualityRiskParams", "quality_risk", "fit_beta_binomial",
    "OrderDelayParams", "order_delay_risk",
]


def _lst(v: Any) -> list[str] | None:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, (list, tuple, set)):
        return [str(x) for x in v if x not in (None, "")] or None
    return [str(v)]


def _in(n: int) -> str:
    return ", ".join("?" * n)


# =========================================================================== failure_risk


class FailureRiskParams(BaseModel):
    """Parameters of the ``failure_risk`` tool."""

    horizon_days: int = Field(default=7, ge=1, le=60, description="risk of a failure within the next H days")
    equipment: list[str] | None = Field(default=None, description="restrict the output to these equipment_id(s)")
    line: list[str] | None = Field(default=None, description="restrict the output to equipment on these line(s)")
    site: list[str] | None = Field(default=None, description="restrict the output to equipment of these site(s)")
    top_k: int = Field(default=10, ge=1, le=200)
    n_folds: int = Field(default=4, ge=2, le=10, description="rolling-origin validation folds")
    n_bootstrap: int = Field(default=200, ge=50, le=2000)
    use_cache: bool = True

    @field_validator("equipment", "line", "site", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _lst(v)


_MODEL_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
WARMUP_DAYS = 14
BASELINE_LAG_DAYS = 7
BASELINE_WINDOW_DAYS = 28
PM_TYPES_HINT = ("preventive", "predictive", "inspection")


def fit_weibull(durations: Sequence[float], observed: Sequence[bool]) -> dict[str, Any]:
    """Censored Weibull MLE: maximise Σ_obs log f(t) + Σ_cens log S(t). Returns shape k and scale λ."""
    t = np.clip(np.asarray(durations, dtype=float), 1e-3, None)
    e = np.asarray(observed, dtype=bool)
    if e.sum() < 2:
        return {"insufficient": f"{int(e.sum())} observed failures (need ≥ 2)"}

    def nll(th: np.ndarray) -> float:
        k, lam = math.exp(th[0]), math.exp(th[1])
        z = t / lam
        ll = np.sum(e * (math.log(k) - math.log(lam) + (k - 1) * np.log(z))) - np.sum(z ** k)
        return -float(ll)

    x0 = np.array([0.0, math.log(max(1e-3, t.mean()))])
    res = optimize.minimize(nll, x0, method="Nelder-Mead", options={"xatol": 1e-6, "fatol": 1e-8, "maxiter": 4000})
    k, lam = math.exp(res.x[0]), math.exp(res.x[1])
    return {"shape_k": k, "scale_lambda_days": lam, "n": int(t.size), "events": int(e.sum()),
            "converged": bool(res.success), "neg_log_likelihood": float(res.fun)}


def weibull_conditional(t_since: np.ndarray, horizon: float, k: float, lam: float) -> np.ndarray:
    """P(failure in (t, t+H] | no failure until t) = 1 − exp(−[((t+H)/λ)^k − (t/λ)^k])."""
    t = np.clip(np.asarray(t_since, dtype=float), 0, None)
    return 1 - np.exp(-(((t + horizon) / lam) ** k - (t / lam) ** k))


def kaplan_meier(durations: Sequence[float], observed: Sequence[bool]) -> dict[str, Any]:
    """Product-limit survival estimate; returns the curve and the median time to failure (None if S > 0.5)."""
    t = np.asarray(durations, dtype=float)
    e = np.asarray(observed, dtype=bool)
    order = np.argsort(t)
    t, e = t[order], e[order]
    s, curve, median = 1.0, [], None
    at_risk = len(t)
    for u in np.unique(t):
        d = int(((t == u) & e).sum())
        c = int((t == u).sum())
        if d:
            s *= 1 - d / at_risk
            curve.append({"t_days": rnd(u, 2), "survival": rnd(s, 4), "at_risk": at_risk})
            if median is None and s <= 0.5:
                median = float(u)
        at_risk -= c
    return {"curve": curve[:200], "median_days": rnd(median, 2), "n": int(len(t)), "events": int(e.sum())}


# --------------------------------------------------------------------------- panel


def _load_basic(con: duckdb.DuckDBPyConnection) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    ecols = table_columns(con, "equipment")
    if ecols:
        want = [c for c in ("equipment_id", "line_id", "name", "install_date", "criticality", "equipment_type") if c in ecols]
        out["equipment"] = con.execute(f"SELECT {', '.join(qident(c) for c in want)}, "
                                       f"{', '.join(qident(c) for c in LINEAGE if c in ecols)} FROM main.equipment "
                                       f"WHERE {not_dup(ecols)}").df().drop_duplicates("equipment_id")
    lcols = table_columns(con, "line")
    if lcols and "site_id" in lcols:
        out["line"] = con.execute(f"SELECT line_id, site_id FROM main.line WHERE {not_dup(lcols)}").df()
    fcols = table_columns(con, "failure")
    if fcols and {"equipment_id", "detected_ts"} <= fcols:
        sel = ["failure_id", "equipment_id", "detected_ts"] + [c for c in ("failure_mode", "component_id") if c in fcols]
        out["failure"] = con.execute(f"SELECT {', '.join(qident(c) for c in sel)}, "
                                     f"{', '.join(qident(c) for c in LINEAGE if c in fcols)} FROM main.failure "
                                     f"WHERE {not_dup(fcols)} AND detected_ts IS NOT NULL AND equipment_id IS NOT NULL "
                                     "ORDER BY detected_ts").df()
        out["failure"]["detected_ts"] = pd.to_datetime(out["failure"]["detected_ts"])
    wcols = table_columns(con, "maintenance_work_order")
    if wcols and {"equipment_id", "wo_type"} <= wcols:
        ts = [c for c in ("completed_ts", "created_ts") if c in wcols]
        if ts:
            out["wo"] = con.execute(f"SELECT equipment_id, lower(CAST(wo_type AS VARCHAR)) AS wo_type, "
                                    f"coalesce({', '.join(ts)}) AS ts FROM main.maintenance_work_order "
                                    f"WHERE {not_dup(wcols)} AND equipment_id IS NOT NULL").df()
            out["wo"]["ts"] = pd.to_datetime(out["wo"]["ts"])
    dcols = table_columns(con, "downtime_event")
    if dcols and {"equipment_id", "start_ts"} <= dcols:
        dur = "duration_min" if "duration_min" in dcols else "NULL"
        cat = "lower(CAST(category AS VARCHAR))" if "category" in dcols else "NULL"
        out["downtime"] = con.execute(f"SELECT equipment_id, start_ts, {dur} AS duration_min, {cat} AS category "
                                      f"FROM main.downtime_event WHERE {not_dup(dcols)} AND equipment_id IS NOT NULL").df()
        out["downtime"]["start_ts"] = pd.to_datetime(out["downtime"]["start_ts"])
    return out


def _sensor_daily(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    rcols, scols = table_columns(con, "sensor_reading"), table_columns(con, "sensor")
    if not rcols or not scols or "equipment_id" not in scols:
        return pd.DataFrame()
    lim = ("CASE WHEN s.normal_max IS NOT NULL AND r.value > s.normal_max THEN 1 "
           "WHEN s.normal_min IS NOT NULL AND r.value < s.normal_min THEN 1 ELSE 0 END") \
        if {"normal_min", "normal_max"} <= scols else "0"
    meas = "lower(CAST(s.measure AS VARCHAR))" if "measure" in scols else "'sensor'"
    df = con.execute(
        f"SELECT r.sensor_id, s.equipment_id, {meas} AS measure, CAST(date_trunc('day', r.ts) AS DATE) AS day, "
        f"avg(r.value) AS mean, max(r.value) AS mx, min(r.value) AS mn, count(r.value) AS n, avg({lim}) AS frac_out "
        f"FROM main.sensor_reading r JOIN (SELECT * FROM main.sensor WHERE {not_dup(scols)}) s ON s.sensor_id = r.sensor_id "
        f"WHERE {not_dup(rcols, 'r')} AND r.value IS NOT NULL AND r.ts IS NOT NULL GROUP BY ALL").df()
    df["day"] = pd.to_datetime(df["day"])
    return df


def _sensor_features(daily: pd.DataFrame, days: pd.DatetimeIndex) -> pd.DataFrame:
    """Equipment-day sensor features; every value for day d uses readings of day d and earlier only."""
    if daily.empty:
        return pd.DataFrame(columns=["equipment_id", "day"])
    rows = []
    for (sid, eq, meas), g in daily.groupby(["sensor_id", "equipment_id", "measure"], dropna=False):
        g = g.set_index("day").reindex(days)
        mean, mx, n = g["mean"], g["mx"], g["n"]
        lagged = mean.shift(BASELINE_LAG_DAYS)
        roll = lagged.rolling(BASELINE_WINDOW_DAYS, min_periods=10)
        med = roll.median()
        scale = (roll.quantile(0.75) - roll.quantile(0.25)) / 1.349
        lagged_mx = mx.shift(BASELINE_LAG_DAYS).rolling(BASELINE_WINDOW_DAYS, min_periods=10)
        med_mx = lagged_mx.median()
        scale_mx = (lagged_mx.quantile(0.75) - lagged_mx.quantile(0.25)) / 1.349
        floor = 1e-6 + 0.01 * med.abs()
        scale = scale.where(scale > floor, np.nan)
        scale_mx = scale_mx.where(scale_mx > (1e-6 + 0.01 * med_mx.abs()), np.nan)
        z = (mean - med) / scale
        zmx = (mx - med_mx) / scale_mx
        z3 = z.rolling(3, min_periods=2).mean()
        slope3 = (mean - mean.shift(3)) / (3 * scale)
        cov = n / n.rolling(BASELINE_WINDOW_DAYS, min_periods=5).median().shift(1)
        rows.append(pd.DataFrame({"equipment_id": eq, "measure": meas if isinstance(meas, str) else "sensor", "day": days,
                                  "z": z.to_numpy(), "zmx": zmx.to_numpy(), "z3": z3.to_numpy(), "slope3": slope3.to_numpy(),
                                  "frac_out": g["frac_out"].to_numpy(), "coverage": cov.to_numpy()}))
    s = pd.concat(rows, ignore_index=True)
    s["absz"], s["absz3"], s["absslope3"] = s["z"].abs(), s["z3"].abs(), s["slope3"].abs()
    agg = s.groupby(["equipment_id", "day"]).agg(
        sensor_absz_max=("absz", "max"), sensor_zmax_max=("zmx", "max"), sensor_absz3_max=("absz3", "max"),
        sensor_absslope3_max=("absslope3", "max"), sensor_frac_out_max=("frac_out", "max"),
        sensor_coverage_min=("coverage", "min"), sensor_count=("z", "size")).reset_index()
    per_m = s.groupby(["equipment_id", "day", "measure"]).agg(absz3=("absz3", "max"), z3=("z3", "max"),
                                                              frac_out=("frac_out", "max")).reset_index()
    wide = per_m.pivot_table(index=["equipment_id", "day"], columns="measure", values=["absz3", "z3", "frac_out"])
    wide.columns = [f"{m}_{f}" for f, m in wide.columns]
    return agg.merge(wide.reset_index(), on=["equipment_id", "day"], how="left")


def build_failure_panel(con: duckdb.DuckDBPyConnection, as_of: datetime, horizon: int) -> dict[str, Any]:
    """Equipment-day panel: features known at the END of day d (d_end = d + 1 day, nothing at or after
    d_end is used) and the label 'a failure is detected in [d_end, d_end + H days)'."""
    base = _load_basic(con)
    fail = base.get("failure", pd.DataFrame(columns=["equipment_id", "detected_ts"]))
    daily = _sensor_daily(con)
    starts = [x for x in (daily["day"].min() if not daily.empty else None,
                          fail["detected_ts"].min() if len(fail) else None,
                          base["wo"]["ts"].min() if "wo" in base and len(base["wo"]) else None) if x is not None and not pd.isna(x)]
    if not starts:
        return {"insufficient": "no sensor, failure or work-order history"}
    data_start = pd.Timestamp(min(starts)).normalize()
    as_of_ts = pd.Timestamp(as_of)
    last_day = as_of_ts.normalize()
    days = pd.date_range(data_start, last_day, freq="D")
    equip = base.get("equipment")
    eq_ids = sorted((set(equip["equipment_id"].astype(str)) if equip is not None else set())
                    | set(fail["equipment_id"].astype(str)))
    sens = _sensor_features(daily, days)
    panel = pd.MultiIndex.from_product([eq_ids, days], names=["equipment_id", "day"]).to_frame(index=False)
    panel = panel[panel["day"] >= data_start + pd.Timedelta(days=WARMUP_DAYS)].reset_index(drop=True)
    if not sens.empty:
        panel = panel.merge(sens, on=["equipment_id", "day"], how="left")
    panel["d_end"] = panel["day"] + pd.Timedelta(days=1)
    panel["is_current"] = panel["day"] == last_day
    # maintenance / history features via searchsorted per equipment (strictly before d_end)
    H = pd.Timedelta(days=horizon)
    feats = {k: np.full(len(panel), np.nan) for k in ("days_since_failure", "failures_90d", "failures_prior",
                                                      "days_since_pm", "unplanned_dt_min_7d", "downtime_events_7d",
                                                      "age_days", "days_observed")}
    label = np.zeros(len(panel), dtype=float)
    wo = base.get("wo")
    dt = base.get("downtime")
    pm_types = set(PM_TYPES_HINT)
    install = {}
    if equip is not None and "install_date" in equip:
        install = {str(a): pd.Timestamp(b) for a, b in zip(equip["equipment_id"], equip["install_date"]) if b is not None and not pd.isna(b)}
    for eq, idx in panel.groupby("equipment_id").indices.items():
        de = panel["d_end"].to_numpy()[idx]
        ft = np.sort(fail.loc[fail["equipment_id"].astype(str) == eq, "detected_ts"].to_numpy())
        k = np.searchsorted(ft, de, side="left")                      # failures strictly before d_end
        if len(ft):
            since = (de - ft[np.maximum(k - 1, 0)]) / np.timedelta64(1, "D")
            feats["days_since_failure"][idx] = np.where(k > 0, since, np.nan)
        feats["failures_prior"][idx] = k
        feats["failures_90d"][idx] = k - np.searchsorted(ft, de - np.timedelta64(90, "D"), side="left")
        feats["days_observed"][idx] = (de - data_start.to_datetime64()) / np.timedelta64(1, "D")
        hi = np.searchsorted(ft, de + H.to_timedelta64(), side="left")
        label[idx] = (hi - k) > 0
        if wo is not None and len(wo):
            pt = np.sort(wo.loc[(wo["equipment_id"].astype(str) == eq) & wo["wo_type"].isin(pm_types), "ts"].dropna().to_numpy())
            kp = np.searchsorted(pt, de, side="left")
            feats["days_since_pm"][idx] = np.where(kp > 0, (de - pt[np.maximum(kp - 1, 0)]) / np.timedelta64(1, "D")
                                                   if len(pt) else np.nan, np.nan)
        if dt is not None and len(dt):
            d_eq = dt[(dt["equipment_id"].astype(str) == eq) & (dt["category"].fillna("unplanned") != "planned")]
            st = d_eq["start_ts"].to_numpy()
            order = np.argsort(st)
            st = st[order]
            dur = np.nan_to_num(pd.to_numeric(d_eq["duration_min"], errors="coerce").to_numpy()[order])
            cs = np.concatenate([[0.0], np.cumsum(dur)])
            a = np.searchsorted(st, de - np.timedelta64(7, "D"), side="left")
            b = np.searchsorted(st, de, side="left")
            feats["unplanned_dt_min_7d"][idx] = cs[b] - cs[a]
            feats["downtime_events_7d"][idx] = b - a
        if eq in install:
            feats["age_days"][idx] = (de - install[eq].to_datetime64()) / np.timedelta64(1, "D")
    for k_, v in feats.items():
        panel[k_] = v
    panel["no_prior_failure"] = panel["days_since_failure"].isna().astype(float)
    # time since last failure OR since the data start (left-truncated) for the hazard baseline
    panel["t_since"] = panel["days_since_failure"].fillna(panel["days_observed"])
    panel["label"] = label
    panel["labeled"] = (panel["d_end"] + H) <= as_of_ts
    if equip is not None and "install_date" in equip:
        panel = panel[~(panel["age_days"] < 0)].reset_index(drop=True)
    feature_cols = [c for c in panel.columns if c not in {"equipment_id", "day", "d_end", "is_current", "label", "labeled",
                                                          "t_since", "days_observed"}]
    # drop all-NaN / constant features
    keep = [c for c in feature_cols if panel[c].notna().any() and panel[c].nunique(dropna=True) > 1]
    return {"panel": panel, "features": keep, "data_start": data_start, "failures": fail, "base": base,
            "sensor_daily_rows": int(len(daily)), "as_of": as_of_ts}


# --------------------------------------------------------------------------- scorers


def _intervals(fail: pd.DataFrame, eq_ids: Sequence[str], start: pd.Timestamp, cutoff: pd.Timestamp
               ) -> tuple[np.ndarray, np.ndarray]:
    """Inter-failure intervals (days) before ``cutoff``; first interval starts at the data start
    (left-truncated); the open interval at the cutoff is right-censored."""
    durs, obs = [], []
    for eq in eq_ids:
        ft = sorted(t for t in fail.loc[fail["equipment_id"].astype(str) == eq, "detected_ts"] if t < cutoff)
        prev = start
        for t in ft:
            d = (t - prev).total_seconds() / 86400
            if d > 0:
                durs.append(d)
                obs.append(True)
            prev = t
        d = (cutoff - prev).total_seconds() / 86400
        if d > 0:
            durs.append(d)
            obs.append(False)
    return np.asarray(durs), np.asarray(obs, dtype=bool)


def _baseline_scores(name: str, train: pd.DataFrame, test: pd.DataFrame, ctx: dict[str, Any], cutoff: pd.Timestamp,
                     horizon: int) -> tuple[np.ndarray, dict[str, Any]]:
    prev = float(train["label"].mean()) if len(train) else 0.0
    if name == "base_rate":
        return np.full(len(test), prev), {"prevalence": prev}
    fail = ctx["failures"]
    eq_ids = sorted(ctx["panel"]["equipment_id"].unique())
    if name == "equipment_rate":
        exposure_all = ((cutoff - ctx["data_start"]).total_seconds() / 86400) * max(1, len(eq_ids))
        n_all = int((fail["detected_ts"] < cutoff).sum())
        pooled = n_all / exposure_all if exposure_all > 0 else 0.0
        prior_days = 1.0 / pooled if pooled > 0 else 365.0  # one pseudo-failure at the pooled rate
        lam = (test["failures_prior"].fillna(0).to_numpy() + 1.0) / (test["days_observed"].to_numpy() + prior_days)
        return 1 - np.exp(-lam * horizon), {"pooled_rate_per_day": pooled, "prior_pseudo_days": prior_days,
                                            "rule": "λ_e = (failures_before_t + 1)/(days_observed + 1/pooled_rate); "
                                                    "P = 1 − exp(−λ_e·H)"}
    if name == "weibull":
        durs, obs = _intervals(fail, eq_ids, ctx["data_start"], cutoff)
        fit = fit_weibull(durs, obs)
        if "insufficient" in fit:
            return np.full(len(test), prev), {**fit, "fallback": "base_rate"}
        return weibull_conditional(test["t_since"].to_numpy(), horizon, fit["shape_k"], fit["scale_lambda_days"]), fit
    raise ValueError(name)


def _prep_matrix(train: pd.DataFrame, test: pd.DataFrame, feats: list[str]) -> tuple[np.ndarray, np.ndarray, list[str]]:
    med = train[feats].median()
    cols, Xtr, Xte = [], [], []
    for c in feats:
        a, b = train[c].to_numpy(dtype=float), test[c].to_numpy(dtype=float)
        miss_tr, miss_te = np.isnan(a), np.isnan(b)
        fill = med[c] if not pd.isna(med[c]) else 0.0
        Xtr.append(np.where(miss_tr, fill, a))
        Xte.append(np.where(miss_te, fill, b))
        cols.append(c)
        if miss_tr.any() and not miss_tr.all():
            Xtr.append(miss_tr.astype(float))
            Xte.append(miss_te.astype(float))
            cols.append(f"{c}__missing")
    return np.column_stack(Xtr), np.column_stack(Xte), cols


def _fit_ml(name: str, train: pd.DataFrame, feats: list[str]) -> Any:
    y = train["label"].to_numpy(dtype=int)
    if name == "logistic":
        from sklearn.linear_model import LogisticRegression  # noqa: PLC0415
        from sklearn.preprocessing import StandardScaler  # noqa: PLC0415

        Xtr, _, cols = _prep_matrix(train, train.iloc[:0], feats)
        sc = StandardScaler().fit(Xtr)
        m = LogisticRegression(C=0.5, max_iter=3000).fit(sc.transform(Xtr), y)
        return {"kind": "logistic", "model": m, "scaler": sc, "cols": cols, "train_ref": train[feats].median()}
    import lightgbm as lgb  # noqa: PLC0415

    m = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=8, min_child_samples=20, subsample=0.8,
                           subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, random_state=0, n_jobs=1,
                           verbose=-1, deterministic=True, force_row_wise=True)
    with _warnings.catch_warnings():
        _warnings.simplefilter("ignore")
        m.fit(train[feats].to_numpy(dtype=float), y)
    return {"kind": "lightgbm", "model": m, "cols": list(feats)}


def _predict_ml(fitted: dict[str, Any], train: pd.DataFrame, test: pd.DataFrame, feats: list[str]) -> np.ndarray:
    if fitted["kind"] == "logistic":
        _, Xte, _ = _prep_matrix(train, test, feats)
        return fitted["model"].predict_proba(fitted["scaler"].transform(Xte))[:, 1]
    with _warnings.catch_warnings():
        _warnings.simplefilter("ignore")
        return fitted["model"].predict_proba(test[feats].to_numpy(dtype=float))[:, 1]


def _drivers(fitted: dict[str, Any], train: pd.DataFrame, row: pd.DataFrame, feats: list[str], n: int = 4) -> list[dict[str, Any]]:
    if fitted["kind"] == "logistic":
        _, Xte, cols = _prep_matrix(train, row, feats)
        contrib = fitted["scaler"].transform(Xte)[0] * fitted["model"].coef_[0]
    else:
        with _warnings.catch_warnings():
            _warnings.simplefilter("ignore")
            contrib = fitted["model"].predict(row[feats].to_numpy(dtype=float), pred_contrib=True)[0][:-1]
        cols = feats
    order = np.argsort(-np.abs(contrib))[:n]
    out = []
    for i in order:
        c = cols[i]
        base_c = c.replace("__missing", "")
        out.append({"feature": c, "value": rnd(row[base_c].iloc[0]) if base_c in row else None,
                    "contribution_log_odds": rnd(contrib[i], 4)})
    return out


# --------------------------------------------------------------------------- metrics


def _lift_at(y: np.ndarray, p: np.ndarray, frac: float = 0.1) -> float | None:
    n = len(y)
    if n == 0 or y.mean() == 0:
        return None
    k = max(1, int(math.ceil(frac * n)))
    order = np.argsort(-p, kind="stable")
    thr = p[order[k - 1]]
    above = p > thr
    tied = p == thr
    n_above = int(above.sum())
    prec = (y[above].sum() + (k - n_above) * y[tied].mean()) / k   # expected precision under random tie-breaking
    return float(prec / y.mean())


def _metrics(y: np.ndarray, p: np.ndarray) -> dict[str, float | None]:
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score  # noqa: PLC0415

    both = 0 < y.sum() < len(y)
    return {"pr_auc": float(average_precision_score(y, p)) if both else None,
            "roc_auc": float(roc_auc_score(y, p)) if both else None,
            "brier": float(brier_score_loss(y, np.clip(p, 0, 1))),
            "lift_at_10pct": _lift_at(y, p, 0.1)}


def _bootstrap(y: np.ndarray, preds: dict[str, np.ndarray], clusters: np.ndarray, B: int, seed: int = 0
               ) -> dict[str, np.ndarray]:
    """Day-cluster bootstrap of the metrics (rows of the same day are resampled together)."""
    rng = np.random.default_rng(seed)
    uniq, inv = np.unique(clusters, return_inverse=True)
    members = [np.flatnonzero(inv == i) for i in range(len(uniq))]
    out: dict[str, list[list[float | None]]] = {k: [] for k in preds}
    for _ in range(B):
        pick = rng.integers(0, len(uniq), len(uniq))
        idx = np.concatenate([members[i] for i in pick])
        yb = y[idx]
        for k, p in preds.items():
            m = _metrics(yb, p[idx])
            out[k].append([m["pr_auc"], m["roc_auc"], m["brier"], m["lift_at_10pct"]])
    return {k: np.array(v, dtype=float) for k, v in out.items()}


def _ci(a: np.ndarray) -> list[float | None]:
    a = a[np.isfinite(a)]
    if a.size < 10:
        return [None, None]
    return [rnd(np.quantile(a, 0.025), 4), rnd(np.quantile(a, 0.975), 4)]


def _calibration(y: np.ndarray, p: np.ndarray, bins: int = 10) -> dict[str, Any]:
    df = pd.DataFrame({"y": y, "p": np.clip(p, 0, 1)})
    try:
        df["bin"] = pd.qcut(df["p"].rank(method="first"), q=min(bins, max(2, len(df) // 50)), labels=False)
    except ValueError:
        df["bin"] = 0
    rel = df.groupby("bin").agg(mean_pred=("p", "mean"), observed=("y", "mean"), n=("y", "size")).reset_index(drop=True)
    ece = float((rel["n"] * (rel["mean_pred"] - rel["observed"]).abs()).sum() / len(df)) if len(df) else None
    obs = float(y.mean()) if len(y) else 0.0
    brier = float(np.mean((df["p"] - df["y"]) ** 2)) if len(df) else None
    brier_ref = obs * (1 - obs)
    bss = 1 - brier / brier_ref if brier is not None and brier_ref > 0 else None
    ok = bss is not None and bss > 0 and ece is not None and ece <= max(0.02, 0.5 * obs)
    return {"reliability": [{k: rnd(v, 4) for k, v in r.items()} for r in rel.to_dict("records")],
            "ece": rnd(ece, 5), "brier": rnd(brier, 5), "brier_reference_climatology": rnd(brier_ref, 5),
            "brier_skill_score": rnd(bss, 4), "mean_predicted": rnd(float(df["p"].mean()), 5), "observed_rate": rnd(obs, 5),
            "calibration_ok": bool(ok),
            "rule": "probabilities are shown only when Brier skill score > 0 and ECE ≤ max(0.02, 0.5·observed rate)"}


# --------------------------------------------------------------------------- training / validation


BASELINES = ("base_rate", "equipment_rate", "weibull")
ML_MODELS = ("logistic", "lightgbm")


def _validate(ctx: dict[str, Any], horizon: int, n_folds: int, B: int) -> dict[str, Any]:
    panel: pd.DataFrame = ctx["panel"]
    feats: list[str] = ctx["features"]
    lab = panel[panel["labeled"]].reset_index(drop=True)
    out: dict[str, Any] = {"folds": [], "horizon_days": horizon, "gap_days": horizon, "features": feats}
    if lab.empty:
        out["insufficient"] = "no labeled equipment-days (history shorter than the horizon)"
        return out
    first, last = lab["day"].min(), lab["day"].max()
    span_days = (last - first).days + 1
    T = max(14, 2 * horizon)
    # test blocks cover the most recent n_folds*T labeled days; each fold trains on days whose label window
    # ends before the test block starts (gap = H days)
    T = min(T, max(7, span_days // (n_folds + 2)))
    cutoffs = [last + pd.Timedelta(days=1) - pd.Timedelta(days=T * (n_folds - i)) for i in range(n_folds)]
    preds: dict[str, list[np.ndarray]] = {m: [] for m in BASELINES + ML_MODELS}
    ys, clusters, fold_ids = [], [], []
    ml_ok = True
    for fi, c in enumerate(cutoffs):
        train = lab[lab["d_end"] + pd.Timedelta(days=horizon) <= c]
        test = lab[(lab["day"] >= c) & (lab["day"] < c + pd.Timedelta(days=T))]
        info = {"fold": fi + 1, "test_start": c.date().isoformat(), "test_end": (c + pd.Timedelta(days=T - 1)).date().isoformat(),
                "train_rows": int(len(train)), "train_positives": int(train["label"].sum()),
                "test_rows": int(len(test)), "test_positives": int(test["label"].sum())}
        if len(test) == 0 or train["label"].sum() < 5 or train["day"].nunique() < 30:
            info["skipped"] = "needs ≥ 5 training positives, ≥ 30 training days and test rows"
            out["folds"].append(info)
            continue
        out["folds"].append(info)
        for b in BASELINES:
            p, _ = _baseline_scores(b, train, test, ctx, c, horizon)
            preds[b].append(p)
        for m in ML_MODELS:
            if not feats:
                ml_ok = False
                continue
            fitted = _fit_ml(m, train, feats)
            preds[m].append(_predict_ml(fitted, train, test, feats))
        ys.append(test["label"].to_numpy(dtype=int))
        clusters.append(test["day"].to_numpy())
        fold_ids.append(np.full(len(test), fi + 1))
    if not ys:
        out["insufficient"] = "no validation fold had enough history (≥ 5 failures before the fold and ≥ 30 days)"
        return out
    y = np.concatenate(ys)
    cl = np.concatenate(clusters)
    P = {k: np.concatenate(v) for k, v in preds.items() if v and len(v) == len(ys)}
    if not ml_ok:
        out["ml_skipped"] = "no usable features"
    metrics = {k: _metrics(y, p) for k, p in P.items()}
    boots = _bootstrap(y, P, cl, B)
    names = ["pr_auc", "roc_auc", "brier", "lift_at_10pct"]
    table = {}
    for k in P:
        table[k] = {nm: rnd(metrics[k][nm], 4) for nm in names}
        for j, nm in enumerate(names):
            table[k][nm + "_ci95"] = _ci(boots[k][:, j])
    out["models"] = table
    out["test_rows"] = int(len(y))
    out["test_positives"] = int(y.sum())
    out["prevalence"] = rnd(float(y.mean()), 5)
    bl = [b for b in BASELINES if b in P]
    best_b = max(bl, key=lambda b: (metrics[b]["pr_auc"] or 0))
    out["best_baseline"] = best_b
    ml = [m for m in ML_MODELS if m in P]
    out["ml_beats_baseline"] = False
    if ml:
        best_m = max(ml, key=lambda m: (metrics[m]["pr_auc"] or 0))
        diff = boots[best_m][:, 0] - boots[best_b][:, 0]
        ci = _ci(diff)
        out["best_ml"] = best_m
        out["delta_pr_auc_vs_best_baseline"] = {"point": rnd((metrics[best_m]["pr_auc"] or 0) - (metrics[best_b]["pr_auc"] or 0), 4),
                                                "ci95": ci}
        out["ml_beats_baseline"] = bool(ci[0] is not None and ci[0] > 0)
    selected = out.get("best_ml") if out["ml_beats_baseline"] else best_b
    out["selected"] = selected
    out["calibration"] = _calibration(y, P[selected])
    out["selection_rule"] = ("ML model (best OOF PR-AUC of logistic/LightGBM) is used only if the day-cluster bootstrap 95% CI "
                             "of its PR-AUC minus the best baseline's PR-AUC lies above 0; otherwise the best baseline")
    out["note"] = ("Choosing the better of two ML models on the same out-of-fold data is slightly optimistic; "
                   "the comparison with baselines uses the same folds and resamples (paired).")
    return out


def _cache_key(acc: DataAccess, as_of: datetime, p: FailureRiskParams) -> str:
    h = hashlib.sha1(json.dumps({"v": acc.version, "as_of": str(as_of), "H": p.horizon_days, "folds": p.n_folds,
                                 "B": p.n_bootstrap, "impl": 1}, sort_keys=True).encode()).hexdigest()[:16]
    return h


def _train_bundle(con: duckdb.DuckDBPyConnection, acc: DataAccess, as_of: datetime, p: FailureRiskParams) -> dict[str, Any]:
    key = _cache_key(acc, as_of, p)
    mem_ok = acc.version is not None and p.use_cache
    if mem_ok:
        with _CACHE_LOCK:
            if key in _MODEL_CACHE:
                return {**_MODEL_CACHE[key], "cache": "memory"}
    path = acc.cache_dir / f"failure_risk_{key}.joblib" if (acc.cache_dir is not None and p.use_cache) else None
    if path is not None and path.exists():
        import joblib  # noqa: PLC0415

        try:
            b = joblib.load(path)
            with _CACHE_LOCK:
                _MODEL_CACHE[key] = b
            return {**b, "cache": "disk"}
        except Exception:  # corrupt cache: rebuild
            pass
    ctx = build_failure_panel(con, as_of, p.horizon_days)
    if "insufficient" in ctx:
        return {"insufficient": ctx["insufficient"]}
    val = _validate(ctx, p.horizon_days, p.n_folds, p.n_bootstrap)
    panel = ctx["panel"]
    lab = panel[panel["labeled"]]
    current = panel[panel["is_current"]].reset_index(drop=True)
    selected = val.get("selected") or "equipment_rate"
    as_of_ts = pd.Timestamp(as_of)
    fitted = None
    if selected in ML_MODELS:
        fitted = _fit_ml(selected, lab, ctx["features"])
        score = _predict_ml(fitted, lab, current, ctx["features"])
        base_info: dict[str, Any] = {}
    else:
        score, base_info = _baseline_scores(selected, lab, current, ctx, as_of_ts, p.horizon_days)
    # hazard reference on the full history (reported alongside, whatever is selected)
    eq_ids = sorted(panel["equipment_id"].unique())
    durs, obs = _intervals(ctx["failures"], eq_ids, ctx["data_start"], as_of_ts)
    weib = fit_weibull(durs, obs)
    km = kaplan_meier(durs, obs) if len(durs) else {}
    drivers = []
    for i in range(len(current)):
        row = current.iloc[[i]]
        if fitted is not None:
            drivers.append(_drivers(fitted, lab, row, ctx["features"]))
        else:
            used = {"equipment_rate": ("failures_prior", "days_observed"), "weibull": ("t_since",),
                    "base_rate": ()}.get(selected, ())
            drivers.append([{"feature": f, "value": rnd(row[f].iloc[0]), "role": "scorer input"} for f in used if f in row]
                           + [{"feature": f, "value": rnd(row[f].iloc[0]), "role": "context (not used by the scorer)"}
                              for f in ("days_since_failure", "failures_90d") if f in row and f not in used])
    bundle = {"validation": val, "current": current, "score": np.asarray(score, dtype=float), "drivers": drivers,
              "selected": selected, "baseline_info": base_info, "weibull": weib, "kaplan_meier": km,
              "features": ctx["features"], "failures": ctx["failures"], "data_start": ctx["data_start"],
              "panel_rows": int(len(panel)), "labeled_rows": int(len(lab)), "positives": int(lab["label"].sum()),
              "sensor_daily_rows": ctx["sensor_daily_rows"], "equipment": ctx["base"].get("equipment"),
              "lines": ctx["base"].get("line")}
    if mem_ok:
        with _CACHE_LOCK:
            _MODEL_CACHE[key] = bundle
    if path is not None:
        import joblib  # noqa: PLC0415

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            joblib.dump(bundle, path)
        except OSError:
            pass
    return {**bundle, "cache": "miss"}


@guarded("failure_risk")
def failure_risk(ctx: Any, params: FailureRiskParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``failure_risk`` tool."""
    p = params if isinstance(params, FailureRiskParams) else FailureRiskParams.model_validate(params)
    acc = resolve_access(ctx)
    ev = EvidenceBuilder("failure_risk", acc.version)
    with acc.connect() as con:
        as_of, _ = acc.as_of(con)
        if as_of is None:
            return ToolResult(tool="failure_risk", status="insufficient", summary="no data (as_of unknown)")
        b = _train_bundle(con, acc, as_of, p)
    if "insufficient" in b:
        msg = f"failure risk not computable: {b['insufficient']}"
        return ToolResult(tool="failure_risk", status="insufficient", summary=msg,
                          findings=[finding(msg, FindingStatus.insufficient)])
    val = b["validation"]
    cur: pd.DataFrame = b["current"].copy()
    cur["score"] = b["score"]
    cur["drivers"] = b["drivers"]
    equip = b.get("equipment")
    if equip is not None:
        cur = cur.merge(equip[[c for c in ("equipment_id", "name", "line_id") if c in equip]], on="equipment_id", how="left")
    lines = b.get("lines")
    if lines is not None and "line_id" in cur:
        cur = cur.merge(lines, on="line_id", how="left")
    if p.equipment:
        cur = cur[cur["equipment_id"].isin(p.equipment)]
    if p.line and "line_id" in cur:
        cur = cur[cur["line_id"].isin(p.line)]
    if p.site and "site_id" in cur:
        cur = cur[cur["site_id"].isin(p.site)]
    cur = cur.sort_values(["score", "equipment_id"], ascending=[False, True]).reset_index(drop=True)
    cur["rank"] = np.arange(1, len(cur) + 1)
    calib = val.get("calibration") or {}
    as_prob = bool(calib.get("calibration_ok"))
    selected = b["selected"]
    insufficient_val = "insufficient" in val
    # ---- evidence
    vid = ev.computation(
        f"Rolling-origin validation of failure-risk scorers (H={p.horizon_days} d)",
        "label = failure detected in [end of day d, +H days); features use data before end of day d only; folds: "
        "train rows with label window ending before the test block (gap = H days); metrics: PR-AUC (average precision), "
        "ROC-AUC, Brier, lift@10% with day-cluster bootstrap 95% CIs",
        {"folds": val.get("folds"), "features": b["features"], "panel_rows": b["panel_rows"],
         "labeled_rows": b["labeled_rows"], "positives": b["positives"], "selection_rule": val.get("selection_rule")},
        {k: val.get(k) for k in ("models", "best_baseline", "best_ml", "ml_beats_baseline", "delta_pr_auc_vs_best_baseline",
                                  "selected", "prevalence", "test_rows", "test_positives", "insufficient")})
    cid = ev.computation("Calibration of the selected scorer (out-of-fold)", calib.get("rule", ""), {"scorer": selected},
                         calib) if calib else None
    hid = ev.computation("Weibull hazard and Kaplan–Meier on inter-failure intervals (full history)",
                         "censored Weibull MLE; first interval per equipment starts at the data start (left-truncated); "
                         "open interval at as_of right-censored; KM product-limit estimator",
                         {"intervals": b["kaplan_meier"].get("n"), "events": b["kaplan_meier"].get("events")},
                         {"weibull": b["weibull"], "km_median_days": b["kaplan_meier"].get("median_days")},
                         preview=b["kaplan_meier"].get("curve", [])[:20])
    fail = b["failures"]
    risks = []
    findings: list[Finding] = []
    for _, r in cur.head(p.top_k).iterrows():
        eq = r["equipment_id"]
        fr = fail[fail["equipment_id"].astype(str) == eq].sort_values("detected_ts").tail(10)
        fid = ev.records("failure", fr, f"failure history of {eq} (last {len(fr)})",
                         preview_cols=[c for c in ("failure_id", "detected_ts", "failure_mode") if c in fr]) if len(fr) else None
        feat_vals = {f: rnd(r.get(f)) for f in b["features"] if f in r and not pd.isna(r.get(f))}
        sid = ev.computation(f"Risk score of {eq} as of {pd.Timestamp(as_of):%Y-%m-%d %H:%M}",
                             f"scorer = {selected}" + ("" if selected in ML_MODELS else f" ({b['baseline_info'].get('rule', '')})"),
                             {"features": feat_vals, "drivers": r["drivers"]}, {"score": rnd(r["score"], 6), "rank": int(r["rank"])})
        item = {"equipment_id": eq, "name": r.get("name"), "line_id": r.get("line_id"), "rank": int(r["rank"]),
                "score": rnd(r["score"], 6), "score_kind": "probability" if as_prob else "relative_score_rank_only",
                "probability_next_h_days": rnd(r["score"], 4) if as_prob else None,
                "days_since_last_failure": rnd(r.get("days_since_failure"), 2),
                "failures_last_90d": int(r["failures_90d"]) if not pd.isna(r.get("failures_90d")) else None,
                "drivers": r["drivers"], "evidence_ids": [e for e in (sid, fid, vid) if e]}
        risks.append(item)
    if risks:
        top = risks[0]
        what = (f"probability {100 * top['probability_next_h_days']:.1f}% of a failure in the next {p.horizon_days} days"
                if as_prob else f"highest relative risk score (rank only; scores are not calibrated probabilities)")
        claim = (f"{top['equipment_id']} ranks #1 of {len(cur)} equipment for failure risk in the next {p.horizon_days} days "
                 f"({what}; scorer: {selected})")
        findings.append(finding(claim, FindingStatus.inferred, top["evidence_ids"] + ([cid] if cid else []),
                                CauseBasis.statistical,
                                "Predictive risk ranking — advisory; validated against baselines (see validation evidence)."))
    if insufficient_val:
        vclaim = f"Failure-risk validation not possible: {val['insufficient']}; ranking uses the equipment failure-rate baseline."
        findings.insert(0, finding(vclaim, FindingStatus.insufficient, [vid]))
    else:
        m = val["models"]
        bb = val["best_baseline"]
        bm = val.get("best_ml")
        txt = (f"Validation ({len([f for f in val['folds'] if 'skipped' not in f])} rolling-origin folds, gap {p.horizon_days} d, "
               f"{val['test_rows']} equipment-days, {val['test_positives']} positive): best baseline {bb} PR-AUC "
               f"{m[bb]['pr_auc']} {m[bb]['pr_auc_ci95']}")
        if bm:
            txt += f"; best ML {bm} PR-AUC {m[bm]['pr_auc']} {m[bm]['pr_auc_ci95']}, ROC-AUC {m[bm]['roc_auc']}"
            txt += ("; the ML model beat the baselines and is used" if val["ml_beats_baseline"] else
                    "; the ML model did NOT beat the baselines (CI of the PR-AUC difference includes 0), so the baseline "
                    "ranking is returned")
        txt += f"; prevalence {val['prevalence']}"
        findings.insert(0, finding(txt, FindingStatus.verified, [vid]))
    chart = {"type": "bar", "title": f"Failure risk next {p.horizon_days} days ({'probability' if as_prob else 'relative score'})",
             "x": "equipment_id", "y": ["score"], "data": [{"equipment_id": x["equipment_id"], "score": x["score"]} for x in risks],
             "series": [], "evidence_ids": [vid], "annotations": [],
             "point_evidence": {str(i): x["evidence_ids"][:1] for i, x in enumerate(risks)}}
    warnings = []
    if not as_prob:
        warnings.append("scores are relative (calibration not demonstrated): use the ranking, not the numbers, as probabilities")
    if b["sensor_daily_rows"] == 0:
        warnings.append("no sensor data: features are maintenance history only")
    data = {"as_of": _jsonable(as_of), "horizon_days": p.horizon_days, "selected_scorer": selected,
            "output_kind": "probability" if as_prob else "rank", "risks": risks, "equipment_scored": int(len(cur)),
            "validation": val, "weibull": b["weibull"], "kaplan_meier_median_days": b["kaplan_meier"].get("median_days"),
            "cache": b.get("cache"), "advisory": True}
    coverage = {"panel_rows": b["panel_rows"], "labeled_rows": b["labeled_rows"], "positive_rows": b["positives"],
                "failures": int(len(fail)), "sensor_daily_aggregates": b["sensor_daily_rows"],
                "data_start": _jsonable(b["data_start"]), "duplicates_excluded": True}
    return ToolResult(tool="failure_risk", status="ok", summary=findings[0].claim if findings else "no equipment",
                      data=_jsonable(data), evidence=ev.items, findings=findings, warnings=warnings, coverage=coverage,
                      charts=[chart])


# =========================================================================== production_forecast


class ForecastParams(BaseModel):
    """Parameters of the ``production_forecast`` tool."""

    line: list[str] | None = Field(default=None, description="line_id(s); default all lines with production")
    horizon_days: int = Field(default=7, ge=1, le=60)
    output_measure: Literal["good", "produced"] = Field(default="good", description="good units or total produced units")
    backtest_origins: int = Field(default=6, ge=2, le=30)
    history_days: int | None = Field(default=None, ge=28, description="use only the last N days of history")

    @field_validator("line", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _lst(v)


def _local_as_of(as_of: datetime, tz: str | None) -> datetime:
    if not tz:
        return as_of
    try:
        return pd.Timestamp(as_of).tz_localize("UTC").tz_convert(ZoneInfo(tz)).tz_localize(None).to_pydatetime()
    except Exception:
        return as_of


def _fc_seasonal_naive(y: np.ndarray, h: int, m: int = 7) -> np.ndarray:
    if len(y) < m:
        return np.full(h, y[-1] if len(y) else np.nan)
    return np.array([y[len(y) - m + (i % m)] for i in range(h)])


def _fc_ets(y: np.ndarray, h: int) -> np.ndarray:
    from statsmodels.tsa.holtwinters import ExponentialSmoothing  # noqa: PLC0415

    with _warnings.catch_warnings():
        _warnings.simplefilter("ignore")
        if len(y) >= 21:
            m = ExponentialSmoothing(y, trend="add", damped_trend=True, seasonal="add", seasonal_periods=7,
                                     initialization_method="estimated").fit(use_brute=False)
        else:
            m = ExponentialSmoothing(y, trend=None, seasonal=None, initialization_method="estimated").fit(use_brute=False)
        return np.asarray(m.forecast(h), dtype=float)


def _fc_regression(y: np.ndarray, dates: pd.DatetimeIndex, h: int, dt_hist: np.ndarray, dt_fut: np.ndarray) -> np.ndarray:
    n = len(y)
    fut = pd.date_range(dates[-1] + pd.Timedelta(days=1), periods=h, freq="D")

    def X(ds: pd.DatetimeIndex, t0: int, dtm: np.ndarray) -> np.ndarray:
        dow = np.eye(7)[ds.dayofweek][:, 1:]
        trend = (np.arange(len(ds)) + t0)[:, None] / 100.0
        cols = [np.ones((len(ds), 1)), dow, trend]
        if np.nanstd(dt_hist) > 0:
            cols.append(dtm[:, None] / 60.0)
        return np.hstack(cols)

    Xh = X(dates, 0, np.nan_to_num(dt_hist))
    beta, *_ = np.linalg.lstsq(Xh, y, rcond=None)
    return X(fut, n, np.nan_to_num(dt_fut)) @ beta


def _mase_scale(y: np.ndarray, m: int = 7) -> float | None:
    if len(y) <= m:
        return None
    d = np.abs(y[m:] - y[:-m])
    s = float(np.mean(d))
    return s if s > 0 else None


def _backtest(y: np.ndarray, dates: pd.DatetimeIndex, dtm: np.ndarray, h: int, origins: int) -> dict[str, Any]:
    n = len(y)
    models = {"seasonal_naive": lambda yy, dd, dh, df_: _fc_seasonal_naive(yy, h),
              "holt_winters_ets": lambda yy, dd, dh, df_: _fc_ets(yy, h),
              "regression_dow_trend_downtime": lambda yy, dd, dh, df_: _fc_regression(yy, dd, h, dh, df_)}
    res: dict[str, dict[str, Any]] = {k: {"errors": [], "abs_pct": [], "mase": [], "failed": 0} for k in models}
    used = []
    for k in range(origins, 0, -1):
        o = n - k * h
        if o < 28:
            continue
        used.append(dates[o].date().isoformat())
        ytr, yte = y[:o], y[o:o + h]
        scale = _mase_scale(ytr)
        for name, fn in models.items():
            try:
                f = fn(ytr, dates[:o], dtm[:o], dtm[o:o + h])[: len(yte)]
            except Exception:
                res[name]["failed"] += 1
                continue
            e = yte - f
            res[name]["errors"].extend(e.tolist())
            nz = yte != 0
            res[name]["abs_pct"].extend((np.abs(e[nz]) / np.abs(yte[nz])).tolist())
            if scale:
                res[name]["mase"].append(float(np.mean(np.abs(e)) / scale))
    table = {}
    for name, r in res.items():
        e = np.asarray(r["errors"])
        table[name] = {"mae": rnd(np.mean(np.abs(e)), 3) if e.size else None,
                       "mape_pct": rnd(100 * np.mean(r["abs_pct"]), 3) if r["abs_pct"] else None,
                       "mase": rnd(np.mean(r["mase"]), 4) if r["mase"] else None,
                       "n_errors": int(e.size), "failed_origins": r["failed"]}
    return {"origins": used, "metrics": table, "errors": {k: v["errors"] for k, v in res.items()}}


def _kpi_daily_by_line(con: duckdb.DuckDBPyConnection, acc: DataAccess, as_of: datetime, lines: list[str] | None,
                       measure: str) -> tuple[pd.DataFrame, Any, str | None]:
    from nexus.analytics.kpi import KpiEngine, KpiParams, data_timezone  # noqa: PLC0415

    tz = data_timezone(con)
    eng = KpiEngine(con, as_of=as_of, warehouse_version=acc.version)
    a_local = _local_as_of(as_of, tz)
    res = eng.compute(KpiParams(metric="output", line=lines, group_by=["line"], time_grain="day",
                                start=datetime(1970, 1, 2), end=a_local + timedelta(days=1)))
    if res.status != "ok" or not res.breakdown:
        return pd.DataFrame(), res, (res.time_range or {}).get("timezone") or tz
    df = pd.DataFrame(res.breakdown)
    col = "good_qty_reported" if measure == "good" and "good_qty_reported" in df else "value"
    df["y"] = pd.to_numeric(df[col], errors="coerce")
    df["period"] = pd.to_datetime(df["period"])
    return df, res, (res.time_range or {}).get("timezone") or tz


def _planned_downtime(con: duckdb.DuckDBPyConnection, tz: str | None) -> pd.DataFrame:
    dcols = table_columns(con, "downtime_event")
    if not dcols or "category" not in dcols or "start_ts" not in dcols:
        return pd.DataFrame(columns=["line_id", "day", "minutes"])
    line_expr = ("coalesce(d.line_id, e.line_id)" if "line_id" in dcols else "e.line_id")
    dur = ("coalesce(d.duration_min, date_diff('minute', d.start_ts, d.end_ts))" if "end_ts" in dcols and "duration_min" in dcols
           else "d.duration_min" if "duration_min" in dcols else "0")
    ecols = table_columns(con, "equipment")
    join = f"LEFT JOIN (SELECT equipment_id, line_id FROM main.equipment WHERE {not_dup(ecols)}) e ON e.equipment_id = d.equipment_id" \
        if ecols and "equipment_id" in dcols else ""
    if not join:
        line_expr = "d.line_id" if "line_id" in dcols else "NULL"
    df = con.execute(f"SELECT {line_expr} AS line_id, d.start_ts, {dur} AS minutes FROM main.downtime_event d {join} "
                     f"WHERE lower(CAST(d.category AS VARCHAR)) = 'planned' AND {not_dup(dcols, 'd')}").df()
    if df.empty:
        return pd.DataFrame(columns=["line_id", "day", "minutes"])
    ts = pd.to_datetime(df["start_ts"])
    if tz:
        try:
            ts = ts.dt.tz_localize("UTC").dt.tz_convert(ZoneInfo(tz)).dt.tz_localize(None)
        except Exception:
            pass
    df["day"] = ts.dt.normalize()
    return df.groupby(["line_id", "day"], as_index=False)["minutes"].sum()


def forecast_lines(con: duckdb.DuckDBPyConnection, acc: DataAccess, as_of: datetime, lines: list[str] | None = None,
                   horizon: int = 7, measure: str = "good", origins: int = 6, history_days: int | None = None) -> dict[str, Any]:
    """Daily output forecast per line (reporting time zone days). Reused by ``order_delay_risk``."""
    df, kres, tz = _kpi_daily_by_line(con, acc, as_of, lines, measure)
    out: dict[str, Any] = {"lines": {}, "timezone": tz or "UTC", "kpi": kres, "warnings": []}
    if df.empty:
        out["insufficient"] = "no production output by line/day"
        return out
    a_local = _local_as_of(as_of, tz)
    last_complete = (pd.Timestamp(a_local).normalize() - pd.Timedelta(days=1)) if pd.Timestamp(a_local).hour < 23 \
        else pd.Timestamp(a_local).normalize()
    pdt = _planned_downtime(con, tz)
    out["first_forecast_day"] = (last_complete + pd.Timedelta(days=1)).date().isoformat()
    for line, g in df.groupby("line_id"):
        s = g.set_index("period")["y"].sort_index()
        first = s.index.min()
        idx = pd.date_range(first, last_complete, freq="D")
        s = s.reindex(idx).fillna(0.0)          # a day inside the observed span without runs produced 0
        if history_days:
            s = s.iloc[-history_days:]
        if len(s) < 35 or s.sum() <= 0:
            out["lines"][line] = {"insufficient": f"{len(s)} days of history (need ≥ 35 with output)"}
            continue
        y = s.to_numpy(dtype=float)
        dates = s.index
        pl = pdt[pdt["line_id"] == line].set_index("day")["minutes"] if len(pdt) else pd.Series(dtype=float)
        dt_hist = pl.reindex(dates).fillna(0.0).to_numpy()
        fut_days = pd.date_range(last_complete + pd.Timedelta(days=1), periods=horizon, freq="D")
        dt_fut = pl.reindex(fut_days).fillna(0.0).to_numpy()
        bt = _backtest(y, dates, dt_hist, horizon, origins)
        cands = {k: v for k, v in bt["metrics"].items() if v["mase"] is not None and not v["failed_origins"]}
        if not cands:
            cands = {k: v for k, v in bt["metrics"].items() if v["mae"] is not None}
        if not cands:
            out["lines"][line] = {"insufficient": "backtest impossible (history too short)"}
            continue
        order = ["seasonal_naive", "regression_dow_trend_downtime", "holt_winters_ets"]   # tie-break: simpler first
        best = min(cands, key=lambda k: (cands[k]["mase"] if cands[k]["mase"] is not None else cands[k]["mae"], order.index(k)))
        if best == "seasonal_naive":
            fc = _fc_seasonal_naive(y, horizon)
        elif best == "holt_winters_ets":
            fc = _fc_ets(y, horizon)
        else:
            fc = _fc_regression(y, dates, horizon, dt_hist, dt_fut)
        fc = np.clip(fc, 0, None)
        err = np.asarray(bt["errors"][best])
        q = {k: float(np.quantile(err, v)) for k, v in (("lo80", 0.10), ("hi80", 0.90), ("lo95", 0.025), ("hi95", 0.975))} \
            if err.size >= 10 else None
        rows = []
        for d, f, dm in zip(fut_days, fc, dt_fut):
            r = {"date": d.date().isoformat(), "forecast": rnd(f, 1), "planned_downtime_min": rnd(dm, 1)}
            if q:
                r.update(lo80=rnd(max(0.0, f + q["lo80"]), 1), hi80=rnd(f + q["hi80"], 1),
                         lo95=rnd(max(0.0, f + q["lo95"]), 1), hi95=rnd(f + q["hi95"], 1))
            rows.append(r)
        out["lines"][line] = {"model": best, "backtest": {"origins": bt["origins"], "metrics": bt["metrics"]},
                              "forecast": rows, "history_days": int(len(y)),
                              "history_tail": [{"date": d.date().isoformat(), "actual": rnd(v, 1)} for d, v in zip(dates[-42:], y[-42:])],
                              "interval_method": (f"empirical quantiles of {err.size} pooled backtest errors" if q else
                                                  "not available (fewer than 10 backtest errors)"),
                              "planned_downtime_known": bool(np.any(dt_fut > 0)),
                              "last_actual_day": dates[-1].date().isoformat()}
    return out


@guarded("production_forecast")
def production_forecast(ctx: Any, params: ForecastParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``production_forecast`` tool."""
    p = params if isinstance(params, ForecastParams) else ForecastParams.model_validate(params)
    acc = resolve_access(ctx)
    ev = EvidenceBuilder("production_forecast", acc.version)
    with acc.connect() as con:
        as_of, _ = acc.as_of(con)
        if as_of is None:
            return ToolResult(tool="production_forecast", status="insufficient", summary="no data (as_of unknown)")
        fc = forecast_lines(con, acc, as_of, p.line, p.horizon_days, p.output_measure, p.backtest_origins, p.history_days)
    if "insufficient" in fc:
        msg = f"production forecast not possible: {fc['insufficient']}"
        return ToolResult(tool="production_forecast", status="insufficient", summary=msg,
                          findings=[finding(msg, FindingStatus.insufficient)])
    from nexus.analytics.kpi import to_tool_result  # noqa: PLC0415

    kids = list(ev.absorb(to_tool_result(fc["kpi"], warehouse_version=acc.version).evidence).values())
    findings, charts, warnings = [], [], list(fc["warnings"])
    for line, r in sorted(fc["lines"].items()):
        if "insufficient" in r:
            findings.append(finding(f"{line}: forecast not possible — {r['insufficient']}", FindingStatus.insufficient, kids[:1]))
            continue
        m = r["backtest"]["metrics"][r["model"]]
        bid = ev.computation(
            f"Backtest of daily output models for {line}",
            "rolling-origin backtest (origins every H days, horizon H); MAE; MAPE over non-zero actual days; "
            "MASE = MAE / mean|y_t − y_{t−7}| of the training part; model with the lowest mean MASE is selected "
            "(ties → simpler model)", {"line": line, "origins": r["backtest"]["origins"], "horizon_days": p.horizon_days},
            r["backtest"]["metrics"])
        fid = ev.computation(f"Output forecast for {line} ({r['model']})",
                             f"{r['model']}; prediction intervals: {r['interval_method']}; days in {fc['timezone']}; "
                             "planned downtime after as_of: " + ("from recorded planned downtime" if r["planned_downtime_known"]
                                                                 else "none recorded (assumed 0)"),
                             {"line": line, "history_days": r["history_days"], "measure": p.output_measure}, r["forecast"],
                             preview=r["forecast"])
        total = sum(x["forecast"] or 0 for x in r["forecast"])
        findings.append(finding(
            f"{line}: forecast {total:,.0f} {p.output_measure} units over the next {p.horizon_days} days ({r['forecast'][0]['date']}"
            f"..{r['forecast'][-1]['date']}) with {r['model']} (backtest MASE {m['mase']}, MAPE {m['mape_pct']}%)",
            FindingStatus.inferred, [fid, bid] + kids[:1], None,
            "Forecast — not an observation; intervals are empirical backtest error quantiles."))
        data_rows = [{"date": h["date"], "actual": h["actual"]} for h in r["history_tail"]] + \
                    [{"date": x["date"], "forecast": x["forecast"], "lo80": x.get("lo80"), "hi80": x.get("hi80"),
                      "lo95": x.get("lo95"), "hi95": x.get("hi95")} for x in r["forecast"]]
        if len(charts) < 6:
            charts.append({"type": "line", "title": f"{line} daily {p.output_measure} output: history and forecast", "x": "date",
                           "y": ["actual", "forecast"], "unit": "units", "data": data_rows, "series": [],
                           "evidence_ids": [fid, bid],
                           "annotations": [{"kind": "forecast", "x0": r["forecast"][0]["date"], "x1": r["forecast"][-1]["date"],
                                            "band": ["lo80", "hi80"], "label": "80% interval"},
                                           {"kind": "cursor", "x": r["forecast"][0]["date"], "label": "forecast start"}],
                           "point_evidence": {}})
    data = {"as_of": _jsonable(as_of), "timezone": fc["timezone"], "first_forecast_day": fc.get("first_forecast_day"),
            "measure": p.output_measure, "lines": fc["lines"], "advisory": True}
    ok = any("insufficient" not in r for r in fc["lines"].values())
    return ToolResult(tool="production_forecast", status="ok" if ok else "insufficient",
                      summary="; ".join(f.claim for f in findings[:3]), data=_jsonable(data), evidence=ev.items,
                      findings=findings, warnings=warnings + (fc["kpi"].warnings or []), charts=charts,
                      coverage={"lines": len(fc["lines"]), **(fc["kpi"].coverage or {})})


# =========================================================================== quality_risk


class QualityRiskParams(BaseModel):
    """Parameters of the ``quality_risk`` tool."""

    group_by: Literal["material_lot", "supplier", "line_id", "product_id", "batch_id", "inspector"] = "material_lot"
    peer_by: Literal["auto", "line_id", "product_id", "supplier", "none"] = Field(
        default="auto", description="peer group for the prior and the comparison rate (auto: line_id unless grouping by line)")
    line: list[str] | None = None
    product: list[str] | None = None
    supplier: list[str] | None = None
    start: datetime | None = None
    end: datetime | None = None
    time_expression: str | None = None
    min_inspected: float = Field(default=50.0, ge=0, description="groups with fewer inspected units are reported, not flagged")
    min_relative_excess: float = Field(default=0.25, ge=0, description="practical-significance margin over the peer rate")
    top_k: int = Field(default=20, ge=1, le=500)

    @field_validator("line", "product", "supplier", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _lst(v)


def fit_beta_binomial(d: Sequence[float], n: Sequence[float]) -> dict[str, Any]:
    """Empirical-Bayes Beta prior by marginal Beta-Binomial maximum likelihood (α + β capped at 1e6:
    no over-dispersion ⇒ the prior collapses to the pooled rate)."""
    d = np.asarray(d, dtype=float)
    n = np.asarray(n, dtype=float)
    pooled = d.sum() / n.sum() if n.sum() > 0 else 0.0
    if len(d) < 3 or pooled <= 0 or pooled >= 1:
        a = max(pooled, 1e-6) * 2.0
        return {"alpha": a, "beta": max(2.0 - a, 1e-6), "pooled_rate": pooled, "method": "weak prior (≤2 groups or degenerate)"}
    from scipy.special import betaln, gammaln  # noqa: PLC0415

    def nll(th: np.ndarray) -> float:
        m = 1 / (1 + math.exp(-th[0]))
        s = min(math.exp(th[1]), 1e6)
        a, b = m * s, (1 - m) * s
        return -float(np.sum(gammaln(n + 1) - gammaln(d + 1) - gammaln(n - d + 1) + betaln(d + a, n - d + b) - betaln(a, b)))

    x0 = np.array([math.log(pooled / (1 - pooled)), math.log(100.0)])
    res = optimize.minimize(nll, x0, method="Nelder-Mead", options={"maxiter": 4000, "xatol": 1e-7, "fatol": 1e-9})
    m = 1 / (1 + math.exp(-res.x[0]))
    s = min(math.exp(res.x[1]), 1e6)
    return {"alpha": m * s, "beta": (1 - m) * s, "prior_mean": m, "prior_strength": s, "pooled_rate": pooled,
            "method": "beta-binomial marginal MLE", "converged": bool(res.success)}


def _window_from(p: Any, as_of: datetime | None) -> tuple[datetime | None, datetime | None, str | None]:
    from .stats import _window  # noqa: PLC0415

    return _window(p, as_of)


@guarded("quality_risk")
def quality_risk(ctx: Any, params: QualityRiskParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``quality_risk`` tool."""
    p = params if isinstance(params, QualityRiskParams) else QualityRiskParams.model_validate(params)
    acc = resolve_access(ctx)
    ev = EvidenceBuilder("quality_risk", acc.version)
    with acc.connect() as con:
        as_of, _ = acc.as_of(con)
        qcols, bcols = table_columns(con, "quality_inspection"), table_columns(con, "product_batch")
        if not qcols or not {"defect_qty", "inspected_qty"} <= qcols:
            msg = "quality_inspection with defect_qty and inspected_qty is required"
            return ToolResult(tool="quality_risk", status="insufficient", summary=msg, findings=[finding(msg, FindingStatus.insufficient)])
        start, end, wlabel = _window_from(p, as_of)
        bsel = [c for c in ("material_lot", "supplier", "line_id", "product_id", "run_id") if c in bcols]
        jb = (f"LEFT JOIN (SELECT batch_id, {', '.join(qident(c) for c in bsel)}, _record_id AS batch_record_id, "
              f"_source_id AS batch_source_id, _source_file AS batch_source_file, _source_sheet AS batch_source_sheet, "
              f"_source_row AS batch_source_row FROM main.product_batch WHERE {not_dup(bcols)}) b ON b.batch_id = q.batch_id") \
            if bcols and "batch_id" in qcols and "batch_id" in bcols else ""
        cols = ["q.inspection_id" if "inspection_id" in qcols else "NULL AS inspection_id",
                "q.batch_id" if "batch_id" in qcols else "NULL AS batch_id",
                "q.inspected_ts" if "inspected_ts" in qcols else "NULL AS inspected_ts",
                "q.inspected_qty", "q.defect_qty",
                "q.inspector" if "inspector" in qcols else "NULL AS inspector"]
        cols += [f"b.{qident(c)}" for c in bsel] if jb else []
        cols += [f"b.batch_{c}" for c in ("record_id", "source_id", "source_file", "source_sheet", "source_row")] if jb else []
        cols += [f"q.{qident(c)}" for c in LINEAGE if c in qcols]
        conds, args = [not_dup(qcols, "q")], []
        if start and "inspected_ts" in qcols:
            conds.append("q.inspected_ts >= ?")
            args.append(start)
        if end and "inspected_ts" in qcols:
            conds.append("q.inspected_ts < ?")
            args.append(end)
        for key, vals in (("line_id", p.line), ("product_id", p.product), ("supplier", p.supplier)):
            if vals:
                if not jb or key not in bsel:
                    return ToolResult(tool="quality_risk", status="insufficient",
                                      summary=f"filter on {key} needs product_batch.{key}")
                conds.append(f"b.{qident(key)} IN ({_in(len(vals))})")
                args += vals
        sql = f"SELECT {', '.join(cols)} FROM main.quality_inspection q {jb} WHERE {' AND '.join(conds)}"
        df = con.execute(sql, args).df()
        defects = pd.DataFrame()
        dcols = table_columns(con, "defect")
        if dcols and {"inspection_id", "defect_type"} <= dcols and "inspection_id" in qcols:
            cnt = "coalesce(count, 1)" if "count" in dcols else "1"
            defects = con.execute(f"SELECT inspection_id, defect_type, {cnt} AS cnt, "
                                  f"{', '.join(qident(c) for c in LINEAGE if c in dcols)} FROM main.defect WHERE {not_dup(dcols)}").df()
    gcol = p.group_by
    if gcol not in df.columns:
        msg = f"grouping column {gcol} is not available (needs product_batch.{gcol})"
        return ToolResult(tool="quality_risk", status="insufficient", summary=msg, findings=[finding(msg, FindingStatus.insufficient)])
    peer = p.peer_by
    if peer == "auto":
        peer = "line_id" if gcol != "line_id" and "line_id" in df.columns else "none"
    if peer != "none" and (peer not in df.columns or peer == gcol):
        peer = "none"
    n0 = len(df)
    df["inspected_qty"] = pd.to_numeric(df["inspected_qty"], errors="coerce")
    df["defect_qty"] = pd.to_numeric(df["defect_qty"], errors="coerce")
    bad = df["inspected_qty"].isna() | (df["inspected_qty"] <= 0) | df["defect_qty"].isna() | (df["defect_qty"] < 0) \
        | (df["defect_qty"] > df["inspected_qty"])
    no_group = df[gcol].isna()
    excluded = {"invalid_quantities": int(bad.sum()), f"no_{gcol}": int((~bad & no_group).sum())}
    df = df[~bad & ~no_group].copy()
    warnings = [f"{v} inspection rows excluded ({k})" for k, v in excluded.items() if v]
    if df.empty:
        msg = "no inspections with valid quantities in scope"
        return ToolResult(tool="quality_risk", status="insufficient", summary=msg, warnings=warnings,
                          findings=[finding(msg, FindingStatus.insufficient)])
    df["_peer"] = df[peer].fillna("(unknown)").astype(str) if peer != "none" else "all"
    df[gcol] = df[gcol].astype(str)
    g = df.groupby(gcol).agg(defects=("defect_qty", "sum"), inspected=("inspected_qty", "sum"),
                             inspections=("defect_qty", "size"), first=("inspected_ts", "min"),
                             last=("inspected_ts", "max")).reset_index()
    # peer of a group = the peer with most inspected units (reported when mixed)
    pg = df.groupby([gcol, "_peer"])["inspected_qty"].sum().reset_index().sort_values([gcol, "inspected_qty"], ascending=[True, False])
    major = pg.drop_duplicates(gcol).set_index(gcol)["_peer"]
    mixed = pg.groupby(gcol).size()
    g["peer"] = g[gcol].map(major)
    g["peer_mixed"] = g[gcol].map(mixed) > 1
    extra = [c for c in ("supplier", "line_id", "product_id") if c in df.columns and c != gcol]
    for c in extra:
        g[c] = g[gcol].map(df.groupby(gcol)[c].agg(lambda s: ", ".join(sorted({str(x) for x in s.dropna()})[:5])))
    priors: dict[str, dict[str, Any]] = {}
    for peer_v, gg in g.groupby("peer"):
        fit = fit_beta_binomial(gg["defects"], gg["inspected"]) if len(gg) >= 3 else None
        if fit is None:
            fit = fit_beta_binomial(g["defects"], g["inspected"])
            fit["method"] += " (pooled over all groups: < 3 groups in peer)"
        priors[str(peer_v)] = fit
    rows = []
    peer_tot = g.groupby("peer")[["defects", "inspected"]].sum()
    for r in g.to_dict("records"):
        pr = priors[str(r["peer"])]
        a, b = pr["alpha"] + r["defects"], pr["beta"] + r["inspected"] - r["defects"]
        post = a / (a + b)
        lo, hi = sps.beta.ppf([0.025, 0.975], a, b)
        tot = peer_tot.loc[r["peer"]]
        pbar = float(tot["defects"] / tot["inspected"])
        loo_n = float(tot["inspected"] - r["inspected"])
        pbar_loo = float((tot["defects"] - r["defects"]) / loo_n) if loo_n > 0 else None
        ucl = pbar + 3 * math.sqrt(pbar * (1 - pbar) / r["inspected"]) if 0 < pbar < 1 else None
        rate = r["defects"] / r["inspected"]
        eligible = r["inspected"] >= p.min_inspected
        excess = pbar_loo is not None and lo > pbar_loo * (1 + p.min_relative_excess)
        viol = ucl is not None and rate > ucl
        pval = float(sps.binomtest(int(round(r["defects"])), int(round(r["inspected"])), pbar_loo, alternative="greater").pvalue) \
            if pbar_loo is not None and 0 < pbar_loo < 1 and r["inspected"] >= 1 else None
        rows.append({gcol: r[gcol], "peer": r["peer"], "peer_mixed": bool(r["peer_mixed"]),
                     **{c: r.get(c) for c in extra}, "inspections": int(r["inspections"]),
                     "inspected": rnd(r["inspected"], 1), "defects": rnd(r["defects"], 1), "defect_rate": rnd(rate, 5),
                     "posterior_mean": rnd(post, 5), "credible_95": [rnd(lo, 5), rnd(hi, 5)],
                     "peer_rate": rnd(pbar, 5), "peer_rate_excluding_group": rnd(pbar_loo, 5),
                     "relative_risk": rnd(post / pbar_loo, 3) if pbar_loo else None, "pchart_ucl": rnd(ucl, 5),
                     "pchart_violation": bool(viol), "credible_excess": bool(excess), "binomial_p": pval,
                     "flagged": bool(eligible and excess),
                     "eligible": bool(eligible), "first_inspection": _jsonable(r["first"]), "last_inspection": _jsonable(r["last"])})
    for r, adj in zip(rows, bh_adjust([r["binomial_p"] if r["eligible"] else None for r in rows])):
        r["binomial_p_bh"] = rnd(adj, 6) if adj is not None else None
        r["binomial_p"] = rnd(r["binomial_p"], 6) if r["binomial_p"] is not None else None
        r["flagged"] = bool(r["flagged"] and adj is not None and adj < 0.05)
    rows.sort(key=lambda x: (not x["flagged"], -(x["relative_risk"] or 0), -(x["posterior_mean"] or 0)))
    flagged = [r for r in rows if r["flagged"]]
    pid = ev.computation(
        f"Beta-Binomial empirical-Bayes defect-rate model by {gcol} (peer: {peer})",
        "per peer group: Beta(α, β) fitted by beta-binomial marginal MLE over its groups; posterior Beta(α+d, β+n−d); "
        "95% equal-tailed credible interval; p-chart UCL = p̄ + 3√(p̄(1−p̄)/n) with p̄ = peer pooled rate; "
        f"flag = n ≥ {p.min_inspected:g} AND lower credible bound > (1 + {p.min_relative_excess:g}) × peer rate excluding "
        "the group AND one-sided exact binomial test vs that rate significant after Benjamini–Hochberg (q < 0.05)",
        {"group_by": gcol, "peer_by": peer, "window": {"start": start, "end": end, "label": wlabel}, "excluded": excluded,
         "groups": len(rows)},
        {"priors": priors, "flagged": [r[gcol] for r in flagged]}, sql=sql, preview=rows[:20], row_count=n0)
    findings: list[Finding] = []
    for r in rows[: p.top_k]:
        r["evidence_ids"] = [pid]
    for r in flagged[: p.top_k]:
        sub = df[df[gcol] == r[gcol]]
        qid = ev.records("quality_inspection", sub, f"inspections of {gcol} {r[gcol]}",
                         preview_cols=["inspection_id", "batch_id", "inspected_ts", "inspected_qty", "defect_qty"])
        brows = sub.dropna(subset=["batch_record_id"]).rename(columns={
            "batch_record_id": "_record_id", "batch_source_id": "_source_id", "batch_source_file": "_source_file",
            "batch_source_sheet": "_source_sheet", "batch_source_row": "_source_row"}) if "batch_record_id" in sub else pd.DataFrame()
        bid = ev.records("product_batch", brows.loc[:, ~brows.columns.duplicated()] if len(brows) else brows,
                         f"batches of {gcol} {r[gcol]}", preview_cols=["batch_id"] + extra) if len(brows) else None
        dom = None
        if not defects.empty:
            dsub = defects[defects["inspection_id"].isin(sub["inspection_id"])]
            peer_ins = df[df["_peer"] == r["peer"]]["inspection_id"]
            dpeer = defects[defects["inspection_id"].isin(peer_ins) & ~defects["inspection_id"].isin(sub["inspection_id"])]
            if len(dsub):
                share = dsub.groupby("defect_type")["cnt"].sum().sort_values(ascending=False)
                pshare = dpeer.groupby("defect_type")["cnt"].sum() if len(dpeer) else pd.Series(dtype=float)
                dom = [{"defect_type": k, "count": rnd(v, 1), "share": rnd(v / share.sum(), 4),
                        "peer_share": rnd(pshare.get(k, 0) / pshare.sum(), 4) if pshare.sum() else None}
                       for k, v in share.head(3).items()]
                r["dominant_defects"] = dom
                did = ev.records("defect", dsub, f"defects recorded for {gcol} {r[gcol]}",
                                 preview_cols=["inspection_id", "defect_type", "cnt"])
            else:
                did = None
        else:
            did = None
        r["evidence_ids"] = [e for e in (pid, qid, bid, did) if e]
        ctxt = ", ".join(f"{c} {r[c]}" for c in extra if r.get(c))
        claim = (f"{gcol} {r[gcol]}" + (f" ({ctxt})" if ctxt else "") +
                 f": defect rate {100 * r['defect_rate']:.2f}% ({r['defects']:g}/{r['inspected']:g} units, {r['inspections']} "
                 f"inspections) vs {100 * (r['peer_rate_excluding_group'] or 0):.2f}% for the rest of its peer group {r['peer']}; "
                 f"posterior {100 * r['posterior_mean']:.2f}% [95% CrI {100 * r['credible_95'][0]:.2f}–{100 * r['credible_95'][1]:.2f}%]"
                 + ("; above the p-chart UCL" if r["pchart_violation"] else "")
                 + "; exact binomial test vs the peer rate " + (f"q={r['binomial_p_bh']:.2g}" if r["binomial_p_bh"] >= 1e-6
                                                                    else "q<1e-6") + " (BH)")
        if dom:
            claim += f"; dominant defect '{dom[0]['defect_type']}' ({100 * dom[0]['share']:.0f}% of its defects" + (
                f" vs {100 * dom[0]['peer_share']:.0f}% in the peer group)" if dom[0]["peer_share"] is not None else ")")
        findings.append(finding(claim, FindingStatus.inferred, r["evidence_ids"], CauseBasis.statistical, ASSOCIATION_NOTE))
    if not flagged:
        findings.append(finding(f"No {gcol} has a defect rate credibly and significantly above its peer group "
                                f"({len(rows)} groups, n ≥ {p.min_inspected:g} units required).", FindingStatus.verified, [pid]))
    chart_rows = rows[: min(25, p.top_k)]
    chart = {"type": "bar", "title": f"Defect rate by {gcol} (posterior mean, 95% credible interval)", "x": gcol,
             "y": ["posterior_mean", "defect_rate"], "unit": "fraction",
             "data": [{gcol: r[gcol], "posterior_mean": r["posterior_mean"], "defect_rate": r["defect_rate"],
                       "ci_low": r["credible_95"][0], "ci_high": r["credible_95"][1], "flagged": r["flagged"]} for r in chart_rows],
             "series": [], "evidence_ids": [pid], "annotations": [{"kind": "threshold", "y": rows[0]["peer_rate"],
                                                                  "label": f"peer rate ({rows[0]['peer']})"}] if rows else [],
             "point_evidence": {str(i): r.get("evidence_ids", [pid])[:2] for i, r in enumerate(chart_rows)}}
    data = {"group_by": gcol, "peer_by": peer, "groups": rows[: p.top_k], "group_count": len(rows),
            "flagged": [r[gcol] for r in flagged], "priors": priors, "window": {"start": _jsonable(start), "end": _jsonable(end),
                                                                                 "label": wlabel}, "as_of": _jsonable(as_of)}
    return ToolResult(tool="quality_risk", status="ok", summary=findings[0].claim, data=_jsonable(data), evidence=ev.items,
                      findings=findings, warnings=warnings, charts=[chart],
                      coverage={"inspections_in_scope": n0, "inspections_used": int(len(df)), "excluded": excluded,
                                "duplicates_excluded": True})


# =========================================================================== order_delay_risk


class OrderDelayParams(BaseModel):
    """Parameters of the ``order_delay_risk`` tool."""

    horizon_days: int = Field(default=14, ge=1, le=90, description="open orders due within N days of as_of (+ overdue)")
    product: list[str] | None = None
    customer: list[str] | None = None
    production_assumption: Literal["auto", "scheduled", "forecast", "none"] = Field(
        default="auto", description="expected production: scheduled future runs, the output forecast × product mix, or none")
    production_lead_days: int = Field(default=1, ge=0, le=14,
                                      description="production of day d can ship from day d + lead")
    reserve_safety_stock: bool = Field(default=False, description="keep safety stock out of the available quantity")
    mix_days: int = Field(default=28, ge=7, le=180, description="product-mix window for allocating line forecasts")
    top_k: int = Field(default=50, ge=1, le=1000)

    @field_validator("product", "customer", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _lst(v)


CLOSED_STATUS_TOKENS = ("ship", "deliver", "closed", "cancel", "complete", "invoice", "done", "fulfil", "fulfill")


def _is_open(status: Any) -> bool:
    if status is None or (isinstance(status, float) and math.isnan(status)):
        return True
    s = str(status).strip().lower()
    return not any(t in s for t in CLOSED_STATUS_TOKENS)


@guarded("order_delay_risk")
def order_delay_risk(ctx: Any, params: OrderDelayParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``order_delay_risk`` tool."""
    p = params if isinstance(params, OrderDelayParams) else OrderDelayParams.model_validate(params)
    acc = resolve_access(ctx)
    ev = EvidenceBuilder("order_delay_risk", acc.version)
    assumptions = [
        "open order = no ship_date and a status that is not shipped/delivered/closed/cancelled/completed/invoiced",
        "orders are served in due-date order (then order date, order id) from one pool per product (all warehouses)",
        "starting stock = latest inventory snapshot on or before as_of per warehouse; movements after the snapshot "
        "are not visible",
        f"production of day d is available for orders due from day d + {p.production_lead_days}",
        "safety stock is " + ("reserved (not available)" if p.reserve_safety_stock else "available for orders"),
    ]
    with acc.connect() as con:
        as_of, _ = acc.as_of(con)
        if as_of is None:
            return ToolResult(tool="order_delay_risk", status="insufficient", summary="no data (as_of unknown)")
        scols = table_columns(con, "sales_order")
        if not scols or not {"order_id", "product_id", "qty", "due_date"} <= scols:
            msg = "sales_order with order_id, product_id, qty and due_date is required"
            return ToolResult(tool="order_delay_risk", status="insufficient", summary=msg,
                              findings=[finding(msg, FindingStatus.insufficient)])
        from nexus.analytics.kpi import data_timezone  # noqa: PLC0415

        tz = data_timezone(con)
        today = pd.Timestamp(_local_as_of(as_of, tz)).normalize()
        assumptions.append(f"today = {today.date()} (as_of {as_of:%Y-%m-%d %H:%M} UTC in {tz or 'UTC'}); "
                           "an order due before today is overdue")
        opt = [c for c in ("customer_id", "order_date", "ship_date", "status", "unit_price", "currency",
                           "late_penalty_per_day") if c in scols]
        conds, args = [not_dup(scols), "due_date IS NOT NULL", "due_date <= ?"], [(today + pd.Timedelta(days=p.horizon_days)).date()]
        if "ship_date" in scols:
            conds.append("ship_date IS NULL")
        if p.product:
            conds.append(f"product_id IN ({_in(len(p.product))})")
            args += p.product
        if p.customer and "customer_id" in scols:
            conds.append(f"customer_id IN ({_in(len(p.customer))})")
            args += p.customer
        orders = con.execute(f"SELECT order_id, product_id, qty, due_date, {', '.join(qident(c) for c in opt)}"
                             f"{', ' if opt else ''}{', '.join(qident(c) for c in LINEAGE if c in scols)} "
                             f"FROM main.sales_order WHERE {' AND '.join(conds)}", args).df()
        if "status" in orders:
            orders = orders[orders["status"].map(_is_open)]
        orders["due_date"] = pd.to_datetime(orders["due_date"])
        orders["qty"] = pd.to_numeric(orders["qty"], errors="coerce")
        icols = table_columns(con, "inventory_snapshot")
        inv = pd.DataFrame()
        if icols and {"product_id", "on_hand_qty", "snapshot_date"} <= icols and len(orders):
            prods = sorted(orders["product_id"].dropna().astype(str).unique())
            wh = "warehouse" if "warehouse" in icols else "'*'"
            ss = "safety_stock" if "safety_stock" in icols else "NULL"
            inv = con.execute(
                f"SELECT * FROM (SELECT product_id, {wh} AS warehouse, snapshot_date, on_hand_qty, {ss} AS safety_stock, "
                f"{', '.join(qident(c) for c in LINEAGE if c in icols)}, row_number() OVER (PARTITION BY product_id, {wh} "
                f"ORDER BY snapshot_date DESC) AS rn FROM main.inventory_snapshot WHERE {not_dup(icols)} AND snapshot_date <= ? "
                f"AND on_hand_qty IS NOT NULL AND product_id IN ({_in(len(prods))})) WHERE rn = 1",
                [today.date(), *prods]).df()
        # expected production per product and day
        prod_plan: dict[str, dict[str, Any]] = {}
        sched = pd.DataFrame()
        rcols = table_columns(con, "production_run")
        if rcols and {"product_id", "start_ts"} <= rcols and len(orders) and p.production_assumption in ("auto", "scheduled"):
            qcol = "planned_qty" if "planned_qty" in rcols else ("produced_qty" if "produced_qty" in rcols else None)
            if qcol:
                end_c = "coalesce(end_ts, start_ts)" if "end_ts" in rcols else "start_ts"
                sched = con.execute(f"SELECT product_id, line_id, {end_c} AS ts, {qcol} AS qty, "
                                    f"{', '.join(qident(c) for c in LINEAGE if c in rcols)} FROM main.production_run "
                                    f"WHERE {not_dup(rcols)} AND start_ts >= ? AND {qcol} IS NOT NULL", [as_of]).df()
        fc = None
        if p.production_assumption in ("auto", "forecast") and len(orders):
            fc = forecast_lines(con, acc, as_of, None, p.horizon_days + 7, "good")
            mix = pd.DataFrame()
            if rcols and {"product_id", "line_id", "start_ts"} <= rcols:
                gq = "good_qty" if "good_qty" in rcols else ("produced_qty" if "produced_qty" in rcols else None)
                if gq:
                    mix = con.execute(f"SELECT line_id, product_id, sum({gq}) AS q FROM main.production_run WHERE {not_dup(rcols)} "
                                      f"AND start_ts >= ? AND start_ts < ? GROUP BY ALL",
                                      [as_of - timedelta(days=p.mix_days), as_of]).df()
            fc["mix"] = mix
    if orders.empty:
        msg = f"no open orders due by {(today + pd.Timedelta(days=p.horizon_days)).date()}"
        return ToolResult(tool="order_delay_risk", status="ok", summary=msg, findings=[finding(msg, FindingStatus.verified)],
                          data={"orders": [], "assumptions": assumptions})
    horizon_days = pd.date_range(today, today + pd.Timedelta(days=p.horizon_days + 7), freq="D")
    results, findings, warnings = [], [], []
    totals = {"orders_at_risk": 0, "overdue_orders": 0, "qty_short": 0.0, "value_at_risk": {}, "penalty_exposure": {}}
    for prod, og in orders.sort_values(["due_date"] + (["order_date"] if "order_date" in orders else []) + ["order_id"]).groupby("product_id", sort=True):
        og = og.reset_index(drop=True)
        ivp = inv[inv["product_id"] == prod] if len(inv) else inv
        if ivp.empty:
            for r in og.to_dict("records"):
                oid = ev.records("sales_order", [r], f"sales order {r['order_id']}",
                                 preview_cols=["order_id", "customer_id", "product_id", "qty", "due_date", "status"])
                results.append({**_order_base(r, today), "risk": "unknown", "reason": "no inventory snapshot for the product",
                                "evidence_ids": [oid] if oid else []})
            warnings.append(f"{prod}: no inventory snapshot — delay risk unknown")
            continue
        on_hand = float(ivp["on_hand_qty"].sum())
        safety = float(pd.to_numeric(ivp["safety_stock"], errors="coerce").fillna(0).sum())
        start_stock = on_hand - (safety if p.reserve_safety_stock else 0.0)
        iid = ev.records("inventory_snapshot", ivp, f"latest stock of {prod}",
                         preview_cols=["warehouse", "snapshot_date", "on_hand_qty", "safety_stock"])
        # production per day (point and pessimistic)
        daily = pd.Series(0.0, index=horizon_days)
        daily_lo = pd.Series(0.0, index=horizon_days)
        basis, pid = "none", None
        sp = sched[sched["product_id"] == prod] if len(sched) else sched
        if p.production_assumption in ("auto", "scheduled") and len(sp):
            ts = pd.to_datetime(sp["ts"])
            if tz:
                try:
                    ts = ts.dt.tz_localize("UTC").dt.tz_convert(ZoneInfo(tz)).dt.tz_localize(None)
                except Exception:
                    pass
            s = pd.Series(pd.to_numeric(sp["qty"], errors="coerce").to_numpy(), index=ts.dt.normalize()).groupby(level=0).sum()
            daily = daily.add(s.reindex(horizon_days).fillna(0.0), fill_value=0.0).reindex(horizon_days).fillna(0.0)
            daily_lo = daily.copy()
            basis = "scheduled production runs (planned quantity)"
            pid = ev.records("production_run", sp, f"scheduled runs of {prod} after as_of", preview_cols=["line_id", "ts", "qty"])
        elif fc is not None and "insufficient" not in fc and len(fc.get("mix", [])):
            mix = fc["mix"]
            used = []
            for line, lg in mix.groupby("line_id"):
                tot = float(lg["q"].sum())
                share = float(lg.loc[lg["product_id"] == prod, "q"].sum()) / tot if tot > 0 else 0.0
                lf = fc["lines"].get(line)
                if share <= 0 or not lf or "insufficient" in lf:
                    continue
                fser = pd.Series({pd.Timestamp(x["date"]): x["forecast"] or 0.0 for x in lf["forecast"]})
                lser = pd.Series({pd.Timestamp(x["date"]): x.get("lo80", x["forecast"]) or 0.0 for x in lf["forecast"]})
                daily = daily.add(fser.reindex(horizon_days).fillna(0.0) * share, fill_value=0.0)
                daily_lo = daily_lo.add(lser.reindex(horizon_days).fillna(0.0) * share, fill_value=0.0)
                used.append({"line_id": line, "share": rnd(share, 4), "model": lf["model"]})
            if used:
                basis = "line output forecast × product share of the last " f"{p.mix_days} days"
                first_fc = pd.Timestamp(fc.get("first_forecast_day")) if fc.get("first_forecast_day") else today
                pid = ev.computation(f"Expected production of {prod}", "Σ_lines forecast_line(day) × share(line, product); "
                                     "pessimistic = lower 80% bound", {"lines": used, "first_forecast_day": first_fc.date().isoformat()},
                                     [{"date": d.date().isoformat(), "point": rnd(v, 1), "lo80": rnd(daily_lo[d], 1)}
                                      for d, v in daily.items()][:30])
        cum_prod = daily.cumsum()
        cum_lo = daily_lo.cumsum()

        def avail_by(due: pd.Timestamp, lo: bool = False) -> float:
            last = due - pd.Timedelta(days=p.production_lead_days)
            c = cum_lo if lo else cum_prod
            c = c[c.index <= last]
            return start_stock + (float(c.iloc[-1]) if len(c) else 0.0)

        cum = 0.0
        for r in og.to_dict("records"):
            qty = float(r["qty"]) if r["qty"] is not None and not pd.isna(r["qty"]) else 0.0
            cum += qty
            due = pd.Timestamp(r["due_date"])
            av = avail_by(max(due, today))
            av_lo = avail_by(max(due, today), lo=True)
            short = max(0.0, min(qty, cum - av))
            short_lo = max(0.0, min(qty, cum - av_lo))
            overdue = due < today
            ready = None
            for d in horizon_days:
                if d >= due and avail_by(d) >= cum:
                    ready = d
                    break
            risk = "overdue" if overdue else ("at_risk" if short > 0 else ("at_risk_pessimistic" if short_lo > 0 else "covered"))
            price = r.get("unit_price")
            price = None if price is None or pd.isna(price) else float(price)
            item = {**_order_base(r, today), "cumulative_demand": rnd(cum, 1), "projected_available": rnd(av, 1),
                    "projected_available_pessimistic": rnd(av_lo, 1), "shortfall_qty": rnd(short, 1),
                    "shortfall_qty_pessimistic": rnd(short_lo, 1), "risk": risk, "production_basis": basis,
                    "starting_stock": rnd(start_stock, 1), "value": rnd(qty * price, 2) if price is not None else None,
                    "shortfall_value": rnd(short * price, 2) if price is not None else None}
            delay = None
            if overdue:
                delay = (max(ready, today) - due).days if ready is not None else None
                item["days_overdue"] = (today - due).days
            elif short > 0:
                delay = (ready - due).days if ready is not None else None
            item["est_ready_date"] = ready.date().isoformat() if ready is not None else None
            item["est_delay_days"] = delay
            if risk in ("overdue", "at_risk") and ready is None:
                item["est_delay_note"] = "availability does not catch up within the projection horizon"
            pen = r.get("late_penalty_per_day")
            if risk in ("overdue", "at_risk"):
                if pen is not None and not pd.isna(pen) and delay is not None:
                    item["penalty_exposure"] = rnd(float(pen) * delay, 2)
                else:
                    item["penalty_exposure"] = None
                    item["missing_inputs"] = [x for x in (("late_penalty_per_day" if pen is None or pd.isna(pen) else None),
                                                          ("delay estimate" if delay is None else None)) if x]
            oid = ev.records("sales_order", [r], f"sales order {r['order_id']}",
                             preview_cols=["order_id", "customer_id", "product_id", "qty", "due_date", "status"]) \
                if risk != "covered" else None
            item["evidence_ids"] = [e for e in (oid, iid, pid) if e]
            results.append(item)
            if risk in ("overdue", "at_risk"):
                cur = r.get("currency") or ""
                cur = "" if pd.isna(cur) else str(cur)
                totals["orders_at_risk"] += 1
                totals["overdue_orders"] += risk == "overdue"
                totals["qty_short"] += short if risk == "at_risk" else qty
                if price is not None:
                    totals["value_at_risk"][cur] = totals["value_at_risk"].get(cur, 0.0) + qty * price
                if item.get("penalty_exposure"):
                    totals["penalty_exposure"][cur] = totals["penalty_exposure"].get(cur, 0.0) + item["penalty_exposure"]
    order_rank = {"overdue": 0, "at_risk": 1, "at_risk_pessimistic": 2, "unknown": 3, "covered": 4}
    results.sort(key=lambda x: (order_rank[x["risk"]], x["due_date"], x["order_id"]))
    for x in results[: p.top_k]:
        if x["risk"] == "overdue":
            findings.append(finding(
                f"Order {x['order_id']} ({x.get('customer_id')}, {x['product_id']}, {x['qty']:g} units) was due "
                f"{x['due_date']} and is not shipped ({x.get('days_overdue')} day(s) overdue as of {today.date()})",
                FindingStatus.verified, x["evidence_ids"]))
        elif x["risk"] == "at_risk":
            findings.append(finding(
                f"Order {x['order_id']} ({x.get('customer_id')}, {x['product_id']}, {x['qty']:g} units due {x['due_date']}) "
                f"is at risk: cumulative due-date demand {x['cumulative_demand']:g} exceeds projected availability "
                f"{x['projected_available']:g} (short {x['shortfall_qty']:g})"
                + (f"; estimated ready {x['est_ready_date']}" if x.get("est_ready_date") else ""),
                FindingStatus.inferred, x["evidence_ids"], None,
                "Projection under stated assumptions (potential exposure, not a realized delay)."))
    va = {k: rnd(v, 2) for k, v in totals["value_at_risk"].items()}
    head = (f"{totals['orders_at_risk']} open order(s) overdue or at risk ({totals['overdue_orders']} overdue) out of "
            f"{len(results)} open orders due by {(today + pd.Timedelta(days=p.horizon_days)).date()}"
            + (f"; order value {', '.join(f'{v:,.2f} {k}'.strip() for k, v in va.items())} (potential exposure)" if va else ""))
    findings.insert(0, finding(head, FindingStatus.inferred if totals["orders_at_risk"] - totals["overdue_orders"] else
                               FindingStatus.verified, sorted({e for x in results if x["risk"] in ("overdue", "at_risk")
                                                               for e in x["evidence_ids"]})[:12]))
    chart_rows = [x for x in results if x["risk"] != "covered"][:40]
    chart = {"type": "table", "title": "Open orders at risk", "x": None, "y": [],
             "data": [{k: x.get(k) for k in ("order_id", "customer_id", "product_id", "qty", "due_date", "risk", "shortfall_qty",
                                             "est_ready_date", "value")} for x in chart_rows],
             "series": [], "evidence_ids": [], "annotations": [],
             "point_evidence": {str(i): x["evidence_ids"][:1] for i, x in enumerate(chart_rows)}}
    data = {"as_of": _jsonable(as_of), "today": today.date().isoformat(), "timezone": tz or "UTC", "orders": results[: p.top_k],
            "open_orders": len(results), "totals": {**totals, "value_at_risk": va,
                                                     "penalty_exposure": {k: rnd(v, 2) for k, v in totals["penalty_exposure"].items()},
                                                     "qty_short": rnd(totals["qty_short"], 1)},
            "assumptions": assumptions, "value_semantics": "order value of overdue/at-risk orders = potential exposure, "
                                                           "not realized loss", "advisory": True}
    if fc is not None and "insufficient" in fc:
        warnings.append(f"production forecast unavailable ({fc['insufficient']}): no future production assumed")
    return ToolResult(tool="order_delay_risk", status="ok", summary=head, data=_jsonable(data), evidence=ev.items,
                      findings=findings, warnings=warnings, charts=[chart],
                      coverage={"open_orders": len(results), "products": int(orders["product_id"].nunique()),
                                "inventory_rows": int(len(inv)), "duplicates_excluded": True})


def _order_base(r: dict[str, Any], today: pd.Timestamp) -> dict[str, Any]:
    return {"order_id": str(r["order_id"]), "customer_id": r.get("customer_id"), "product_id": r["product_id"],
            "qty": rnd(r["qty"], 2), "due_date": pd.Timestamp(r["due_date"]).date().isoformat(), "status": r.get("status"),
            "unit_price": rnd(r.get("unit_price"), 4), "currency": r.get("currency")}


# =========================================================================== tool registration


@tool("failure_risk",
      "Per-equipment risk of a failure within the next H days (default 7) from an equipment-day panel (sensor features "
      "vs lagged robust baselines, maintenance history, age). Rolling-origin validation with an H-day gap compares "
      "base-rate, equipment-rate and Weibull-hazard baselines with logistic regression and LightGBM (PR-AUC, ROC-AUC, "
      "Brier, lift@10% with bootstrap CIs); ML scores are used only if they beat the baselines, probabilities only if "
      "calibration passes, otherwise ranks.", FailureRiskParams, category="analytics")
def failure_risk_tool(ctx: Any, params: FailureRiskParams) -> ToolResult:
    return failure_risk(ctx, params)


@tool("production_forecast",
      "Daily output forecast per production line: seasonal naive vs Holt-Winters ETS vs regression with day-of-week, "
      "trend and recorded planned downtime; model chosen by rolling-origin backtest (MASE, MAPE); empirical prediction "
      "intervals.", ForecastParams, category="analytics")
def production_forecast_tool(ctx: Any, params: ForecastParams) -> ToolResult:
    return production_forecast(ctx, params)


@tool("quality_risk",
      "Defect-rate risk by material lot, supplier, line or product: Beta-Binomial empirical-Bayes smoothing within peer "
      "groups (default same line), 95% credible intervals, p-chart violations and dominant defect types. Associations "
      "only, not causal proof.", QualityRiskParams, category="analytics")
def quality_risk_tool(ctx: Any, params: QualityRiskParams) -> ToolResult:
    return quality_risk(ctx, params)


@tool("order_delay_risk",
      "Open sales orders at risk of delay: projects per-product availability (latest stock + expected production from "
      "scheduled runs or the output forecast − earlier-due orders) and flags orders whose due-date demand exceeds it; "
      "lists quantities, values (potential exposure), estimated ready dates, assumptions and evidence.",
      OrderDelayParams, category="analytics")
def order_delay_risk_tool(ctx: Any, params: OrderDelayParams) -> ToolResult:
    return order_delay_risk(ctx, params)
