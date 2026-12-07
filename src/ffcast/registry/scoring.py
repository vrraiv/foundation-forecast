"""Scoring of the live record (PREREGISTRATION.md §9; Amendment 1 item 1.2; Amendment 2 items
2.3 and 2.4). Tables only, no interpretation.

Order of operations, none of which can be bypassed:

  1. `core.verify(paths)`: every ledger line must match its private files, else refused;
  2. `check_scoring_gate`: §9's threshold, counted as in Amendment 2 item 2.4.5. It reads which
     forecasts and outturns *exist* (finite values and target periods) and computes no error;
     below the threshold scoring is refused before any forecast is set against an outturn and
     before anything is written;
  3. `load_live_scored_frames` and `compute_live_tables`: the backtest's statistics and code
     (`ffcast.eval.scoring.pinball`, `pit_bins`, `dm_hln`, `mcs`), with the live record's rules:
     - point forecast = `q0.5` for every model, benchmark and combination (item 2.3); `combo_fm`
       is formed here as the equal-weight mean of its five members, only where all five exist;
     - no exclusion window and no pre/post weights-date split (§6, §9);
     - main tables: every `realtime` origin (late ones included) and only on-time `live` origins
       (§2); late `live` forecasts are scored separately in `scores_live_late` and listed in
       `late_live_origins`, never dropped silently;
     - `live` first releases take no lateness exclusion (item 2.4.2); `realtime` first releases
       flagged late by the outturn builder are excluded as in the backtest (§8);
     - levels-variant base observations matched by (origin, econ, target, input_mode) (2.4.3);
     - quarterly targets carry `n_target_periods` beside `n` and an overlap caveat (2.4.4);
     - Q5: relative RMSFE to the AR of the same mode with its sampling standard error, per target
       and horizon (`q5_per_target`) and pooled across targets after standardising each target by
       its AR RMSFE, with a moving-block (delete-b origins) jackknife standard error
       (`q5_pooled`); quarterly standard errors use 3h lags or blocks.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import Config, load_config
from ..eval.scoring import dm_hln, mcs, pinball, pit_bins
from . import core
from . import ledger as lg

MODES = core.MODES
OUTTURNS = ("first_release", "revised_12m")
STATIONARY = ("univariate", "multivariate")
OVERLAP_CAVEAT = (
    "origins sharing a target quarter are not independent; DM p-values and MCS membership "
    "overstate evidence; se_rel_rmsfe and se_pooled_rel_rmsfe allow for this with 3h-1 Bartlett "
    "lags and 3h-origin jackknife blocks, but remain noisy with few distinct quarters"
)
LIVE_FIRST_RELEASE_NOTE = (
    "live first releases are read from monthly registry snapshots and can already include a "
    "revision made within the same month (PREREGISTRATION.md §8)"
)
SCORES_COLS = [
    "econ",
    "target",
    "freq",
    "horizon",
    "model",
    "variant",
    "input_mode",
    "outturn",
    "n",
    "n_target_periods",
    "overlap_caveat",
    "first_release_note",
    "rmsfe",
    "mae",
    "bias",
    "wql",
    "coverage80",
    "n_vs_ar",
    "rel_rmsfe",
    "se_rel_rmsfe",
    "rel_mae",
    "dm_stat",
    "dm_p",
]
MCS_COLS = [
    "econ",
    "target",
    "freq",
    "horizon",
    "input_mode",
    "outturn",
    "model",
    "variant",
    "n",
    "n_target_periods",
    "overlap_caveat",
    "first_release_note",
    "mcs_p",
    "in_mcs90",
]
POOLED_COLS = [
    "pool",
    "horizon",
    "model",
    "variant",
    "input_mode",
    "outturn",
    "n_targets",
    "targets",
    "n_origins",
    "min_n_origins",
    "max_n_origins",
    "min_n_target_periods",
    "max_n_target_periods",
    "pooled_rel_rmsfe",
    "mean_rel_rmsfe",
    "se_pooled_rel_rmsfe",
    "overlap_caveat",
    "first_release_note",
]
Q5_COLS = [
    "econ",
    "target",
    "freq",
    "horizon",
    "model",
    "variant",
    "rel_rmsfe_live",
    "se_rel_rmsfe_live",
    "n_live",
    "n_target_periods_live",
    "rel_rmsfe_realtime",
    "se_rel_rmsfe_realtime",
    "n_realtime",
    "n_target_periods_realtime",
    "info_set_diff",
    "overlap_caveat",
    "first_release_note",
]
OUT_KEYS = ["input_mode", "econ", "target", "series_id", "target_period"]
CUM_KEYS = [
    "origin",
    "econ",
    "target",
    "input_mode",
    "series_id",
    "last_period",
    "target_period",
]
LATE_FR_COLS = [
    "econ",
    "target",
    "series_id",
    "freq",
    "n_first_releases",
    "n_late_excluded",
    "late_periods",
]


class ScoringRefusedError(RuntimeError):
    """The ledger does not verify, or §9's 12-origin threshold has not been reached."""


# ------------------------------------------------------------------ inputs


