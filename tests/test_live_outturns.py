"""Synthetic offline tests for the live registry outturn builder (Amendment 2 §2.4)."""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ffcast.config import load_config as _load_config
from ffcast.data.store import empty_table, validate_table, write_table
from ffcast.data.targets import series_id_for
from ffcast.origins import origin_date
from ffcast.registry import core
from ffcast.registry.live import latest_series_ids
from ffcast.registry.outturns import (
    LIVE_CUMULATIVE_COLUMNS,
    LIVE_OUTTURN_COLUMNS,
    build_registry_outturns,
    nth_scheduled_origin_after,
)


def load_config():
    cfg = _load_config()
    raw = cfg.model_dump()
    raw["registry"] = {**raw["registry"], "opentimestamps": "stub"}
    return type(cfg)(**raw)


@pytest.fixture(autouse=True)
def _no_timestamp_network(monkeypatch: pytest.MonkeyPatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to request a real time stamp")

    monkeypatch.setattr(core, "ots_stamp", refuse)


def _init_registry(tmp_path: Path, cfg) -> core.Paths:
    paths = core.Paths(root=tmp_path / "registry", ledger=tmp_path / "ledger" / "ledger.jsonl")
    prereg = tmp_path / "PREREGISTRATION.md"
    prereg.write_text("# Pre-registration\n\nsynthetic\n", encoding="utf-8")
    core.init_genesis(paths, prereg, cfg)
    return paths


def _make_changelog(rows: list[tuple[str, str, float, dt.date, str]]) -> pd.DataFrame:
    if not rows:
        return empty_table()
    df = pd.DataFrame(
        [
            {
                "series_id": sid,
                "ref_period": period,
                "value": float(val),
                "vintage_date": vdate,
                "action": action,
                "source": sid.split(":")[0],
                "vintage_label": vdate.isoformat(),
            }
            for sid, period, val, vdate, action in rows
        ]
    )
    return validate_table(df)


def _forecast_row(
    origin: dt.date,
    econ: str,
    target: str,
    freq: str,
    input_mode: str,
    space: str,
    step: int,
    target_period: str,
    series_id: str,
    *,
    value: float = float("nan"),
    mean: float = float("nan"),
) -> dict:
    return {
        "origin": origin.isoformat(),
        "econ": econ,
        "target": target,
        "freq": freq,
        "model": "chronos2",
        "variant": "univariate",
        "input_mode": input_mode,
        "space": space,
        "step": step,
        "target_period": target_period,
        "quantile": 0.5,
        "value": value,
        "mean": mean,
        "series_id": series_id,
        "source_role": "primary",
    }


def _status_row(
    origin: dt.date,
    econ: str,
    target: str,
    freq: str,
    input_mode: str,
    series_id: str,
    last_period: str,
    *,
    model: str = "chronos2",
    status: str = "ok",
) -> dict:
    return {
        "origin": origin.isoformat(),
        "econ": econ,
        "target": target,
        "freq": freq,
        "model": model,
        "variant": "univariate",
        "input_mode": input_mode,
        "status": status,
        "note": "",
        "series_id": series_id,
        "source_role": "primary",
        "last_period": last_period,
        "last_level": 100.0 if last_period else float("nan"),
        "n_history": 150,
        "n_vars": 1,
    }


def _seal_synthetic_origin(
    cfg,
    paths: core.Paths,
    origin: dt.date,
    snap_df: pd.DataFrame,
    f_rows: list[dict],
    s_rows: list[dict],
    *,
    run_date: dt.date | None = None,
) -> None:
    snap_dir = paths.origin_dir(origin) / "snapshot" / "normalised"
    snap_dir.mkdir(parents=True, exist_ok=True)
    if not snap_df.empty:
        write_table(snap_df, snap_dir / "all.parquet")
    f = pd.DataFrame(f_rows, columns=core.FORECAST_COLS)
    s = pd.DataFrame(s_rows, columns=core.STATUS_COLS)
    f, s = core._canonical(f, s)
    rdate = run_date or origin
    core.seal(
        cfg,
        paths,
        origin,
        f,
        s,
        run_utc=f"{rdate.isoformat()}T18:00:00+00:00",
        run_date=rdate,
        models=[],
        weights={},
        snapshot_report={"series": int(snap_df["series_id"].nunique()) if not snap_df.empty else 0},
        live_notes=[],
        dry_run=True,
        commit="0" * 40,
        dirty=False,
    )


def test_nth_scheduled_origin_after() -> None:
    assert nth_scheduled_origin_after(dt.date(2026, 12, 25), 12, 25) == dt.date(2027, 12, 27)
    assert nth_scheduled_origin_after(dt.date(2026, 10, 26), 12, 25) == dt.date(2027, 10, 25)
    assert nth_scheduled_origin_after(dt.date(2026, 11, 25), 1, 25) == dt.date(2026, 12, 25)
    # 12th origin from 2026-12-25 is 2027-12-27 regardless of intermediate missed months
    assert nth_scheduled_origin_after(dt.date(2026, 12, 25), 13, 25) == dt.date(2028, 1, 25)


def test_empty_registry_returns_exact_columns(tmp_path: Path) -> None:
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)
    out, cum = build_registry_outturns(paths, cfg)
    assert list(out.columns) == LIVE_OUTTURN_COLUMNS
    assert list(cum.columns) == LIVE_CUMULATIVE_COLUMNS
    assert out.empty
    assert cum.empty


