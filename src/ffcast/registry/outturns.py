"""Live registry outturn builder (PREREGISTRATION.md §8, Amendment 2 item 2.4).

Constructs both stationary (`LIVE_OUTTURN_COLUMNS`) and cumulative levels-variant
(`LIVE_CUMULATIVE_COLUMNS`) outturns for `live` and `realtime` input modes from sealed
registry snapshots, without ever reading forecast `value` or `mean` columns so this module can
safely power the pre-12-origin scoring gate (`check_scoring_gate`).
"""

from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from ..config import Config, load_config
from ..data.store import as_of, empty_table, read_all
from ..eval.outturns import OutturnBuilder, _transformed_value, add_months, period_end
from ..origins import origin_date
from . import core
from . import ledger as lg
from .live import FAR, latest_series_ids

LIVE_OUTTURN_COLUMNS = [
    "input_mode",
    "econ",
    "target",
    "series_id",
    "freq",
    "period",
    "first_release",
    "first_release_date",
    "late",
    "lag_days",
    "lag_limit_days",
    "revised_12m",
    "revised_12m_date",
    "revised_12m_origin",
]

LIVE_CUMULATIVE_COLUMNS = [
    "origin",
    "econ",
    "target",
    "input_mode",
    "series_id",
    "last_period",
    "target_period",
    "first_release",
    "revised_12m",
    "revised_12m_origin",
]

_FORECAST_META_COLS = [
    "origin",
    "econ",
    "target",
    "series_id",
    "freq",
    "input_mode",
    "space",
    "target_period",
]
_STATUS_META_COLS = ["origin", "econ", "target", "input_mode", "last_period"]


def nth_scheduled_origin_after(origin: dt.date, k: int, day_of_month: int) -> dt.date:
    """Return the k-th scheduled monthly origin after `origin` under `day_of_month`."""
    idx = origin.year * 12 + (origin.month - 1) + k
    y2, m2 = idx // 12, idx % 12 + 1
    return origin_date(y2, m2, day_of_month)


def _find_live_releases(
    snaps: dict[dt.date, pd.Series], period: str, day_of_month: int
) -> tuple[dt.date | None, dt.date | None, dt.date | None]:
    """Return `(o_0, o_12, o_rev)` for `period` across sealed national-series snapshots."""
    sorted_origins = sorted(snaps)
    if not sorted_origins or period in snaps[sorted_origins[0]].index:
        return None, None, None
    o_0 = next((o for o in sorted_origins if period in snaps[o].index), None)
    if o_0 is None:
        return None, None, None
    o_12 = nth_scheduled_origin_after(o_0, 12, day_of_month)
    o_rev = next((o for o in sorted_origins if o >= o_12 and period in snaps[o].index), None)
    return o_0, o_12, o_rev


def _cumulative_change(series: pd.Series, kind: str, last_period: str, target_period: str) -> float:
    """Cumulative change from `last_period` to `target_period` inside one snapshot."""
    if last_period not in series.index or target_period not in series.index:
        return float(np.nan)
    a, b = float(series[last_period]), float(series[target_period])
    if kind == "log_diff":
        return float(100.0 * np.log(b / a)) if a > 0 and b > 0 else float(np.nan)
    if kind == "diff":
        return float(b - a)
    raise ValueError(f"unknown transform {kind!r}")


def _realtime_revised_info(
    ob: OutturnBuilder,
    sid: str,
    period: str,
    available_as_of: dict[str, dt.date],
    rt_series_seen: dict[str, list[tuple[dt.date, dt.date]]],
    rt_series_origin: dict[str, dt.date],
) -> tuple[bool, str | None]:
    """Whether `d1 = add_months(d0, 12)` was reached for `sid`, and the contributing origin."""
    fa = ob.first_appearance(sid)
    if period not in fa.index:
        return False, None
    d0 = pd.Timestamp(fa[period]).date()
    d1 = add_months(d0, ob.months_after)
    avail = available_as_of.get(sid)
    if avail is None or d1 > avail:
        return False, None
    rev_orig = next(
        (o_s for o_s, rd in rt_series_seen.get(sid, []) if rd >= d1),
        rt_series_origin.get(sid),
    )
    return True, (rev_orig.isoformat() if rev_orig is not None else None)