def _build_outturns(paths: core.Paths, cfg: Config) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The live outturn frames of `ffcast.registry.outturns` (imported lazily)."""
    from .outturns import build_registry_outturns

    return build_registry_outturns(paths, cfg)


def _run_entries(paths: core.Paths) -> list[dict]:
    return [e for e in lg.read(paths.ledger) if e.get("kind") == "run"]


def _read_manifest(odir: Path) -> dict:
    return json.loads((odir / "manifest.json").read_text(encoding="utf-8"))


def monthly_targets(cfg: Config) -> list[tuple[str, str]]:
    """Every configured, unblocked monthly target, in configuration order."""
    return [
        (e, t)
        for e in cfg.economies
        for t, spec in cfg.targets[e].items()
        if spec.freq == "M" and not spec.blocked
    ]


def _num(s: pd.Series) -> np.ndarray:
    return pd.to_numeric(s, errors="coerce").to_numpy(dtype=float)


# ------------------------------------------------------------------ gate


def check_scoring_gate(
    paths: core.Paths | None = None,
    cfg: Config | None = None,
    *,
    outturns: tuple[pd.DataFrame, pd.DataFrame] | None = None,
) -> dict:
    """Count, per monthly target, the origins that meet Amendment 2 item 2.4.5: the run was on
    time (§2), the target was not skipped in `live` mode, the AR benchmark has a finite
    horizon-1 `live` forecast for it, and that forecast's target period has a finite `live`
    first-release outturn. Ready when every monthly target has at least `min_origins` such
    origins (not necessarily the same ones). No forecast error is computed: forecasts and
    outturns are only checked for existence."""
    paths = paths or core.Paths()
    cfg = cfg or load_config()
    out_df = (outturns if outturns is not None else _build_outturns(paths, cfg))[0]
    have: set[tuple[str, str, str]] = set()
    if out_df is not None and len(out_df):
        o = out_df[out_df["input_mode"].astype(str) == "live"]
        fin = np.isfinite(_num(o["first_release"]))
        o = o[fin]
        have = set(
            zip(
                o["econ"].astype(str),
                o["target"].astype(str),
                o["period"].astype(str),
                strict=True,
            )
        )
    targets = monthly_targets(cfg)
    # §9 fixes the threshold at 12: a configuration value can raise it, never lower it
    min_origins = max(12, int(cfg.registry.get("first_scoring_min_origins", 12)))
    origins_by_target: dict[str, set[str]] = {f"{e}/{t}": set() for e, t in targets}
    entries = _run_entries(paths)
    for e in entries:
        odir = paths.origin_dir(e["origin"])
        try:
            man = _read_manifest(odir)
            st = pd.read_parquet(odir / "status.parquet")
            fc = pd.read_parquet(
                odir / "forecasts.parquet",
                columns=[
                    "econ",
                    "target",
                    "model",
                    "variant",
                    "input_mode",
                    "space",
                    "step",
                    "quantile",
                    "value",
                    "target_period",
                ],
            )
        except (OSError, ValueError, KeyError):
            continue
        if bool(man.get("late", False)):
            continue  # §2 / 2.4.5: a late run does not count
        st = st[st["input_mode"].astype(str) == "live"]
        fc = fc[
            (fc["input_mode"].astype(str) == "live")
            & (fc["model"] == "ar")
            & (fc["variant"] == "univariate")
            & (fc["space"] == "transformed")
            & (pd.to_numeric(fc["step"], errors="coerce") == 1)
            & np.isclose(_num(fc["quantile"]), 0.5)
        ]
        fc = fc[np.isfinite(_num(fc["value"]))]
        for econ, target in targets:
            sel = st[(st["econ"] == econ) & (st["target"] == target)]
            # a skipped target has one status row with model "-" (backtest.panels_at_origin)
            if ((sel["status"] == "skipped") & (sel["model"] == "-")).any():
                continue
            ar = sel[(sel["model"] == "ar") & (sel["variant"] == "univariate")]
            if ar.empty or not (ar["status"] == "ok").all():
                continue
            f = fc[(fc["econ"] == econ) & (fc["target"] == target)]
            if any((econ, target, str(p)) in have for p in f["target_period"]):
                origins_by_target[f"{econ}/{target}"].add(str(e["origin"]))
    return {
        "ready": bool(targets) and all(len(v) >= min_origins for v in origins_by_target.values()),
        "min_origins": min_origins,
        "counts": {k: len(v) for k, v in origins_by_target.items()},
        "origins_by_target": {k: sorted(v) for k, v in origins_by_target.items()},
        "sealed_origins": len(entries),
    }


# ------------------------------------------------------------------ frames


def _origin_info(paths: core.Paths) -> pd.DataFrame:
    rows = []
    for e in _run_entries(paths):
        man = _read_manifest(paths.origin_dir(e["origin"]))
        rows.append(
            {
                "origin": str(e["origin"]),
                "run_date": man.get("run_date"),
                "late": bool(man.get("late", False)),
                "days_late": int(man.get("days_late", 0) or 0),
            }
        )
    return pd.DataFrame(rows, columns=["origin", "run_date", "late", "days_late"])


def _to_change(v: np.ndarray, a: np.ndarray, log_diff: np.ndarray) -> np.ndarray:
    """Levels to the change from the base level `a`: `100 * ln(v / a)` for log-difference
    targets, `v - a` for difference targets. A non-positive ratio has no log change and gives
    NaN; the log is only evaluated where it is defined, so no RuntimeWarning is raised."""
    v = np.asarray(v, dtype=float)
    a = np.broadcast_to(np.asarray(a, dtype=float).reshape(len(v), *([1] * (v.ndim - 1))), v.shape)
    ld = np.broadcast_to(log_diff.reshape(len(v), *([1] * (v.ndim - 1))), v.shape)
    with np.errstate(invalid="ignore"):
        ok = ld & np.isfinite(a) & np.isfinite(v) & (a > 0) & (v > 0)
    ratio = np.divide(v, a, out=np.ones_like(v), where=ok)
    logc = np.log(ratio, out=np.zeros_like(v), where=ok) * 100.0
    res = np.where(ld, np.nan, v - a)
    res[ok] = logc[ok]
    return res


def load_live_scored_frames(
    paths: core.Paths,
    cfg: Config,
    outturns: tuple[pd.DataFrame, pd.DataFrame],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Wide frames of every sealed origin, as `ffcast.eval.scoring.load_scored_frame`: one row
    per (origin, econ, target, model, variant, input_mode, step) with q0.1..q0.9, `mean`, the
    target period, both outturns and `late_run`; the cumulative (levels-variant) rows; and one
    row per origin (origin, run_date, late, days_late). Call only after the gate has passed."""
    out_df, cum = outturns
    info = _origin_info(paths)
    late = dict(zip(info["origin"], info["late"], strict=True))
    fparts, sparts = [], []
    for o in info["origin"]:
        odir = paths.origin_dir(o)
        f = pd.read_parquet(odir / "forecasts.parquet")
        s = pd.read_parquet(odir / "status.parquet")
        f["origin"] = o  # the sealed file belongs to this ledger origin
        s["origin"] = o
        f["late_run"] = late[o]
        fparts.append(f)
        sparts.append(s)
    if not fparts:
        return pd.DataFrame(), pd.DataFrame(), info
    fc = pd.concat(fparts, ignore_index=True)
    meta = pd.concat(sparts, ignore_index=True)
    fc = fc[np.isfinite(_num(fc["value"]))]
    keys = [
        "origin",
        "econ",
        "target",
        "freq",
        "model",
        "variant",
        "input_mode",
        "space",
        "step",
        "target_period",
        "series_id",
        "source_role",
        "late_run",
    ]
    wide = fc.pivot_table(index=keys, columns="quantile", values="value", aggfunc="first")
    wide.columns = [f"q{q:.1f}" for q in wide.columns]
    wide["mean"] = fc.groupby(keys)["mean"].first()
    wide = wide.reset_index()
    qcols = [c for c in wide.columns if c.startswith("q0.")]
    # base observation per (origin, econ, target, input_mode): Amendment 2 item 2.4.3
    meta = meta.assign(last_level=_num(meta["last_level"]))
    ll = meta[np.isfinite(meta["last_level"])].drop_duplicates(
        ["origin", "econ", "target", "input_mode"]
    )[["origin", "econ", "target", "input_mode", "last_period", "last_level"]]
    wide = wide.merge(ll, on=["origin", "econ", "target", "input_mode"], how="left")
    kinds = {(e, t): cfg.targets[e][t].transform for e in cfg.economies for t in cfg.targets[e]}
    wide["kind"] = [kinds[(e, t)] for e, t in zip(wide["econ"], wide["target"], strict=True)]
    lv = wide[wide["space"] == "level"].copy()
    tr = wide[wide["space"] == "transformed"].copy()
    cum_rows = pd.DataFrame()
    if not lv.empty:
        a = lv["last_level"].to_numpy(dtype=float)
        ld = (lv["kind"] == "log_diff").to_numpy()
        cumv = lv.copy()
        cumv[qcols] = _to_change(lv[qcols].to_numpy(dtype=float), a, ld)
        cumv["mean"] = _to_change(lv["mean"].to_numpy(dtype=float), a, ld)
        cumv["variant"] = cumv["variant"] + "_levels"
        cumv["space"] = "cumulative"
        step1 = cumv[cumv["step"] == 1].copy()
        step1["space"] = "transformed"
        tr = pd.concat([tr, step1], ignore_index=True)
        if cum is not None and len(cum):
            c = cum[[*CUM_KEYS, "first_release", "revised_12m"]].copy()
            for k in CUM_KEYS:
                c[k] = c[k].fillna("").astype(str)
                cumv[k] = cumv[k].fillna("").astype(str)
            c = c.drop_duplicates(CUM_KEYS)
            cum_rows = cumv.merge(c, on=CUM_KEYS, how="left", indicator=True)
            miss = cum_rows[cum_rows["_merge"] != "both"]
            if len(miss):
                shown = list(
                    miss[
                        ["origin", "econ", "target", "input_mode", "last_period", "target_period"]
                    ].itertuples(index=False, name=None)
                )[:3]
                raise RuntimeError(
                    f"{len(miss)} levels-variant forecast row(s) matched no cumulative outturn on "
                    f"{CUM_KEYS} (the outturn builder and the forecasts disagree on keys), "
                    f"e.g. {shown}"
                )
            cum_rows = cum_rows.drop(columns="_merge")
        else:
            cum_rows = cumv.assign(first_release=np.nan, revised_12m=np.nan)
    # combo_fm at scoring: equal weight of the members' q0.5 (and other quantiles and mean),
    # only where every member exists (§6; Amendment 2 item 2.3)
    members = cfg.models["benchmarks"]["combo_fm"]["of"]
    base = tr[(tr["model"].isin(members)) & (tr["variant"] == "univariate")]
    if not base.empty:
        g = base.groupby(
            [
                "origin",
                "econ",
                "target",
                "freq",
                "input_mode",
                "step",
                "target_period",
                "series_id",
                "source_role",
                "late_run",
                "last_period",
                "last_level",
                "kind",
            ],
            dropna=False,
        )
        agg = g[qcols + ["mean"]].mean()
        cnt = g["model"].nunique()
        agg = agg[cnt == len(members)].reset_index()
        if not agg.empty:
            agg["model"] = "combo_fm"
            agg["variant"] = "univariate"
            agg["space"] = "transformed"
            tr = pd.concat([tr, agg[tr.columns]], ignore_index=True)
    # outturns, joined by target period and mode, never by step alone (§3)
    o = out_df.rename(columns={"period": "target_period"})
    o = o[[*OUT_KEYS, "first_release", "late", "revised_12m"]].drop_duplicates(OUT_KEYS)
    for c in OUT_KEYS:
        o[c] = o[c].fillna("").astype(str)
        tr[c] = tr[c].fillna("").astype(str)
    tr = tr.merge(o, on=OUT_KEYS, how="left")
    tr["first_release"] = _num(tr["first_release"])
    tr["revised_12m"] = _num(tr["revised_12m"])
    # §8: a late first release is excluded in `realtime` only; `live` takes no lateness
    # exclusion (Amendment 2 item 2.4.2)
    late_fr = (tr["input_mode"] == "realtime") & tr["late"].isin([True])
    tr.loc[late_fr, "first_release"] = np.nan
    tr["horizon"] = tr["step"].astype(int)
    tr["late_run"] = tr["late_run"].astype(bool)
    if not cum_rows.empty:
        cum_rows["late_run"] = cum_rows["late_run"].astype(bool)
    return tr, cum_rows, info