def test_live_vs_realtime_outturns_rescaling_rebasing_rounding_and_lateness(
    tmp_path: Path,
) -> None:
    """Verify live national-only computation, rebasing cancellation, unemployment 1-decimal
    rounding, late=False in live vs late=True in realtime, snapshot indexing by origin (not
    run_date), and NaN forecast values (zero-error-computation rule)."""
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)

    # Target 1: CA retail (log_diff). National series starts in 2026-09; vintage series has
    # older history with a different scale before 2026-09 (must NOT affect live outturns),
    # and national series is rebased x2.0 at o_12 (rebasing cancels inside each snapshot!).
    retail_nat_sid = latest_series_ids(cfg.targets["CA"]["retail"].latest, "CA", set())[0]
    retail_rt_sid = series_id_for(cfg.targets["CA"]["retail"].vintages, "CA", "M", "retail")

    # Target 2: CA unemp (diff, revision_rounding: 1). Test 10.04 -> 10.06 rounding to 10.0 -> 10.1
    # (+0.1 instead of +0.02) and revised value 10.14 -> 10.1 (diff +0.1).
    unemp_nat_sid = latest_series_ids(cfg.targets["CA"]["unemp"].latest, "CA", set())[0]
    unemp_rt_sid = series_id_for(cfg.targets["CA"]["unemp"].vintages, "CA", "M", "unemp")

    o_nov = dt.date(2026, 11, 25)
    o_dec = dt.date(2026, 12, 25)
    # Schedule 12th origin after 2026-12-25: 2027-12-27 (Monday, weekend roll from Sat Dec 25)
    o_12 = dt.date(2027, 12, 27)

    # Normal vintage lags for retail_rt_sid: ~40 days; make 2026-11 appear 200 days late!
    rt_history = [
        (retail_rt_sid, "2026-07", 500.0, dt.date(2026, 9, 10), "R"),
        (retail_rt_sid, "2026-08", 510.0, dt.date(2026, 10, 10), "R"),
        (retail_rt_sid, "2026-09", 520.0, dt.date(2026, 11, 10), "R"),
        (retail_rt_sid, "2026-10", 530.0, dt.date(2026, 12, 10), "R"),
        (unemp_rt_sid, "2026-09", 6.0, dt.date(2026, 10, 10), "R"),
        (unemp_rt_sid, "2026-10", 6.1, dt.date(2026, 11, 10), "R"),
        (unemp_rt_sid, "2026-11", 6.24, dt.date(2026, 12, 10), "R"),
    ]

    # Origin 2026-11-25: forecasts 2026-11 in live mode (retail & unemp), 2026-10/2026-11 in realtime.
    snap_nov = _make_changelog(
        [
            (retail_nat_sid, "2026-09", 100.0, dt.date(2026, 11, 20), "R"),
            (retail_nat_sid, "2026-10", 105.0, dt.date(2026, 11, 20), "R"),
            (unemp_nat_sid, "2026-09", 10.0, dt.date(2026, 11, 20), "R"),
            (unemp_nat_sid, "2026-10", 10.04, dt.date(2026, 11, 20), "R"),
            *rt_history[:3],
            *rt_history[4:6],
        ]
    )
    f_nov = [
        _forecast_row(
            o_nov, "CA", "retail", "M", "live", "transformed", 1, "2026-11", "live:CA.retail"
        ),
        _forecast_row(
            o_nov, "CA", "unemp", "M", "live", "transformed", 1, "2026-11", "live:CA.unemp"
        ),
        _forecast_row(
            o_nov, "CA", "retail", "M", "realtime", "transformed", 2, "2026-11", retail_rt_sid
        ),
        _forecast_row(
            o_nov, "CA", "unemp", "M", "realtime", "transformed", 1, "2026-11", unemp_rt_sid
        ),
    ]
    s_nov = [
        _status_row(o_nov, "CA", "retail", "M", "live", "live:CA.retail", "2026-10"),
        _status_row(o_nov, "CA", "unemp", "M", "live", "live:CA.unemp", "2026-10"),
        _status_row(o_nov, "CA", "retail", "M", "realtime", retail_rt_sid, "2026-09"),
        _status_row(o_nov, "CA", "unemp", "M", "realtime", unemp_rt_sid, "2026-10"),
    ]
    _seal_synthetic_origin(cfg, paths, o_nov, snap_nov, f_nov, s_nov, run_date=o_nov)

    # Origin 2026-12-25: run_date is 2 days late (2026-12-27)! Must still index by origin 2026-12-25.
    # Here 2026-11 first appears in national series!
    snap_dec = _make_changelog(
        [
            (retail_nat_sid, "2026-09", 100.0, dt.date(2026, 12, 20), "R"),
            # Vintage jump at 2026-08 in retail_rt_sid must NOT affect live:
            (retail_nat_sid, "2026-10", 110.0, dt.date(2026, 12, 20), "R"),
            (retail_nat_sid, "2026-11", 121.0, dt.date(2026, 12, 20), "R"),
            # Unemp: 2026-10=10.04 (->10.0), 2026-11=10.06 (->10.1) => diff = +0.1
            (unemp_nat_sid, "2026-10", 10.04, dt.date(2026, 12, 20), "R"),
            (unemp_nat_sid, "2026-11", 10.06, dt.date(2026, 12, 20), "R"),
            *rt_history[:3],
            *rt_history[4:],
        ]
    )
    _seal_synthetic_origin(
        cfg,
        paths,
        o_dec,
        snap_dec,
        [],
        [],
        run_date=dt.date(2026, 12, 27),
    )

    # After only Nov + Dec (before 12 origins have elapsed): revised_12m must be NaN for both modes
    out_early, _ = build_registry_outturns(paths, cfg)
    assert list(out_early.columns) == LIVE_OUTTURN_COLUMNS
    live_retail = out_early[
        (out_early["input_mode"] == "live") & (out_early["target"] == "retail")
    ].iloc[0]
    assert (
        live_retail["first_release_date"] == "2026-12-25"
    )  # indexed by origin, NOT run_date 2026-12-27!
    assert live_retail["first_release"] == pytest.approx(100.0 * math.log(121.0 / 110.0))
    assert bool(live_retail["late"]) is False
    assert live_retail["revised_12m_date"] == "2027-12-27"
    assert pd.isna(live_retail["revised_12m"])
    assert pd.isna(live_retail["revised_12m_origin"]) or live_retail["revised_12m_origin"] is None

    live_unemp = out_early[
        (out_early["input_mode"] == "live") & (out_early["target"] == "unemp")
    ].iloc[0]
    assert live_unemp["first_release"] == pytest.approx(0.1)
    assert bool(live_unemp["late"]) is False
    assert pd.isna(live_unemp["revised_12m"])

    rt_unemp = out_early[
        (out_early["input_mode"] == "realtime") & (out_early["target"] == "unemp")
    ].iloc[0]
    assert rt_unemp["first_release"] == pytest.approx(0.1)  # 6.24->6.2 - 6.1 = 0.1
    assert pd.isna(rt_unemp["revised_12m"])  # 2027-12-10 > 2026-12-27
    assert rt_unemp["revised_12m_origin"] is None or pd.isna(rt_unemp["revised_12m_origin"])

    # Seal 11th scheduled origin (2027-11-25): STILL fewer than 12 scheduled origins since 2026-12-25!
    o_11 = dt.date(2027, 11, 25)
    snap_11 = _make_changelog(
        [
            (retail_nat_sid, "2026-10", 220.0, dt.date(2027, 11, 20), "R"),
            (retail_nat_sid, "2026-11", 264.0, dt.date(2027, 11, 20), "R"),
            (unemp_nat_sid, "2026-10", 10.04, dt.date(2027, 11, 20), "R"),
            (unemp_nat_sid, "2026-11", 10.14, dt.date(2027, 11, 20), "R"),
            *rt_history[:3],
            # Retail 2026-11 arrives 250 days after 2026-11-30 -> late=True in realtime!
            (retail_rt_sid, "2026-11", 550.0, dt.date(2027, 8, 15), "R"),
            *rt_history[4:],
        ]
    )
    _seal_synthetic_origin(cfg, paths, o_11, snap_11, [], [], run_date=o_11)

    out_11, _ = build_registry_outturns(paths, cfg)
    live_retail_11 = out_11[(out_11["input_mode"] == "live") & (out_11["target"] == "retail")].iloc[
        0
    ]
    assert pd.isna(live_retail_11["revised_12m"])
    assert live_retail_11["revised_12m_origin"] is None or pd.isna(
        live_retail_11["revised_12m_origin"]
    )

    # Seal 12th scheduled origin (2027-12-27, weekend roll from 2027-12-25, run late on 2027-12-29):
    # Rebase retail national index x2.0 and revise 2026-11 from 121->264 (vs 110->220, so +log(1.2))
    snap_12 = _make_changelog(
        [
            (retail_nat_sid, "2026-10", 220.0, dt.date(2027, 12, 20), "R"),
            (retail_nat_sid, "2026-11", 264.0, dt.date(2027, 12, 20), "R"),
            (unemp_nat_sid, "2026-10", 10.04, dt.date(2027, 12, 20), "R"),
            (unemp_nat_sid, "2026-11", 10.16, dt.date(2027, 12, 20), "R"),
            *rt_history[:3],
            (retail_rt_sid, "2026-11", 550.0, dt.date(2027, 8, 15), "R"),
            *rt_history[4:],
            # Revision to unemp_rt_sid visible by 2027-12-10: 6.34 (rounds to 6.3, diff +0.2)
            (unemp_rt_sid, "2026-11", 6.34, dt.date(2027, 12, 5), "R"),
        ]
    )
    _seal_synthetic_origin(cfg, paths, o_12, snap_12, [], [], run_date=dt.date(2027, 12, 29))

    out_12, _ = build_registry_outturns(paths, cfg)
    live_retail_12 = out_12[(out_12["input_mode"] == "live") & (out_12["target"] == "retail")].iloc[
        0
    ]
    assert live_retail_12["revised_12m"] == pytest.approx(100.0 * math.log(264.0 / 220.0))
    assert live_retail_12["revised_12m_origin"] == "2027-12-27"
    assert live_retail_12["revised_12m_date"] == "2027-12-27"

    live_unemp_12 = out_12[(out_12["input_mode"] == "live") & (out_12["target"] == "unemp")].iloc[0]
    # 10.16 rounds to 10.2, 10.04 rounds to 10.0 => diff = +0.2
    assert live_unemp_12["revised_12m"] == pytest.approx(0.2)
    assert live_unemp_12["revised_12m_origin"] == "2027-12-27"

    rt_retail_12 = out_12[
        (out_12["input_mode"] == "realtime") & (out_12["target"] == "retail")
    ].iloc[0]
    assert bool(rt_retail_12["late"]) is True
    assert pd.isna(rt_retail_12["first_release"])  # withheld due to lateness in realtime only!

    rt_unemp_12 = out_12[(out_12["input_mode"] == "realtime") & (out_12["target"] == "unemp")].iloc[
        0
    ]
    assert rt_unemp_12["revised_12m"] == pytest.approx(0.2)
    assert rt_unemp_12["revised_12m_origin"] == "2027-12-27"