def _load_sealed_registry(
    paths: core.Paths, cfg: Config
) -> tuple[
    pd.DataFrame,
    pd.DataFrame,
    dict[tuple[str, str], dict[dt.date, pd.Series]],
    dict[str, pd.DataFrame],
    dict[str, dt.date],
    dict[str, list[tuple[dt.date, dt.date]]],
    dict[str, dt.date],
]:
    entries = lg.read(paths.ledger)
    run_entries = sorted(
        (e for e in entries if e.get("kind") == "run"),
        key=lambda e: dt.date.fromisoformat(e["origin"]),
    )
    fparts: list[pd.DataFrame] = []
    sparts: list[pd.DataFrame] = []
    nat_snapshots: dict[tuple[str, str], dict[dt.date, pd.Series]] = {}
    rt_series_tables: dict[str, pd.DataFrame] = {}
    rt_series_origin: dict[str, dt.date] = {}
    rt_series_seen: dict[str, list[tuple[dt.date, dt.date]]] = {}
    available_as_of: dict[str, dt.date] = {}
    rev_rounding = cfg.backtest.get("revision_rounding", {})

    for entry in run_entries:
        o = dt.date.fromisoformat(entry["origin"])
        odir = paths.origin_dir(o)

        fpath = odir / "forecasts.parquet"
        if fpath.exists():
            fp = pd.read_parquet(fpath, columns=_FORECAST_META_COLS)
            if not fp.empty:
                fp["origin"] = o.isoformat()
                fparts.append(fp)

        spath = odir / "status.parquet"
        if spath.exists():
            sp = pd.read_parquet(spath, columns=_STATUS_META_COLS)
            if not sp.empty:
                sp["origin"] = o.isoformat()
                sparts.append(sp)

        mpath = odir / "manifest.json"
        run_date = o
        if mpath.exists():
            man = json.loads(mpath.read_text(encoding="utf-8"))
            if man.get("run_date"):
                run_date = dt.date.fromisoformat(man["run_date"])

        norm_dir = odir / "snapshot" / "normalised"
        if not norm_dir.exists():
            continue
        snap_table = read_all(norm_dir)
        if snap_table.empty:
            continue
        sids_in_snap = set(snap_table["series_id"].unique())

        for econ in cfg.economies:
            for target, t in cfg.targets[econ].items():
                if t.blocked or not t.latest:
                    continue
                rnd = rev_rounding.get(target)
                for nat_sid in latest_series_ids(t.latest, econ, sids_in_snap):
                    if nat_sid in sids_in_snap:
                        ser = as_of(snap_table, [nat_sid], FAR)[nat_sid].dropna().sort_index()
                        if not ser.empty:
                            if rnd is not None:
                                ser = ser.round(rnd)
                            nat_snapshots.setdefault((econ, target), {})[o] = ser
                            break

        for sid in sids_in_snap:
            if str(sid).startswith("live:"):
                continue
            sub = snap_table[snap_table["series_id"] == sid]
            if not sub.empty:
                rt_series_tables[sid] = sub
                rt_series_origin[sid] = o
                rt_series_seen.setdefault(sid, []).append((o, run_date))
                prev = available_as_of.get(sid)
                available_as_of[sid] = run_date if prev is None else max(prev, run_date)

    fc = (
        pd.concat(fparts, ignore_index=True)
        if fparts
        else pd.DataFrame(columns=_FORECAST_META_COLS)
    )
    st = pd.concat(sparts, ignore_index=True) if sparts else pd.DataFrame(columns=_STATUS_META_COLS)
    return (
        fc,
        st,
        nat_snapshots,
        rt_series_tables,
        rt_series_origin,
        rt_series_seen,
        available_as_of,
    )