def _check_join(tr: pd.DataFrame, gate: dict) -> None:
    """The outturn join must find every first release the gate counted; otherwise the outturn
    builder and the forecasts disagree on keys (e.g. `series_id`) and the tables would be
    silently short."""
    sel = tr[
        (tr["input_mode"] == "live")
        & ~tr["late_run"]
        & (tr["model"] == "ar")
        & (tr["variant"] == "univariate")
        & (tr["horizon"] == 1)
        & np.isfinite(tr["first_release"].to_numpy(dtype=float))
    ]
    bad = []
    for key, origins in gate["origins_by_target"].items():
        econ, target = key.split("/")
        got = set(sel.loc[(sel["econ"] == econ) & (sel["target"] == target), "origin"])
        if not set(origins) <= got:
            bad.append(f"{key}: gate {len(origins)}, joined {len(got & set(origins))}")
    if bad:
        raise RuntimeError(
            "live outturns counted by the gate were not matched by the scoring join: "
            + "; ".join(bad)
        )


# ------------------------------------------------------------------ statistics


def se_rel_rmsfe(em: np.ndarray, ea: np.ndarray, h: int, freq: str = "M") -> float:
    """Delta-method standard error of rel = sqrt(mean(em^2) / mean(ea^2)), with a Bartlett
    long-run covariance of (em^2, ea^2) of bandwidth bw: bw = h for monthly targets (h-1 lags,
    as `dm_hln`), bw = 3h for quarterly targets, whose h-step errors at monthly origins overlap
    for up to 3h-1 consecutive origins."""
    bw = 3 * h if freq == "Q" else h
    um, ua = np.asarray(em, dtype=float) ** 2, np.asarray(ea, dtype=float) ** 2
    n = len(um)
    if n < 2:
        return np.nan
    mu_m, mu_a = float(um.mean()), float(ua.mean())
    if mu_a <= 0 or mu_m <= 0:
        return np.nan
    r = np.sqrt(mu_m / mu_a)
    g = np.array([0.5 * r / mu_m, -0.5 * r / mu_a])
    x = np.column_stack([um - mu_m, ua - mu_a])
    s = x.T @ x / n
    for k in range(1, min(bw - 1, n - 1) + 1):
        gk = x[k:].T @ x[:-k] / n
        s += (1.0 - k / bw) * (gk + gk.T)
    v = float(g @ s @ g)
    return float(np.sqrt(v / n)) if v > 0 else np.nan