def test_live_revised_falls_forward_when_12th_origin_missed_or_incomplete(tmp_path: Path) -> None:
    """When o_12 is missed or lacks the target's national series (--accept-incomplete),
    live revised_12m falls forward to the first sealed snapshot >= o_12 containing the period.
    Also verify realtime future-date guard when latest sealed snapshot is incomplete and lacks sid."""
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)

    cpi_nat_sid = latest_series_ids(cfg.targets["CA"]["cpi"].latest, "CA", set())[0]
    unemp_nat_sid = latest_series_ids(cfg.targets["CA"]["unemp"].latest, "CA", set())[0]
    unemp_rt_sid = series_id_for(cfg.targets["CA"]["unemp"].vintages, "CA", "M", "unemp")

    o_nov = dt.date(2026, 11, 25)
    o_dec = dt.date(2026, 12, 25)
    o_12 = dt.date(2027, 12, 27)
    o_13 = dt.date(2028, 1, 25)

    _seal_synthetic_origin(
        cfg,
        paths,
        o_nov,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-10", 100.0, dt.date(2026, 11, 20), "R"),
                (unemp_nat_sid, "2026-10", 5.0, dt.date(2026, 11, 20), "R"),
                (unemp_rt_sid, "2026-09", 5.0, dt.date(2026, 10, 5), "R"),
                (unemp_rt_sid, "2026-10", 5.1, dt.date(2026, 11, 5), "R"),
            ]
        ),
        [
            _forecast_row(
                o_nov, "CA", "cpi", "M", "live", "transformed", 1, "2026-11", "live:CA.cpi"
            ),
            _forecast_row(
                o_nov, "CA", "unemp", "M", "live", "transformed", 1, "2026-11", "live:CA.unemp"
            ),
            _forecast_row(
                o_nov, "CA", "unemp", "M", "realtime", "transformed", 1, "2026-11", unemp_rt_sid
            ),
        ],
        [
            _status_row(o_nov, "CA", "cpi", "M", "live", "live:CA.cpi", "2026-10"),
            _status_row(o_nov, "CA", "unemp", "M", "live", "live:CA.unemp", "2026-10"),
            _status_row(o_nov, "CA", "unemp", "M", "realtime", unemp_rt_sid, "2026-10"),
        ],
    )

    # Both 2026-11 periods first appear at o_dec = 2026-12-25.
    # For unemp_rt_sid, 2026-11 appears on 2026-12-28 => d1 = 2027-12-28 > o_12 (2027-12-27)!
    _seal_synthetic_origin(
        cfg,
        paths,
        o_dec,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-10", 100.0, dt.date(2026, 12, 20), "R"),
                (cpi_nat_sid, "2026-11", 102.0, dt.date(2026, 12, 20), "R"),
                (unemp_nat_sid, "2026-10", 5.0, dt.date(2026, 12, 20), "R"),
                (unemp_nat_sid, "2026-11", 5.2, dt.date(2026, 12, 20), "R"),
                (unemp_rt_sid, "2026-10", 5.1, dt.date(2026, 11, 5), "R"),
                (unemp_rt_sid, "2026-11", 5.2, dt.date(2026, 12, 28), "R"),
            ]
        ),
        [],
        [],
        run_date=dt.date(2026, 12, 29),
    )

    # At o_12 (2027-12-27), snapshot is INCOMPLETE: cpi is present, unemp (nat & rt) are absent!
    _seal_synthetic_origin(
        cfg,
        paths,
        o_12,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-10", 100.0, dt.date(2027, 12, 20), "R"),
                (cpi_nat_sid, "2026-11", 103.0, dt.date(2027, 12, 20), "R"),
            ]
        ),
        [],
        [],
    )

    out_at_12, _ = build_registry_outturns(paths, cfg)
    cpi_12 = out_at_12[(out_at_12["input_mode"] == "live") & (out_at_12["target"] == "cpi")].iloc[0]
    assert cpi_12["revised_12m"] == pytest.approx(100.0 * math.log(103.0 / 100.0))
    assert cpi_12["revised_12m_origin"] == "2027-12-27"

    # unemp lacked snapshot at o_12 -> still NaN even though o_12 exists
    unemp_live_12 = out_at_12[
        (out_at_12["input_mode"] == "live") & (out_at_12["target"] == "unemp")
    ].iloc[0]
    assert pd.isna(unemp_live_12["revised_12m"])
    assert unemp_live_12["revised_12m_origin"] is None or pd.isna(
        unemp_live_12["revised_12m_origin"]
    )

    # realtime unemp: d1 = 2027-12-28 > available_as_of (2026-12-29), since o_12 lacked unemp_rt_sid
    unemp_rt_12 = out_at_12[
        (out_at_12["input_mode"] == "realtime") & (out_at_12["target"] == "unemp")
    ].iloc[0]
    assert pd.isna(unemp_rt_12["revised_12m"])
    assert unemp_rt_12["revised_12m_origin"] is None or pd.isna(unemp_rt_12["revised_12m_origin"])

    # At o_13 (2028-01-25), unemp returns: live falls forward to o_13, realtime now reaches d1!
    _seal_synthetic_origin(
        cfg,
        paths,
        o_13,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-10", 100.0, dt.date(2028, 1, 20), "R"),
                (cpi_nat_sid, "2026-11", 103.0, dt.date(2028, 1, 20), "R"),
                (unemp_nat_sid, "2026-10", 5.0, dt.date(2028, 1, 20), "R"),
                (unemp_nat_sid, "2026-11", 5.4, dt.date(2028, 1, 20), "R"),
                (unemp_rt_sid, "2026-10", 5.1, dt.date(2026, 11, 5), "R"),
                (unemp_rt_sid, "2026-11", 5.2, dt.date(2026, 12, 28), "R"),
                (unemp_rt_sid, "2026-11", 5.5, dt.date(2027, 12, 28), "R"),
            ]
        ),
        [],
        [],
    )

    out_at_13, _ = build_registry_outturns(paths, cfg)
    unemp_live_13 = out_at_13[
        (out_at_13["input_mode"] == "live") & (out_at_13["target"] == "unemp")
    ].iloc[0]
    assert unemp_live_13["revised_12m"] == pytest.approx(0.4)
    assert unemp_live_13["revised_12m_date"] == "2027-12-27"
    assert unemp_live_13["revised_12m_origin"] == "2028-01-25"

    unemp_rt_13 = out_at_13[
        (out_at_13["input_mode"] == "realtime") & (out_at_13["target"] == "unemp")
    ].iloc[0]
    assert unemp_rt_13["revised_12m"] == pytest.approx(0.4)  # 5.5 - 5.1
    assert unemp_rt_13["revised_12m_origin"] == "2028-01-25"