def build_registry_outturns(
    paths: core.Paths | None = None, cfg: Config | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build `(outturns_df, cumulative_df)` from sealed registry snapshots and metadata.

    Never reads forecast `value` or `mean` columns from `forecasts.parquet`.
    """
    paths = paths or core.Paths()
    cfg = cfg or load_config()
    (
        fc,
        st,
        nat_snapshots,
        rt_series_tables,
        rt_series_origin,
        rt_series_seen,
        available_as_of,
    ) = _load_sealed_registry(paths, cfg)

    if fc.empty:
        return (
            pd.DataFrame(columns=LIVE_OUTTURN_COLUMNS),
            pd.DataFrame(columns=LIVE_CUMULATIVE_COLUMNS),
        )

    fc = fc.dropna(subset=["target_period"]).copy()
    kinds = {(e, t): cfg.targets[e][t].transform for e in cfg.economies for t in cfg.targets[e]}
    day_of_month = cfg.origins.day_of_month

    rt_sids = set(fc.loc[fc["input_mode"] == "realtime", "series_id"].dropna().astype(str))
    rt_parts = [rt_series_tables[sid] for sid in sorted(rt_sids) if sid in rt_series_tables]
    rt_table = pd.concat(rt_parts, ignore_index=True) if rt_parts else empty_table()
    ob = OutturnBuilder(cfg, rt_table) if rt_sids else None

    rows: list[dict] = []
    for (input_mode, econ, target, sid, freq), g in fc.groupby(
        ["input_mode", "econ", "target", "series_id", "freq"], sort=True
    ):
        kind = kinds[(econ, target)]
        periods = sorted(g["target_period"].unique())
        if input_mode == "live":
            snaps = nat_snapshots.get((econ, target), {})
            for period in periods:
                o_0, o_12, o_rev = _find_live_releases(snaps, period, day_of_month)
                if o_0 is None:
                    rows.append(
                        {
                            "input_mode": "live",
                            "econ": econ,
                            "target": target,
                            "series_id": sid,
                            "freq": freq,
                            "period": period,
                            "first_release": np.nan,
                            "first_release_date": None,
                            "late": False,
                            "lag_days": np.nan,
                            "lag_limit_days": np.nan,
                            "revised_12m": np.nan,
                            "revised_12m_date": None,
                            "revised_12m_origin": None,
                        }
                    )
                    continue
                first_release = _transformed_value(snaps[o_0], kind, period)
                if o_rev is not None:
                    revised_12m = _transformed_value(snaps[o_rev], kind, period)
                    revised_12m_origin = o_rev.isoformat()
                else:
                    revised_12m = np.nan
                    revised_12m_origin = None
                rows.append(
                    {
                        "input_mode": "live",
                        "econ": econ,
                        "target": target,
                        "series_id": sid,
                        "freq": freq,
                        "period": period,
                        "first_release": first_release,
                        "first_release_date": o_0.isoformat(),
                        "late": False,
                        "lag_days": float((o_0 - period_end(period)).days),
                        "lag_limit_days": np.nan,
                        "revised_12m": revised_12m,
                        "revised_12m_date": o_12.isoformat(),
                        "revised_12m_origin": revised_12m_origin,
                    }
                )
        elif input_mode == "realtime":
            assert ob is not None
            for period in periods:
                r = ob.outturn(econ, target, sid, freq, kind, period)
                ready, rev_origin = _realtime_revised_info(
                    ob, sid, period, available_as_of, rt_series_seen, rt_series_origin
                )
                if not ready:
                    r["revised_12m"] = np.nan
                    rev_origin = None
                r["input_mode"] = "realtime"
                r["revised_12m_origin"] = rev_origin
                rows.append(r)

    outturns_df = pd.DataFrame(rows, columns=LIVE_OUTTURN_COLUMNS)
    if not outturns_df.empty:
        outturns_df = outturns_df.sort_values(
            ["input_mode", "econ", "target", "series_id", "period"], kind="stable"
        ).reset_index(drop=True)

    lv = fc[fc["space"] == "level"][
        ["origin", "econ", "target", "input_mode", "series_id", "target_period"]
    ].drop_duplicates()
    crows: list[dict] = []
    if not lv.empty:
        lp = st[st["last_period"].notna() & (st["last_period"].astype(str) != "")].drop_duplicates(
            ["origin", "econ", "target", "input_mode"]
        )[["origin", "econ", "target", "input_mode", "last_period"]]
        lv = lv.merge(lp, on=["origin", "econ", "target", "input_mode"], how="left")
        for row in lv.itertuples(index=False):
            origin_str = str(row.origin)
            econ = str(row.econ)
            target = str(row.target)
            input_mode = str(row.input_mode)
            sid = str(row.series_id)
            target_period = str(row.target_period)
            last_period = None if pd.isna(row.last_period) else str(row.last_period)
            kind = kinds[(econ, target)]

            first_val = float(np.nan)
            rev_val = float(np.nan)
            rev_origin: str | None = None

            if last_period:
                if input_mode == "live":
                    snaps = nat_snapshots.get((econ, target), {})
                    o_0, _, o_rev = _find_live_releases(snaps, target_period, day_of_month)
                    if o_0 is not None:
                        first_val = _cumulative_change(snaps[o_0], kind, last_period, target_period)
                    if o_rev is not None:
                        rev_val = _cumulative_change(snaps[o_rev], kind, last_period, target_period)
                        rev_origin = o_rev.isoformat()
                elif input_mode == "realtime":
                    assert ob is not None
                    first_val, rev_val = ob.cumulative_outturn(
                        sid, target, kind, last_period, target_period
                    )
                    ready, rev_origin = _realtime_revised_info(
                        ob, sid, target_period, available_as_of, rt_series_seen, rt_series_origin
                    )
                    if not ready:
                        rev_val = float(np.nan)
                        rev_origin = None

            crows.append(
                {
                    "origin": origin_str,
                    "econ": econ,
                    "target": target,
                    "input_mode": input_mode,
                    "series_id": sid,
                    "last_period": last_period,
                    "target_period": target_period,
                    "first_release": first_val,
                    "revised_12m": rev_val,
                    "revised_12m_origin": rev_origin,
                }
            )

    cumulative_df = pd.DataFrame(crows, columns=LIVE_CUMULATIVE_COLUMNS)
    if not cumulative_df.empty:
        cumulative_df = cumulative_df.sort_values(
            ["origin", "input_mode", "econ", "target", "series_id", "target_period"],
            kind="stable",
        ).reset_index(drop=True)

    return outturns_df, cumulative_df