def _caveat(freq: str) -> str:
    return OVERLAP_CAVEAT if freq == "Q" else ""


def _note(mode: str, outturn: str) -> str:
    return LIVE_FIRST_RELEASE_NOTE if mode == "live" and outturn == "first_release" else ""


def _cell_tables(
    tr: pd.DataFrame, cfg: Config, qs: list[str], levels: np.ndarray
) -> tuple[list[dict], list[dict], list[dict]]:
    """Per-cell statistics, PIT and MCS rows (the backtest's loop without sample, window or
    split dimensions)."""
    cov = cfg.scoring["interval_coverage"]
    lo_q, hi_q = f"q{(1 - cov) / 2:.1f}", f"q{1 - (1 - cov) / 2:.1f}"
    ilo, ihi = qs.index(lo_q), qs.index(hi_q)
    rows: list[dict] = []
    pit_rows: list[dict] = []
    mcs_rows: list[dict] = []
    for (econ, target, freq), g_t in tr.groupby(["econ", "target", "freq"]):
        for h in cfg.horizons[freq]:
            gh = g_t[g_t["horizon"] == h]
            for mode in sorted(gh["input_mode"].unique()):
                gm = gh[gh["input_mode"] == mode]
                for outturn in OUTTURNS:
                    sel = gm[np.isfinite(gm[outturn].to_numpy(dtype=float))]
                    if sel.empty:
                        continue
                    cell = {
                        "econ": econ,
                        "target": target,
                        "freq": freq,
                        "horizon": h,
                    }
                    tags = {"input_mode": mode, "outturn": outturn}
                    note = {
                        "overlap_caveat": _caveat(freq),
                        "first_release_note": _note(mode, outturn),
                    }
                    ar = (
                        sel[(sel["model"] == "ar") & (sel["variant"] == "univariate")]
                        .loc[lambda d: np.isfinite(d["q0.5"].to_numpy(dtype=float))]
                        .drop_duplicates("origin")
                        .set_index("origin")
                        .sort_index()
                    )
                    cell_losses: dict[str, pd.Series] = {}
                    for (model, variant), gmv in sel.groupby(["model", "variant"]):
                        gmv = gmv[np.isfinite(gmv["q0.5"].to_numpy(dtype=float))]
                        if gmv.empty:
                            continue
                        gmv = gmv.drop_duplicates("origin").set_index("origin").sort_index()
                        y = gmv[outturn].to_numpy(dtype=float)
                        qm = gmv[qs].to_numpy(dtype=float)
                        e = y - gmv["q0.5"].to_numpy(dtype=float)  # item 2.3: q0.5
                        base = dict(cell, model=model, variant=variant, **tags)
                        r = dict(
                            base,
                            n=int(len(gmv)),
                            n_target_periods=int(gmv["target_period"].nunique()),
                            **note,
                        )
                        r["rmsfe"] = float(np.sqrt(np.mean(e**2)))
                        r["mae"] = float(np.mean(np.abs(e)))
                        r["bias"] = float(np.mean(e))
                        r["wql"] = float(pinball(y, qm, levels).mean())
                        with np.errstate(invalid="ignore"):
                            r["coverage80"] = float(np.mean((y >= qm[:, ilo]) & (y <= qm[:, ihi])))
                            bins = pit_bins(y, qm)
                        common = gmv.index.intersection(ar.index).sort_values()
                        if len(common) >= 1 and model != "ar":
                            ea = (ar.loc[common, outturn] - ar.loc[common, "q0.5"]).to_numpy(
                                dtype=float
                            )
                            em = (gmv.loc[common, outturn] - gmv.loc[common, "q0.5"]).to_numpy(
                                dtype=float
                            )
                            r["n_vs_ar"] = int(len(common))
                            r["rel_rmsfe"] = (
                                float(np.sqrt(np.mean(em**2)) / np.sqrt(np.mean(ea**2)))
                                if np.mean(ea**2) > 0
                                else np.nan
                            )
                            r["se_rel_rmsfe"] = se_rel_rmsfe(em, ea, h, freq)
                            r["rel_mae"] = (
                                float(np.mean(np.abs(em)) / np.mean(np.abs(ea)))
                                if np.mean(np.abs(ea)) > 0
                                else np.nan
                            )
                            r["dm_stat"], r["dm_p"] = dm_hln(em**2 - ea**2, h)
                        rows.append(r)
                        pit_rows.append(
                            dict(
                                base,
                                n=int(len(y)),
                                n_target_periods=r["n_target_periods"],
                                **note,
                                **{f"bin{i}": float(v) for i, v in enumerate(bins)},
                            )
                        )
                        if len(gmv) >= 8:
                            cell_losses[f"{model}|{variant}"] = pd.Series(e**2, index=gmv.index)
                    if len(cell_losses) >= 2:
                        losses = pd.DataFrame(cell_losses).sort_index().dropna()
                        # the pre-registered block length max(2, h) needs at least that many
                        # common origins (h = 12 with fewer than 12 would fail): no MCS row then
                        if len(losses) >= max(8, h):
                            ntp = int(
                                sel.loc[sel["origin"].isin(losses.index), "target_period"].nunique()
                            )
                            for k, p in mcs(losses, alpha=0.10, block=max(2, h)).items():
                                model, variant = k.split("|")
                                mcs_rows.append(
                                    dict(
                                        cell,
                                        **tags,
                                        model=model,
                                        variant=variant,
                                        n=int(len(losses)),
                                        n_target_periods=ntp,
                                        **note,
                                        mcs_p=p,
                                        in_mcs90=bool(p >= 0.10),
                                    )
                                )
    return rows, pit_rows, mcs_rows