def test_cumulative_levels_keyed_by_input_mode_and_econ(tmp_path: Path) -> None:
    """Amendment 2 §2.4.3: same (origin, econ, target) with different last_period in realtime vs
    live stays distinct, and same target name across CA and EA stays distinct."""
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)

    ca_unemp_nat = latest_series_ids(cfg.targets["CA"]["unemp"].latest, "CA", set())[0]
    ca_unemp_rt = series_id_for(cfg.targets["CA"]["unemp"].vintages, "CA", "M", "unemp")
    ea_unemp_nat = latest_series_ids(cfg.targets["EA"]["unemp"].latest, "EA", set())[0]
    ea_unemp_rt = series_id_for(cfg.targets["EA"]["unemp"].vintages, "EA", "M", "unemp")
    ca_gdp_nat = latest_series_ids(cfg.targets["CA"]["gdp"].latest, "CA", set())[0]

    o_nov = dt.date(2026, 11, 25)
    o_dec = dt.date(2026, 12, 25)
    o_12 = origin_date(2027, 12, 25)

    # At o_nov: CA unemp has last_period=2026-09 in realtime, 2026-10 in live!
    # EA unemp has last_period=2026-09 in realtime, 2026-10 in live (different values!).
    # Also test a skipped/empty-last_period model row appearing before an ok row in status.parquet.
    snap_nov = _make_changelog(
        [
            (ca_unemp_nat, "2026-10", 6.0, dt.date(2026, 11, 20), "R"),
            (ea_unemp_nat, "2026-10", 7.0, dt.date(2026, 11, 20), "R"),
            (ca_gdp_nat, "2026-Q3", 200.0, dt.date(2026, 11, 20), "R"),
            (ca_unemp_rt, "2026-09", 5.8, dt.date(2026, 11, 1), "R"),
            (ea_unemp_rt, "2026-09", 6.5, dt.date(2026, 11, 10), "R"),
        ]
    )
    f_nov = [
        _forecast_row(o_nov, "CA", "unemp", "M", "live", "level", 1, "2026-11", "live:CA.unemp"),
        _forecast_row(o_nov, "CA", "unemp", "M", "realtime", "level", 2, "2026-11", ca_unemp_rt),
        _forecast_row(o_nov, "EA", "unemp", "M", "live", "level", 1, "2026-11", "live:EA.unemp"),
        _forecast_row(o_nov, "EA", "unemp", "M", "realtime", "level", 2, "2026-11", ea_unemp_rt),
        _forecast_row(o_nov, "CA", "gdp", "Q", "live", "level", 1, "2026-Q4", "live:CA.gdp"),
    ]
    s_nov = [
        # Empty last_period on another model must not shadow the valid last_period row
        _status_row(
            o_nov, "CA", "unemp", "M", "live", "live:CA.unemp", "", model="bvar", status="skipped"
        ),
        _status_row(o_nov, "CA", "unemp", "M", "live", "live:CA.unemp", "2026-10"),
        _status_row(o_nov, "CA", "unemp", "M", "realtime", ca_unemp_rt, "2026-09"),
        _status_row(o_nov, "EA", "unemp", "M", "live", "live:EA.unemp", "2026-10"),
        _status_row(o_nov, "EA", "unemp", "M", "realtime", ea_unemp_rt, "2026-09"),
        _status_row(o_nov, "CA", "gdp", "Q", "live", "live:CA.gdp", "2026-Q3"),
    ]
    _seal_synthetic_origin(cfg, paths, o_nov, snap_nov, f_nov, s_nov)

    # At o_dec (2026-12-25): 2026-11 and 2026-Q4 appear.
    snap_dec = _make_changelog(
        [
            (ca_unemp_nat, "2026-10", 6.04, dt.date(2026, 12, 20), "R"),
            (ca_unemp_nat, "2026-11", 6.26, dt.date(2026, 12, 20), "R"),  # rounds 6.3 - 6.0 = +0.3
            (ea_unemp_nat, "2026-10", 7.0, dt.date(2026, 12, 20), "R"),
            (ea_unemp_nat, "2026-11", 7.4, dt.date(2026, 12, 20), "R"),  # 7.4 - 7.0 = +0.4
            (ca_gdp_nat, "2026-Q3", 200.0, dt.date(2026, 12, 20), "R"),
            (ca_gdp_nat, "2026-Q4", 210.0, dt.date(2026, 12, 20), "R"),  # 100*ln(210/200)
            (ca_unemp_rt, "2026-09", 5.8, dt.date(2026, 11, 1), "R"),
            (ca_unemp_rt, "2026-10", 6.0, dt.date(2026, 12, 1), "R"),
            (ca_unemp_rt, "2026-11", 6.3, dt.date(2026, 12, 15), "R"),  # 6.3 - 5.8 = +0.5
            (ea_unemp_rt, "2026-09", 6.5, dt.date(2026, 11, 10), "R"),
            (ea_unemp_rt, "2026-10", 7.0, dt.date(2026, 12, 15), "R"),
            (ea_unemp_rt, "2026-11", 7.4, dt.date(2026, 12, 15), "R"),  # 7.4 - 6.5 = +0.9
        ]
    )
    _seal_synthetic_origin(cfg, paths, o_dec, snap_dec, [], [])

    # Before 12 months elapse: revised_12m must be NaN in cumulative_df too
    _, cum_early = build_registry_outturns(paths, cfg)
    assert list(cum_early.columns) == LIVE_CUMULATIVE_COLUMNS
    assert len(cum_early) == 5

    def _row(econ: str, target: str, mode: str) -> pd.Series:
        sub = cum_early[
            (cum_early["econ"] == econ)
            & (cum_early["target"] == target)
            & (cum_early["input_mode"] == mode)
        ]
        assert len(sub) == 1
        return sub.iloc[0]

    assert _row("CA", "unemp", "live")["last_period"] == "2026-10"
    assert _row("CA", "unemp", "live")["first_release"] == pytest.approx(0.3)
    assert pd.isna(_row("CA", "unemp", "live")["revised_12m"])

    assert _row("CA", "unemp", "realtime")["last_period"] == "2026-09"
    assert _row("CA", "unemp", "realtime")["first_release"] == pytest.approx(0.5)
    assert pd.isna(_row("CA", "unemp", "realtime")["revised_12m"])

    assert _row("EA", "unemp", "live")["last_period"] == "2026-10"
    assert _row("EA", "unemp", "live")["first_release"] == pytest.approx(0.4)
    assert _row("EA", "unemp", "realtime")["last_period"] == "2026-09"
    assert _row("EA", "unemp", "realtime")["first_release"] == pytest.approx(0.9)
    assert _row("CA", "gdp", "live")["first_release"] == pytest.approx(
        100.0 * math.log(210.0 / 200.0)
    )

    # Seal o_12 (2027-12-27): revised_12m populated for both live and realtime (d1=2027-12-15 <= 2027-12-27)
    snap_12 = _make_changelog(
        [
            (ca_unemp_nat, "2026-10", 6.0, dt.date(2027, 12, 20), "R"),
            (ca_unemp_nat, "2026-11", 6.4, dt.date(2027, 12, 20), "R"),  # +0.4
            (ea_unemp_nat, "2026-10", 7.0, dt.date(2027, 12, 20), "R"),
            (ea_unemp_nat, "2026-11", 7.5, dt.date(2027, 12, 20), "R"),  # +0.5
            (ca_gdp_nat, "2026-Q3", 400.0, dt.date(2027, 12, 20), "R"),  # rebased x2!
            (ca_gdp_nat, "2026-Q4", 440.0, dt.date(2027, 12, 20), "R"),  # 100*ln(440/400)
            (ca_unemp_rt, "2026-09", 5.8, dt.date(2026, 11, 1), "R"),
            (ca_unemp_rt, "2026-11", 6.3, dt.date(2026, 12, 15), "R"),
            (ca_unemp_rt, "2026-11", 6.4, dt.date(2027, 12, 1), "R"),  # +0.6
            (ea_unemp_rt, "2026-09", 6.5, dt.date(2026, 11, 10), "R"),
            (ea_unemp_rt, "2026-11", 7.4, dt.date(2026, 12, 15), "R"),
            (ea_unemp_rt, "2026-11", 7.5, dt.date(2027, 12, 1), "R"),  # +1.0
        ]
    )
    _seal_synthetic_origin(cfg, paths, o_12, snap_12, [], [])

    _, cum_12 = build_registry_outturns(paths, cfg)

    def _row12(econ: str, target: str, mode: str) -> pd.Series:
        return cum_12[
            (cum_12["econ"] == econ) & (cum_12["target"] == target) & (cum_12["input_mode"] == mode)
        ].iloc[0]

    assert _row12("CA", "unemp", "live")["revised_12m"] == pytest.approx(0.4)
    assert _row12("CA", "unemp", "live")["revised_12m_origin"] == "2027-12-27"
    assert _row12("CA", "unemp", "realtime")["revised_12m"] == pytest.approx(0.6)
    assert _row12("CA", "unemp", "realtime")["revised_12m_origin"] == "2027-12-27"
    assert _row12("EA", "unemp", "live")["revised_12m"] == pytest.approx(0.5)
    assert _row12("EA", "unemp", "realtime")["revised_12m"] == pytest.approx(1.0)
    assert _row12("CA", "gdp", "live")["revised_12m"] == pytest.approx(
        100.0 * math.log(440.0 / 400.0)
    )