def _cumulative_table(
    cum: pd.DataFrame, cfg: Config, qs: list[str], levels: np.ndarray
) -> pd.DataFrame:
    cov = cfg.scoring["interval_coverage"]
    lo_q, hi_q = f"q{(1 - cov) / 2:.1f}", f"q{1 - (1 - cov) / 2:.1f}"
    ilo, ihi = qs.index(lo_q), qs.index(hi_q)
    crow = []
    for (econ, target, freq, h, model, variant, mode), g in cum.groupby(
        ["econ", "target", "freq", "step", "model", "variant", "input_mode"]
    ):
        if h not in cfg.horizons[freq]:
            continue
        for outturn in OUTTURNS:
            sel = g[np.isfinite(g[outturn].to_numpy(dtype=float))]
            sel = sel[np.isfinite(sel["q0.5"].to_numpy(dtype=float))]
            if sel.empty:
                continue
            y = sel[outturn].to_numpy(dtype=float)
            qm = sel[qs].to_numpy(dtype=float)
            e = y - sel["q0.5"].to_numpy(dtype=float)  # item 2.3: q0.5
            with np.errstate(invalid="ignore"):
                inside = (y >= qm[:, ilo]) & (y <= qm[:, ihi])
            crow.append(
                {
                    "econ": econ,
                    "target": target,
                    "freq": freq,
                    "horizon": int(h),
                    "model": model,
                    "variant": variant,
                    "input_mode": mode,
                    "outturn": outturn,
                    "n": len(y),
                    "n_target_periods": int(sel["target_period"].nunique()),
                    "overlap_caveat": _caveat(freq),
                    "first_release_note": _note(mode, outturn),
                    "rmsfe": float(np.sqrt(np.mean(e**2))),
                    "mae": float(np.mean(np.abs(e))),
                    "bias": float(np.mean(e)),
                    "wql": float(pinball(y, qm, levels).mean()),
                    "coverage80": float(np.mean(inside)),
                }
            )
    return pd.DataFrame(crow)


def _backtest_slice(backtest_scores: pd.DataFrame, sample: str) -> pd.DataFrame:
    bkeys = ["econ", "target", "horizon", "model", "variant"]
    b = backtest_scores
    mask = (
        (b["input_mode"] == "realtime")
        & (b["outturn"] == "first_release")
        & b["variant"].isin(STATIONARY)
    )
    if "sample" in b:
        mask &= b["sample"] == sample
    elif sample != "full":
        return pd.DataFrame(columns=[*bkeys, "rel_rmsfe"])
    for col, val in (("window", "primary"), ("split", "all")):
        if col in b:
            mask &= b[col] == val
    out = b[mask][[*bkeys, "rel_rmsfe"]].drop_duplicates(bkeys).copy()
    out["horizon"] = pd.to_numeric(out["horizon"], errors="coerce").astype(int)
    out["rel_rmsfe"] = _num(out["rel_rmsfe"])
    return out


def _q5_per_target(scores: pd.DataFrame, backtest_scores: pd.DataFrame | None) -> pd.DataFrame:
    if scores.empty or "rel_rmsfe" not in scores:
        return pd.DataFrame(columns=Q5_COLS)
    s = scores[
        scores["variant"].isin(STATIONARY)
        & (scores["outturn"] == "first_release")
        & (scores["model"] != "ar")
    ]
    keys = ["econ", "target", "freq", "horizon", "model", "variant"]
    vals = ["rel_rmsfe", "se_rel_rmsfe", "n_vs_ar", "n_target_periods"]
    parts = []
    for mode in ("live", "realtime"):
        m = s[s["input_mode"] == mode][keys + vals].rename(
            columns={
                "rel_rmsfe": f"rel_rmsfe_{mode}",
                "se_rel_rmsfe": f"se_rel_rmsfe_{mode}",
                "n_vs_ar": f"n_{mode}",
                "n_target_periods": f"n_target_periods_{mode}",
            }
        )
        parts.append(m.set_index(keys))
    q = parts[0].join(parts[1], how="outer").reset_index()
    q["info_set_diff"] = q["rel_rmsfe_live"] - q["rel_rmsfe_realtime"]
    q["overlap_caveat"] = [_caveat(f) for f in q["freq"]]
    q["first_release_note"] = LIVE_FIRST_RELEASE_NOTE
    if backtest_scores is not None and len(backtest_scores):
        bkeys = ["econ", "target", "horizon", "model", "variant"]
        bfull = _backtest_slice(backtest_scores, "full").rename(
            columns={"rel_rmsfe": "backtest_rel_rmsfe"}
        )
        q = q.merge(bfull, on=bkeys, how="left")
        q["live_minus_backtest"] = q["rel_rmsfe_live"] - q["backtest_rel_rmsfe"]
        q["realtime_minus_backtest"] = q["rel_rmsfe_realtime"] - q["backtest_rel_rmsfe"]
        bex = _backtest_slice(backtest_scores, "ex_covid").rename(
            columns={"rel_rmsfe": "backtest_ex_covid_rel_rmsfe"}
        )
        if not bex.empty:
            q = q.merge(bex, on=bkeys, how="left")
            q["live_minus_backtest_ex_covid"] = (
                q["rel_rmsfe_live"] - q["backtest_ex_covid_rel_rmsfe"]
            )
            q["realtime_minus_backtest_ex_covid"] = (
                q["rel_rmsfe_realtime"] - q["backtest_ex_covid_rel_rmsfe"]
            )
    return q.sort_values(keys).reset_index(drop=True)


def _pooled_stat(
    cells: dict[str, tuple[pd.Series, pd.Series]],
    drop: str | list[str] | tuple[str, ...] | set[str] | None = None,
) -> float:
    """sqrt(mean over targets of rel_t^2), rel_t = sqrt(sum em^2 / sum ea^2) over the target's
    origins (less the origin or origins in `drop`): the RMS of errors standardised by the
    target's AR RMSFE, each target weighted equally."""
    labels = None if drop is None else ([drop] if isinstance(drop, str) else list(drop))
    rel2 = []
    for em2, ea2 in cells.values():
        if labels is not None:
            em2, ea2 = em2.drop(labels, errors="ignore"), ea2.drop(labels, errors="ignore")
        if len(em2) == 0 or ea2.sum() <= 0:
            continue
        rel2.append(float(em2.sum() / ea2.sum()))
    return float(np.sqrt(np.mean(rel2))) if rel2 else np.nan


def _block_jackknife_se(
    cells: dict[str, tuple[pd.Series, pd.Series]], origins: list[str], b: int
) -> float:
    """Overlapping delete-b block jackknife of `_pooled_stat` over the sorted `origins`:
    K = n - b + 1 replicates, each deleting origins[j : j + b] from every target;
    var = (n - b) / (b K) * sum_j (theta_j - mean theta)^2. At b = 1 this is the delete-one
    jackknife. NaN with fewer than two blocks (n < 2b) or a non-finite replicate."""
    n_o = len(origins)
    if b < 1 or n_o < 2 * b:
        return np.nan
    k_blocks = n_o - b + 1
    reps = np.array([_pooled_stat(cells, drop=origins[j : j + b]) for j in range(k_blocks)])
    if len(reps) != k_blocks or not np.isfinite(reps).all():
        return np.nan
    return float(np.sqrt((n_o - b) / (b * k_blocks) * np.sum((reps - reps.mean()) ** 2)))


def _bt_pool_stat(
    bt_map: dict[tuple[str, str, int, str, str], float],
    cell_keys: list[str],
    h: int,
    model: str,
    variant: str,
) -> float:
    vals = [bt_map.get((*k.split("/"), h, model, variant), np.nan) for k in cell_keys]
    arr = np.asarray(vals, dtype=float)
    return float(np.sqrt(np.mean(arr**2))) if len(arr) and np.isfinite(arr).all() else np.nan


def _q5_pooled(
    tr: pd.DataFrame, cfg: Config, backtest_scores: pd.DataFrame | None = None
) -> pd.DataFrame:
    """Q5 pooled across targets after standardising by target (§9): per target t the model's
    squared errors are divided by the AR's mean squared error on the common origins, so that
    rel_t^2 = mean_o (e_m,o,t / rmsfe_ar,t)^2; pooled_rel_rmsfe = sqrt(mean_t rel_t^2).
    Standard error by an overlapping delete-b block jackknife over the sorted origins
    of the pool, b = h for monthly pools and 3h for pools with quarterly targets: each replicate
    drops b consecutive origins from every target, which keeps the cross-target correlation
    within an origin and the overlap of multi-step errors across neighbouring origins."""
    sel = tr[
        tr["variant"].isin(STATIONARY)
        & tr["input_mode"].isin(["live", "realtime"])
        & np.isfinite(tr["first_release"].to_numpy(dtype=float))
        & np.isfinite(tr["q0.5"].to_numpy(dtype=float))
    ]
    if sel.empty:
        return pd.DataFrame(columns=POOLED_COLS)
    has_bt = backtest_scores is not None and len(backtest_scores) > 0
    bfull_map: dict[tuple[str, str, int, str, str], float] = {}
    bex_map: dict[tuple[str, str, int, str, str], float] = {}
    if has_bt:
        assert backtest_scores is not None
        for r in _backtest_slice(backtest_scores, "full").itertuples(index=False):
            bfull_map[
                (str(r.econ), str(r.target), int(r.horizon), str(r.model), str(r.variant))
            ] = float(r.rel_rmsfe)
        for r in _backtest_slice(backtest_scores, "ex_covid").itertuples(index=False):
            bex_map[(str(r.econ), str(r.target), int(r.horizon), str(r.model), str(r.variant))] = (
                float(r.rel_rmsfe)
            )
    groups: list[tuple[str, list[str], int]] = [
        (f"M_h{h}", ["M"], h) for h in cfg.horizons["M"]
    ] + [(f"Q_h{h}", ["Q"], h) for h in cfg.horizons["Q"]]
    groups.append(("all_h1", ["M", "Q"], 1))
    rows = []
    for mode in ("live", "realtime"):
        sm = sel[sel["input_mode"] == mode]
        models = sorted(
            {(m, v) for m, v in zip(sm["model"], sm["variant"], strict=True) if m != "ar"}
        )
        for name, freqs, h in groups:
            sh = sm[sm["freq"].isin(freqs) & (sm["horizon"] == h)]
            if sh.empty:
                continue
            ars = {
                k: g.drop_duplicates("origin").set_index("origin")
                for k, g in sh[(sh["model"] == "ar") & (sh["variant"] == "univariate")].groupby(
                    ["econ", "target"]
                )
            }
            for model, variant in models:
                mrows = sh[(sh["model"] == model) & (sh["variant"] == variant)]
                cells: dict[str, tuple[pd.Series, pd.Series]] = {}
                ntps: list[int] = []
                for (econ, target), g in mrows.groupby(["econ", "target"]):
                    ar = ars.get((econ, target))
                    if ar is None:
                        continue
                    g = g.drop_duplicates("origin").set_index("origin")
                    common = g.index.intersection(ar.index).sort_values()
                    if len(common) == 0:
                        continue
                    em = g.loc[common, "first_release"] - g.loc[common, "q0.5"]
                    ea = ar.loc[common, "first_release"] - ar.loc[common, "q0.5"]
                    if float((ea**2).mean()) <= 0:
                        continue
                    cells[f"{econ}/{target}"] = (em**2, ea**2)
                    ntps.append(int(g.loc[common, "target_period"].nunique()))
                if not cells:
                    continue
                rels = [float(np.sqrt(a.sum() / b.sum())) for a, b in cells.values()]
                stat = _pooled_stat(cells)
                origins = sorted(set().union(*(set(a.index) for a, _ in cells.values())))
                n_o = len(origins)
                se = _block_jackknife_se(cells, origins, 3 * h if "Q" in freqs else h)
                ns = [len(a) for a, _ in cells.values()]
                ckeys = sorted(cells)
                row = {
                    "pool": name,
                    "horizon": h,
                    "model": model,
                    "variant": variant,
                    "input_mode": mode,
                    "outturn": "first_release",
                    "n_targets": len(cells),
                    "targets": ",".join(ckeys),
                    "n_origins": n_o,
                    "min_n_origins": int(min(ns)),
                    "max_n_origins": int(max(ns)),
                    "min_n_target_periods": int(min(ntps)),
                    "max_n_target_periods": int(max(ntps)),
                    "pooled_rel_rmsfe": stat,
                    "mean_rel_rmsfe": float(np.mean(rels)),
                    "se_pooled_rel_rmsfe": se,
                    "overlap_caveat": OVERLAP_CAVEAT if "Q" in freqs else "",
                    "first_release_note": _note(mode, "first_release"),
                }
                if has_bt:
                    bt_f = _bt_pool_stat(bfull_map, ckeys, h, model, variant)
                    row["backtest_pooled_rel_rmsfe"] = bt_f
                    row["pooled_minus_backtest"] = stat - bt_f
                    if bex_map:
                        bt_ex = _bt_pool_stat(bex_map, ckeys, h, model, variant)
                        row["backtest_ex_covid_pooled_rel_rmsfe"] = bt_ex
                        row["pooled_minus_backtest_ex_covid"] = stat - bt_ex
                rows.append(row)
    cols = list(POOLED_COLS)
    if has_bt:
        cols += ["backtest_pooled_rel_rmsfe", "pooled_minus_backtest"]
        if bex_map:
            cols += ["backtest_ex_covid_pooled_rel_rmsfe", "pooled_minus_backtest_ex_covid"]
    return pd.DataFrame(rows, columns=cols)