def test_never_reads_forecast_value_or_mean_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zero-error-computation rule: build_registry_outturns never requests `value` or `mean` from
    forecasts.parquet and succeeds when all forecast values and means are NaN."""
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)
    cpi_nat_sid = latest_series_ids(cfg.targets["CA"]["cpi"].latest, "CA", set())[0]
    o_nov = dt.date(2026, 11, 25)
    o_dec = dt.date(2026, 12, 25)

    _seal_synthetic_origin(
        cfg,
        paths,
        o_nov,
        _make_changelog([(cpi_nat_sid, "2026-10", 100.0, dt.date(2026, 11, 20), "R")]),
        [
            _forecast_row(
                o_nov,
                "CA",
                "cpi",
                "M",
                "live",
                "transformed",
                1,
                "2026-11",
                "live:CA.cpi",
                value=np.nan,
                mean=np.nan,
            )
        ],
        [_status_row(o_nov, "CA", "cpi", "M", "live", "live:CA.cpi", "2026-10")],
    )
    _seal_synthetic_origin(
        cfg,
        paths,
        o_dec,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-10", 100.0, dt.date(2026, 12, 20), "R"),
                (cpi_nat_sid, "2026-11", 101.0, dt.date(2026, 12, 20), "R"),
            ]
        ),
        [],
        [],
    )

    real_read_parquet = pd.read_parquet
    seen_forecast_cols: list[list[str] | None] = []

    def spy_read_parquet(path, *args, **kwargs):
        if Path(path).name == "forecasts.parquet":
            cols = kwargs.get("columns")
            seen_forecast_cols.append(cols)
            assert cols is not None
            assert "value" not in cols
            assert "mean" not in cols
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", spy_read_parquet)
    out, _ = build_registry_outturns(paths, cfg)
    assert len(seen_forecast_cols) == 2
    assert len(out) == 1
    assert out.iloc[0]["first_release"] == pytest.approx(100.0 * math.log(101.0 / 100.0))


def test_live_period_in_initial_snapshot_never_treated_as_first_release(
    tmp_path: Path,
) -> None:
    """Amendment 2 §2.4.1: a period already present in the initial national-series snapshot
    (2026-11-25) is pre-existing history and is never returned as a live first release or revised
    outturn, even if a synthetic forecast asks for it and 12+ origins have elapsed."""
    cfg = load_config()
    paths = _init_registry(tmp_path, cfg)
    cpi_nat_sid = latest_series_ids(cfg.targets["CA"]["cpi"].latest, "CA", set())[0]

    o_nov = dt.date(2026, 11, 25)
    o_dec = dt.date(2026, 12, 25)
    o_12_nov = dt.date(2027, 11, 25)
    o_12_dec = dt.date(2027, 12, 27)

    # Initial snapshot already contains 2026-09 and 2026-10; synthetic forecast queries 2026-10
    _seal_synthetic_origin(
        cfg,
        paths,
        o_nov,
        _make_changelog(
            [
                (cpi_nat_sid, "2026-09", 100.0, dt.date(2026, 11, 20), "R"),
                (cpi_nat_sid, "2026-10", 102.0, dt.date(2026, 11, 20), "R"),
            ]
        ),
        [
            _forecast_row(
                o_nov, "CA", "cpi", "M", "live", "transformed", 1, "2026-10", "live:CA.cpi"
            ),
            _forecast_row(o_nov, "CA", "cpi", "M", "live", "level", 1, "2026-10", "live:CA.cpi"),
            _forecast_row(
                o_nov, "CA", "cpi", "M", "live", "transformed", 2, "2026-11", "live:CA.cpi"
            ),
        ],
        [_status_row(o_nov, "CA", "cpi", "M", "live", "live:CA.cpi", "2026-09")],
    )

    for orig, val_nov in (
        (o_dec, 104.0),
        (o_12_nov, 105.0),
        (o_12_dec, 106.0),
    ):
        _seal_synthetic_origin(
            cfg,
            paths,
            orig,
            _make_changelog(
                [
                    (cpi_nat_sid, "2026-09", 100.0, orig - dt.timedelta(days=5), "R"),
                    (cpi_nat_sid, "2026-10", 102.5, orig - dt.timedelta(days=5), "R"),
                    (cpi_nat_sid, "2026-11", val_nov, orig - dt.timedelta(days=5), "R"),
                ]
            ),
            [],
            [],
        )

    out, cum = build_registry_outturns(paths, cfg)

    pre = out[out["period"] == "2026-10"].iloc[0]
    assert pd.isna(pre["first_release"])
    assert pre["first_release_date"] is None or pd.isna(pre["first_release_date"])
    assert pd.isna(pre["revised_12m"])
    assert pre["revised_12m_origin"] is None or pd.isna(pre["revised_12m_origin"])

    cpre = cum[cum["target_period"] == "2026-10"].iloc[0]
    assert pd.isna(cpre["first_release"])
    assert pd.isna(cpre["revised_12m"])
    assert cpre["revised_12m_origin"] is None or pd.isna(cpre["revised_12m_origin"])

    # Meanwhile 2026-11 (which first appeared at o_dec = 2026-12-25) IS scored normally
    post = out[out["period"] == "2026-11"].iloc[0]
    assert post["first_release_date"] == "2026-12-25"
    assert post["first_release"] == pytest.approx(100.0 * math.log(104.0 / 102.5))
    assert post["revised_12m_origin"] == "2027-12-27"
    assert post["revised_12m"] == pytest.approx(100.0 * math.log(106.0 / 102.5))