def compute_live_tables(
    tr: pd.DataFrame,
    cum: pd.DataFrame,
    cfg: Config,
    *,
    origins: pd.DataFrame | None = None,
    backtest_scores: pd.DataFrame | None = None,
    outturns_df: pd.DataFrame | None = None,
) -> dict[str, pd.DataFrame]:
    """Every live table. Main tables: all `realtime` origins and on-time `live` origins (§2);
    late `live` forecasts go to `scores_live_late`, their origins to `late_live_origins`; late
    `realtime` first releases excluded under §8 are counted in `late_first_releases`."""
    if tr.empty:
        return {}
    qs = sorted(c for c in tr.columns if c.startswith("q0."))
    levels = np.array([float(c[1:]) for c in qs])
    in_main = (tr["input_mode"] != "live") | ~tr["late_run"]
    main = tr[in_main]
    late_live = tr[(tr["input_mode"] == "live") & tr["late_run"]]
    rows, pit_rows, mcs_rows = _cell_tables(main, cfg, qs, levels)
    scores = pd.DataFrame(rows, columns=SCORES_COLS)
    tables = {
        "scores": scores,
        "pit": pd.DataFrame(pit_rows),
        "mcs": pd.DataFrame(mcs_rows, columns=MCS_COLS),
    }
    if cum is not None and not cum.empty:
        cmain = cum[(cum["input_mode"] != "live") | ~cum["late_run"]]
        tables["cumulative_levels"] = _cumulative_table(cmain, cfg, qs, levels)
    tables["q5_per_target"] = _q5_per_target(scores, backtest_scores)
    tables["q5_pooled"] = _q5_pooled(main, cfg, backtest_scores)
    late_rows = _cell_tables(late_live, cfg, qs, levels)[0] if not late_live.empty else []
    # an empty table keeps the main table's header, so its CSV is readable
    tables["scores_live_late"] = pd.DataFrame(late_rows, columns=SCORES_COLS)
    lo = pd.DataFrame(columns=["origin", "run_date", "days_late", "live_forecast_rows"])
    if origins is not None and len(origins):
        lo = origins[origins["late"]][["origin", "run_date", "days_late"]].copy()
        counts = late_live.groupby("origin").size()
        lo["live_forecast_rows"] = [int(counts.get(o, 0)) for o in lo["origin"]]
    tables["late_live_origins"] = lo.reset_index(drop=True)
    tables["late_first_releases"] = _late_first_releases(outturns_df)
    return tables


def _late_first_releases(out_df: pd.DataFrame | None) -> pd.DataFrame:
    """§8 "flagged late, excluded from first-release scoring and counted": one row per
    `realtime` series with the number of first releases, how many were late (excluded) and
    which periods. `live` first releases take no lateness exclusion (item 2.4.2)."""
    if out_df is None or not len(out_df):
        return pd.DataFrame(columns=LATE_FR_COLS)
    rt = out_df[out_df["input_mode"].astype(str) == "realtime"]
    rows = []
    for (econ, target, sid, freq), g in rt.groupby(
        ["econ", "target", "series_id", "freq"], dropna=False
    ):
        d = g["first_release_date"]
        has_fr = d.notna() & (d.astype(str).str.strip() != "")
        late = g["late"].isin([True])
        rows.append(
            {
                "econ": econ,
                "target": target,
                "series_id": sid,
                "freq": freq,
                "n_first_releases": int(g.loc[has_fr, "period"].nunique()),
                "n_late_excluded": int(g.loc[late, "period"].nunique()),
                "late_periods": ",".join(sorted(g.loc[late, "period"].astype(str).unique())),
            }
        )
    return pd.DataFrame(rows, columns=LATE_FR_COLS)


# ------------------------------------------------------------------ entry point


def _readme(
    tables: dict[str, pd.DataFrame], gate: dict, origins: pd.DataFrame, backtest: dict
) -> str:
    n_late = int(origins["late"].sum()) if len(origins) else 0
    lfr = tables.get("late_first_releases")
    n_lfr = int(lfr["n_late_excluded"].sum()) if lfr is not None and len(lfr) else 0
    if not backtest["included"]:
        bt_text = "not included (no backtest scores file provided or found)"
    elif backtest["path"] is None:
        bt_text = "included, from an in-memory frame"
    else:
        bt_text = f"included, from `{backtest['path']}`"
    lines = [
        f"# Live record scoring ({dt.date.today().isoformat()})",
        "",
        "Computed by `ffcast registry-score` under PREREGISTRATION.md §9, Amendment 1 item 1.2",
        "and Amendment 2 items 2.3 and 2.4. Private until the owner approves publication.",
        "",
        f"- Sealed origins: {gate['sealed_origins']} ({n_late} late run(s)).",
        f"- Threshold (item 2.4.5): at least {gate['min_origins']} counting origins per monthly "
        "target; counts: " + ", ".join(f"{k} {v}" for k, v in gate["counts"].items()) + ".",
        "- Point forecast: `q0.5` for every model, benchmark and combination (item 2.3).",
        "- No exclusion window and no weights-date split (§6, §9).",
        "- Main tables: every `realtime` origin, on-time `live` origins only (§2). Late `live`",
        "  forecasts: `scores_live_late.csv`, origins in `late_live_origins.csv`.",
        f"- {LIVE_FIRST_RELEASE_NOTE[0].upper()}{LIVE_FIRST_RELEASE_NOTE[1:]}.",
        "- Quarterly targets: `n_target_periods` is the number of distinct target quarters; "
        + OVERLAP_CAVEAT
        + ".",
        f"- Late `realtime` first releases excluded from first-release scoring (§8): {n_lfr}"
        " (per series in `late_first_releases.csv`); `live` takes no such exclusion (2.4.2).",
        "- With few origins the sampling error is large: `se_rel_rmsfe` (delta method, Bartlett",
        "  bandwidth h for monthly and 3h for quarterly targets) and `se_pooled_rel_rmsfe`",
        "  (moving-block delete-b jackknife over origins, b = h monthly, 3h with quarterly",
        "  targets; NaN below two blocks) are reported beside every relative RMSFE of the Q5",
        "  comparison; no claim is made without them (§9).",
        f"- Q5 backtest comparison: {bt_text}.",
        "",
    ]
    for name, df in tables.items():
        lines.append(f"- `{name}.csv`: {len(df)} rows")
    return "\n".join(lines) + "\n"


def score_registry(
    paths: core.Paths | None = None,
    cfg: Config | None = None,
    *,
    out_dir: Path | None = None,
    outturns: tuple[pd.DataFrame, pd.DataFrame] | None = None,
    backtest_scores: pd.DataFrame | None = None,
    backtest_scores_path: Path | None = None,
    backtest_scores_required: bool = False,
) -> dict:
    """Score the live record, or raise `ScoringRefusedError` (ledger does not verify, §9's
    threshold is not reached, the output folder already holds a scoring, or a required backtest
    scores file is missing) before any forecast is compared with an outturn and before anything
    is written. The default output folder is `<root>/scoring/<last sealed origin>/`, so every
    scoring is kept (§9: every scoring is reported)."""
    paths = paths or core.Paths()
    cfg = cfg or load_config()
    problems = core.verify(paths)
    if problems:
        raise ScoringRefusedError(f"registry verification failed: {problems[:3]}")
    if outturns is None:
        outturns = _build_outturns(paths, cfg)
    gate = check_scoring_gate(paths, cfg, outturns=outturns)
    if not gate["ready"]:
        short = {k: v for k, v in gate["counts"].items() if v < gate["min_origins"]}
        raise ScoringRefusedError(
            f"PREREGISTRATION.md §9 / Amendment 2 item 2.4.5: scoring needs at least "
            f"{gate['min_origins']} counting origins for every monthly target; below the "
            f"threshold: {short or 'no monthly targets configured'} "
            f"({gate['sealed_origins']} sealed origin(s)). Nothing was computed or written."
        )
    if out_dir is None:
        last_origin = max(str(e["origin"]) for e in _run_entries(paths))
        out_dir = paths.root / "scoring" / last_origin
    out_dir = Path(out_dir)
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise ScoringRefusedError(
            f"scoring output path already exists and will not be overwritten: {out_dir}"
        )
    bt_path_used: str | None = None
    if backtest_scores is None and backtest_scores_path is not None:
        backtest_scores_path = Path(backtest_scores_path)
        if backtest_scores_path.exists():
            backtest_scores = pd.read_csv(backtest_scores_path)
            bt_path_used = str(backtest_scores_path)
        elif backtest_scores_required:
            raise ScoringRefusedError(f"backtest scores file not found: {backtest_scores_path}")
    backtest = {
        "included": backtest_scores is not None and len(backtest_scores) > 0,
        "path": bt_path_used,
    }
    backtest["source"] = (
        ("file" if bt_path_used else "in-memory frame") if backtest["included"] else None
    )
    tr, cum, origins = load_live_scored_frames(paths, cfg, outturns)
    _check_join(tr, gate)
    tables = compute_live_tables(
        tr,
        cum,
        cfg,
        origins=origins,
        backtest_scores=backtest_scores,
        outturns_df=outturns[0],
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(out_dir / f"{name}.csv", index=False)
    outturns[0].to_parquet(out_dir / "outturns.parquet", index=False)
    (outturns[1] if outturns[1] is not None else pd.DataFrame()).to_parquet(
        out_dir / "cumulative_outturns.parquet", index=False
    )
    (out_dir / "README.md").write_text(
        _readme(tables, gate, origins, backtest), encoding="utf-8", newline="\n"
    )
    return {
        "out_dir": str(out_dir),
        "gate": gate,
        "tables": {k: int(len(v)) for k, v in tables.items()},
        "backtest_comparison": backtest,
    }
