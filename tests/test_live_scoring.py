"""Live-record scoring (PREREGISTRATION.md §9; Amendment 2 items 2.3 and 2.4) on synthetic
registries under tmp_path. No real registry, no data, no network, no model runs. Expected values
come from the generator's own records, never from the frames under test."""

from __future__ import annotations

import datetime as dt
import sys
import types
import warnings
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from ffcast.config import load_config as _load_config
from ffcast.registry import core
from ffcast.registry import scoring as sc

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
LEVELS = [round(0.1 * i, 1) for i in range(1, 10)]
Z = stats.norm.ppf(LEVELS)
FMS = ["chronos2", "timesfm25", "tirex", "tirex2", "moirai2"]
ALL_MODELS = [
    ("ar", "univariate", 1.0),
    ("naive", "univariate", 1.6),
    ("chronos2", "univariate", 0.8),
    ("timesfm25", "univariate", 0.9),
    ("tirex", "univariate", 1.1),
    ("tirex2", "univariate", 0.85),
    ("moirai2", "univariate", 1.2),
    ("chronos2", "multivariate", 0.95),
]
AR_ONLY = [("ar", "univariate", 1.0)]
QUARTERLY = [("CA", "gdp"), ("EA", "gdp")]


def load_config():
    cfg = _load_config()
    raw = cfg.model_dump()
    raw["registry"] = {**raw["registry"], "opentimestamps": "stub"}
    return type(cfg)(**raw)


CFG = load_config()
MONTHLY = sc.monthly_targets(CFG)


def origin_at(i: int) -> dt.date:
    return dt.date(2026 + (10 + i) // 12, (10 + i) % 12 + 1, 25)


def _rng(*key) -> np.random.Generator:
    return np.random.default_rng(zlib.crc32("|".join(map(str, key)).encode()))


def _pstr(p: pd.Period) -> str:
    return f"{p.year}-Q{p.quarter}" if p.freqstr.startswith("Q") else str(p)


@dataclass
class Synthetic:
    paths: core.Paths
    outturns: tuple[pd.DataFrame, pd.DataFrame]
    truth: dict = field(default_factory=dict)  # (econ, target, period) -> y
    med: dict = field(default_factory=dict)  # (origin, mode, econ, target, model, variant, step)
    periods: dict = field(default_factory=dict)  # (origin, mode, econ, target, step) -> period
    cum_hat: dict = field(default_factory=dict)  # (origin, mode, econ, target, step) -> q0.5


def build(
    tmp: Path,
    mp: pytest.MonkeyPatch,
    n: int,
    *,
    models=AR_ONLY,
    late: dict[int, int] | None = None,
    skip: set[tuple[int, str, str]] = frozenset(),
    drop: set[tuple[int, str, str, str, str]] = frozenset(),
    quarterly: bool = False,
    levels: bool = False,
    nonpositive_level: tuple[int, str, str] | None = None,
) -> Synthetic:
    """A registry under `tmp` with `n` sealed monthly origins from 2026-11-25. `late` maps origin
    index -> days late; `skip` holds (index, econ, target) skipped in `live`; `drop` holds
    (index, mode, econ, target, model) forecasts left out."""
    import ffcast.models.weights as w

    mp.setattr(w, "MODELS_ROOT", tmp / "no-models")
    mp.setattr(core, "ots_stamp", lambda *a, **k: (_ for _ in ()).throw(AssertionError("net")))
    late = late or {}
    paths = core.Paths(root=tmp / "registry", ledger=tmp / "ledger.jsonl")
    prereg = tmp / "PREREGISTRATION.md"
    prereg.write_text("# Pre-registration\n", encoding="utf-8")
    core.init_genesis(paths, prereg, CFG)
    syn = Synthetic(paths=paths, outturns=(pd.DataFrame(), pd.DataFrame()))
    targets = list(MONTHLY) + (QUARTERLY if quarterly else [])
    out_rows: dict[tuple, dict] = {}
    cum_rows: list[dict] = []

    def y_of(econ, target, period):
        key = (econ, target, period)
        if key not in syn.truth:
            syn.truth[key] = float(_rng("y", *key).normal(0.0, 2.0))
        return syn.truth[key]

    for i in range(n):
        o = origin_at(i)
        os_ = o.isoformat()
        m = pd.Period(o, "M")
        frows, srows = [], []
        for mode in core.MODES:
            for econ, target in targets:
                spec = CFG.targets[econ][target]
                kind = spec.transform
                sid = f"{'live' if mode == 'live' else 'rt'}:{econ}.{target}"
                if spec.freq == "M":
                    last = m - (1 if mode == "live" else 2)
                    steps = (1, 2, 3)
                else:
                    last = pd.Period((m - 3).to_timestamp(), "Q") - (0 if mode == "live" else 1)
                    steps = (1, 2)
                last_s = _pstr(last)
                a = {"diff": 0.5, "log_diff": 100.0}[kind] + (7.0 if mode == "live" else 0.0)
                if mode == "live" and (i, econ, target) in skip:
                    srows.append(
                        dict(
                            origin=os_,
                            econ=econ,
                            target=target,
                            freq=spec.freq,
                            model="-",
                            variant="-",
                            input_mode=mode,
                            status="skipped",
                            note="in-vintage history 10 < 120",
                            series_id="",
                            source_role="",
                            last_period="",
                            last_level=np.nan,
                            n_history=10.0,
                            n_vars=np.nan,
                        )
                    )
                    continue
                for s in steps:
                    per = _pstr(last + s)
                    syn.periods[(os_, mode, econ, target, s)] = per
                    y = y_of(econ, target, per)
                    out_rows[(mode, econ, target, sid, per)] = dict(
                        input_mode=mode,
                        econ=econ,
                        target=target,
                        series_id=sid,
                        freq=spec.freq,
                        period=per,
                        first_release=y,
                        first_release_date="2027-01-01",
                        late=False,
                        lag_days=np.nan,
                        lag_limit_days=np.nan,
                        revised_12m=y + 0.05,
                        revised_12m_date=None,
                        revised_12m_origin=None,
                    )
                ml = list(models) + ([("chronos2", "univariate", 0.8)] if levels else [])
                for k, (model, variant, scale) in enumerate(ml):
                    is_level = levels and k == len(ml) - 1
                    srows.append(
                        dict(
                            origin=os_,
                            econ=econ,
                            target=target,
                            freq=spec.freq,
                            model=model,
                            variant=variant,
                            input_mode=mode,
                            status="ok",
                            note="",
                            series_id=sid,
                            source_role="primary",
                            last_period=last_s,
                            last_level=a,
                            n_history=200.0,
                            n_vars=1.0,
                        )
                    )
                    if (i, mode, econ, target, model) in drop:
                        continue
                    r = _rng("f", os_, mode, econ, target, model, variant, is_level)
                    cum_true, cum_hat = 0.0, 0.0
                    for s in steps:
                        per = syn.periods[(os_, mode, econ, target, s)]
                        y = y_of(econ, target, per)
                        med = y + scale * float(r.normal())
                        qv = med + Z
                        mean = med + 100.0  # wildly different from q0.5 (item 2.3)
                        space = "transformed"
                        if is_level:
                            cum_true += y
                            cum_hat += med
                            syn.cum_hat[(os_, mode, econ, target, s)] = cum_hat
                            cq = cum_hat + Z
                            qv = a * np.exp(cq / 100.0) if kind == "log_diff" else a + cq
                            # the level mean is far from the median level (item 2.3)
                            cm = cum_hat + 100.0
                            mean = float(a * np.exp(cm / 100.0) if kind == "log_diff" else a + cm)
                            space = "level"
                            if nonpositive_level == (i, econ, target):
                                qv = qv.copy()
                                qv[0] = -5.0
                            cum_rows.append(
                                dict(
                                    origin=os_,
                                    econ=econ,
                                    target=target,
                                    input_mode=mode,
                                    series_id=sid,
                                    last_period=last_s,
                                    target_period=per,
                                    first_release=cum_true,
                                    revised_12m=cum_true + 0.05,
                                    revised_12m_origin=None,
                                )
                            )
                        else:
                            syn.med[(os_, mode, econ, target, model, variant, s)] = med
                        for q, v in zip(LEVELS, qv, strict=True):
                            frows.append(
                                dict(
                                    origin=os_,
                                    econ=econ,
                                    target=target,
                                    freq=spec.freq,
                                    model=model,
                                    variant=variant,
                                    input_mode=mode,
                                    space=space,
                                    step=s,
                                    target_period=per,
                                    quantile=q,
                                    value=float(v),
                                    mean=mean,
                                    series_id=sid,
                                    source_role="primary",
                                )
                            )
        f, s = core._canonical(pd.DataFrame(frows), pd.DataFrame(srows))
        snap = paths.origin_dir(o) / "snapshot"
        snap.mkdir(parents=True)
        (snap / "a.txt").write_text(f"data {i}", encoding="utf-8")
        mods = list(CFG.active_foundation_models())
        core.seal(
            CFG,
            paths,
            o,
            f,
            s,
            run_utc=f"{os_}T23:00:00+00:00",
            run_date=o + dt.timedelta(days=late.get(i, 0)),
            models=mods,
            weights={mm: "0" * 64 for mm in mods},
            snapshot_report={"series": 1, "problems": []},
            live_notes=[],
            dry_run=True,
            commit="0" * 40,
            dirty=False,
        )
    syn.outturns = (
        pd.DataFrame(list(out_rows.values()), columns=LIVE_OUTTURN_COLUMNS),
        pd.DataFrame(cum_rows, columns=LIVE_CUMULATIVE_COLUMNS),
    )
    return syn


def _no_frames(mp: pytest.MonkeyPatch) -> None:
    def boom(*a, **k):
        raise AssertionError("forecasts were set against outturns below the threshold")

    mp.setattr(sc, "load_live_scored_frames", boom)
    mp.setattr(sc, "compute_live_tables", boom)


# ------------------------------------------------------------------ gate


def test_eleven_on_time_origins_are_refused(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 11)
    _no_frames(monkeypatch)
    out = tmp_path / "scoring"
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=syn.outturns)
    assert not gate["ready"] and set(gate["counts"].values()) == {11}
    assert len(gate["counts"]) == 8 and gate["sealed_origins"] == 11
    with pytest.raises(sc.ScoringRefusedError, match="at least 12"):
        sc.score_registry(syn.paths, CFG, out_dir=out, outturns=syn.outturns)
    assert not out.exists()


def test_late_run_does_not_count_toward_the_threshold(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12, late={5: 2})
    _no_frames(monkeypatch)
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=syn.outturns)
    assert not gate["ready"] and set(gate["counts"].values()) == {11}
    assert origin_at(5).isoformat() not in gate["origins_by_target"]["CA/cpi"]
    with pytest.raises(sc.ScoringRefusedError):
        sc.score_registry(syn.paths, CFG, out_dir=tmp_path / "o", outturns=syn.outturns)
    assert not (tmp_path / "o").exists()


def test_one_skipped_target_keeps_the_gate_closed(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12, skip={(3, "EA", "retail")})
    _no_frames(monkeypatch)
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=syn.outturns)
    assert gate["counts"]["EA/retail"] == 11 and not gate["ready"]
    assert all(v == 12 for k, v in gate["counts"].items() if k != "EA/retail")
    with pytest.raises(sc.ScoringRefusedError, match="EA/retail"):
        sc.score_registry(syn.paths, CFG, out_dir=tmp_path / "o", outturns=syn.outturns)


def test_different_twelve_origins_per_target_open_the_gate(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 13, skip={(2, "CA", "cpi"), (5, "EA", "unemp")})
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=syn.outturns)
    assert gate["ready"]
    assert gate["counts"]["CA/cpi"] == 12 and gate["counts"]["EA/unemp"] == 12
    assert gate["counts"]["CA/unemp"] == 13
    a, b = gate["origins_by_target"]["CA/cpi"], gate["origins_by_target"]["EA/unemp"]
    assert a != b and origin_at(2).isoformat() not in a and origin_at(5).isoformat() not in b
    # the ordinary success path: no late run, AR only, every table written with a header
    out = tmp_path / "scoring"
    res = sc.score_registry(syn.paths, CFG, out_dir=out, outturns=syn.outturns)
    assert res["gate"]["ready"]
    for p in out.glob("*.csv"):
        pd.read_csv(p)  # readable, even when empty
    s = pd.read_csv(out / "scores.csv")
    h1 = s[(s["horizon"] == 1) & (s["input_mode"] == "live") & (s["outturn"] == "first_release")]
    n = dict(zip(h1["econ"] + "/" + h1["target"], h1["n"], strict=True))
    assert n["CA/cpi"] == 12 and n["EA/unemp"] == 12 and n["CA/unemp"] == 13
    assert len(pd.read_csv(out / "scores_live_late.csv")) == 0
    assert len(pd.read_csv(out / "late_live_origins.csv")) == 0


def test_mcs_needs_as_many_origins_as_its_block() -> None:
    """At monthly horizon 12 the pre-registered block length is 12: with 10 common origins the
    MCS is not computed (rather than failing), while horizon 1 still gets one."""
    rows = []
    rng = np.random.default_rng(3)
    for h in (1, 12):
        for i in range(10):
            y = float(rng.normal())
            for model in ("ar", "tirex"):
                med = y + float(rng.normal())
                rows.append(
                    dict(
                        econ="CA",
                        target="cpi",
                        freq="M",
                        horizon=h,
                        input_mode="live",
                        model=model,
                        variant="univariate",
                        origin=origin_at(i).isoformat(),
                        target_period=f"p{i}",
                        first_release=y,
                        revised_12m=np.nan,
                        **{f"q{q:.1f}": med + z for q, z in zip(LEVELS, Z, strict=True)},
                    )
                )
    qs = [f"q{q:.1f}" for q in LEVELS]
    scores, _, mcs_rows = sc._cell_tables(pd.DataFrame(rows), CFG, qs, np.array(LEVELS))
    assert {r["horizon"] for r in mcs_rows} == {1}
    assert {r["horizon"] for r in scores} == {1, 12}


def test_missing_outturn_or_ar_forecast_does_not_count(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12, drop={(4, "live", "CA", "retail", "ar")})
    out, cum = syn.outturns
    per = syn.periods[(origin_at(7).isoformat(), "live", "EA", "hicp", 1)]
    out = out[
        ~(
            (out["input_mode"] == "live")
            & (out["target"] == "hicp")
            & (out["econ"] == "EA")
            & (out["period"] == per)
        )
    ]
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=(out, cum))
    assert gate["counts"]["CA/retail"] == 11 and gate["counts"]["EA/hicp"] == 11
    assert not gate["ready"]


def test_gate_with_empty_outturn_frames(tmp_path: Path, monkeypatch) -> None:
    """The realistic call for most of 2027: one sealed origin, no outturns yet."""
    syn = build(tmp_path, monkeypatch, 1)
    _no_frames(monkeypatch)
    empty = (
        pd.DataFrame(columns=LIVE_OUTTURN_COLUMNS),
        pd.DataFrame(columns=LIVE_CUMULATIVE_COLUMNS),
    )
    gate = sc.check_scoring_gate(syn.paths, CFG, outturns=empty)
    assert not gate["ready"] and set(gate["counts"].values()) == {0}
    with pytest.raises(sc.ScoringRefusedError):
        sc.score_registry(syn.paths, CFG, out_dir=tmp_path / "o", outturns=empty)
    assert not (tmp_path / "o").exists()


def test_tampered_registry_is_refused_before_the_gate(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12)
    assert sc.check_scoring_gate(syn.paths, CFG, outturns=syn.outturns)["ready"]
    fp = syn.paths.origin_dir(origin_at(3)) / "forecasts.parquet"
    fp.write_bytes(fp.read_bytes() + b"x")
    monkeypatch.setattr(sc, "check_scoring_gate", lambda *a, **k: pytest.fail("gate reached"))
    _no_frames(monkeypatch)
    with pytest.raises(sc.ScoringRefusedError, match="verification failed"):
        sc.score_registry(syn.paths, CFG, out_dir=tmp_path / "o", outturns=syn.outturns)
    assert not (tmp_path / "o").exists()


def test_tampered_manifest_is_refused(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12)
    mp_ = syn.paths.origin_dir(origin_at(0)) / "manifest.json"
    raw = mp_.read_bytes()
    assert b'"late": false' in raw
    mp_.write_bytes(raw.replace(b'"late": false', b'"late": true'))
    with pytest.raises(sc.ScoringRefusedError, match="verification failed"):
        sc.score_registry(syn.paths, CFG, out_dir=tmp_path / "o", outturns=syn.outturns)


def test_cli_refuses_below_threshold(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from ffcast.cli import app

    syn = build(tmp_path, monkeypatch, 3)
    _no_frames(monkeypatch)
    fake = types.ModuleType("ffcast.registry.outturns")
    fake.build_registry_outturns = lambda paths=None, cfg=None: syn.outturns
    monkeypatch.setitem(sys.modules, "ffcast.registry.outturns", fake)
    out = tmp_path / "cli-out"
    res = CliRunner().invoke(
        app,
        [
            "registry-score",
            "--root",
            str(syn.paths.root),
            "--ledger",
            str(syn.paths.ledger),
            "--out",
            str(out),
        ],
    )
    assert res.exit_code == 2, res.output
    assert "refused" in res.output and "2.4.5" in res.output
    assert not out.exists()


def test_cli_has_no_bypass_flag() -> None:
    from typer.testing import CliRunner

    from ffcast.cli import app

    res = CliRunner().invoke(app, ["registry-score", "--help"])
    assert res.exit_code == 0
    assert "--force" not in res.output and "--out" in res.output


# ------------------------------------------------------------------ scoring once ready

N_ORIGINS = 13
LATE_IDX = 12  # the 13th origin is late by 3 days
DROPPED = (3, "live", "CA", "cpi", "tirex2")
NONPOS = (1, "CA", "retail")
LATE_RELEASE = ("EA", "retail")


def test_late_first_release_is_excluded_in_realtime_only(scored) -> None:
    syn, res, tables, *_ = scored
    kw = dict(econ="EA", target="retail", horizon=1, model="ar", outturn="first_release")
    assert _scores(tables, input_mode="realtime", **kw)["n"].iloc[0] == N_ORIGINS - 1
    assert _scores(tables, input_mode="live", **kw)["n"].iloc[0] == N_ORIGINS - 1  # late run only
    kw["outturn"] = "revised_12m"
    assert _scores(tables, input_mode="realtime", **kw)["n"].iloc[0] == N_ORIGINS


@pytest.fixture(scope="module")
def scored(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("live")
    with pytest.MonkeyPatch.context() as mp:
        syn = build(
            tmp,
            mp,
            N_ORIGINS,
            models=ALL_MODELS,
            late={LATE_IDX: 3},
            drop={DROPPED},
            quarterly=True,
            levels=True,
            nonpositive_level=NONPOS,
        )
        # a late *data release* (§8) at origin 0, EA/retail, horizon 1, in both modes: excluded
        # from realtime first-release scoring only (Amendment 2 item 2.4.2)
        out_df, cum_df = syn.outturns
        o0 = origin_at(0).isoformat()
        for mode in ("realtime", "live"):
            per = syn.periods[(o0, mode, *LATE_RELEASE, 1)]
            hit = (
                (out_df["input_mode"] == mode)
                & (out_df["econ"] == LATE_RELEASE[0])
                & (out_df["target"] == LATE_RELEASE[1])
                & (out_df["period"] == per)
            )
            assert hit.sum() == 1
            out_df.loc[hit, "late"] = True
        syn.outturns = (out_df, cum_df)
        backtest = pd.DataFrame(
            [
                dict(
                    econ="CA",
                    target="cpi",
                    horizon=1,
                    model="tirex",
                    variant="univariate",
                    input_mode="realtime",
                    outturn="first_release",
                    sample=sample,
                    window="primary",
                    split="all",
                    rel_rmsfe=rel,
                )
                for sample, rel in (("full", 0.9), ("ex_covid", 0.5))
            ]
        )
        out = tmp / "scoring"
        with warnings.catch_warnings():
            warnings.simplefilter("error", RuntimeWarning)
            res = sc.score_registry(
                syn.paths, CFG, out_dir=out, outturns=syn.outturns, backtest_scores=backtest
            )
            tr, cum, origins = sc.load_live_scored_frames(syn.paths, CFG, syn.outturns)
        tables = {
            p.stem: pd.read_csv(p, keep_default_na=False, na_values=[""]) for p in out.glob("*.csv")
        }
        yield syn, res, tables, tr, cum, out


def _scores(tables, **kw) -> pd.DataFrame:
    s = tables["scores"]
    for k, v in kw.items():
        s = s[s[k] == v]
    return s


def _expected_errors(syn, mode, econ, target, model, variant, step, idx) -> np.ndarray:
    e = []
    for i in idx:
        o = origin_at(i).isoformat()
        key = (o, mode, econ, target, model, variant, step)
        if key not in syn.med:
            continue
        y = syn.truth[(econ, target, syn.periods[(o, mode, econ, target, step)])]
        e.append(y - syn.med[key])
    return np.array(e)


def test_scoring_writes_every_table(scored) -> None:
    syn, res, tables, *_, out = scored
    assert res["gate"]["ready"]
    for name in (
        "scores",
        "pit",
        "mcs",
        "cumulative_levels",
        "q5_per_target",
        "q5_pooled",
        "scores_live_late",
        "late_live_origins",
    ):
        assert name in tables, name
    assert (out / "outturns.parquet").exists() and (out / "cumulative_outturns.parquet").exists()
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "q0.5" in readme and "same month" in readme
    s = tables["scores"]
    for col in ("sample", "window", "split"):
        assert col not in s.columns  # no exclusion window, no weights-date split (§6, §9)


def test_point_forecast_is_the_median(scored) -> None:
    syn, res, tables, *_ = scored
    on_time = range(N_ORIGINS - 1)
    for model in ("tirex", "ar"):
        e = _expected_errors(syn, "live", "CA", "unemp", model, "univariate", 1, on_time)
        r = _scores(
            tables,
            econ="CA",
            target="unemp",
            horizon=1,
            model=model,
            variant="univariate",
            input_mode="live",
            outturn="first_release",
        )
        assert len(r) == 1
        assert r["rmsfe"].iloc[0] == pytest.approx(np.sqrt(np.mean(e**2)), rel=1e-9)
        assert r["bias"].iloc[0] == pytest.approx(np.mean(e), abs=1e-9)
        assert r["rmsfe"].iloc[0] < 5  # the stored mean is q0.5 + 100
    ea = _expected_errors(syn, "live", "CA", "unemp", "ar", "univariate", 1, on_time)
    em = _expected_errors(syn, "live", "CA", "unemp", "tirex", "univariate", 1, on_time)
    r = _scores(
        tables,
        econ="CA",
        target="unemp",
        horizon=1,
        model="tirex",
        variant="univariate",
        input_mode="live",
        outturn="first_release",
    )
    assert r["rel_rmsfe"].iloc[0] == pytest.approx(
        np.sqrt(np.mean(em**2)) / np.sqrt(np.mean(ea**2)), rel=1e-9
    )
    assert r["se_rel_rmsfe"].iloc[0] == pytest.approx(sc.se_rel_rmsfe(em, ea, 1), rel=1e-9)


def test_combo_fm_is_the_mean_of_member_medians_where_all_exist(scored) -> None:
    syn, res, tables, tr, *_ = scored
    combo = tr[
        (tr["model"] == "combo_fm")
        & (tr["input_mode"] == "live")
        & (tr["econ"] == "CA")
        & (tr["target"] == "cpi")
        & (tr["step"] == 1)
    ]
    i_drop = DROPPED[0]
    assert origin_at(i_drop).isoformat() not in set(combo["origin"])
    o = origin_at(0).isoformat()
    exp = np.mean([syn.med[(o, "live", "CA", "cpi", m, "univariate", 1)] for m in FMS])
    got = combo.loc[combo["origin"] == o, "q0.5"]
    assert len(got) == 1 and got.iloc[0] == pytest.approx(exp, rel=1e-12)
    r = _scores(
        tables,
        econ="CA",
        target="cpi",
        horizon=1,
        model="combo_fm",
        input_mode="live",
        outturn="first_release",
    )
    assert r["n"].iloc[0] == N_ORIGINS - 2  # late origin excluded, one member missing
    errs = []
    for i in range(N_ORIGINS - 1):
        if i == i_drop:
            continue
        oi = origin_at(i).isoformat()
        y = syn.truth[("CA", "cpi", syn.periods[(oi, "live", "CA", "cpi", 1)])]
        errs.append(
            y - np.mean([syn.med[(oi, "live", "CA", "cpi", m, "univariate", 1)] for m in FMS])
        )
    assert r["rmsfe"].iloc[0] == pytest.approx(np.sqrt(np.mean(np.square(errs))), rel=1e-9)


def test_late_live_run_is_reported_separately(scored) -> None:
    syn, res, tables, *_ = scored
    kw = dict(econ="EA", target="hicp", horizon=1, model="ar", outturn="first_release")
    assert _scores(tables, input_mode="live", **kw)["n"].iloc[0] == N_ORIGINS - 1
    assert _scores(tables, input_mode="realtime", **kw)["n"].iloc[0] == N_ORIGINS
    late = tables["scores_live_late"]
    assert set(late["input_mode"]) == {"live"} and set(late["n"]) == {1}
    assert (
        len(late[(late["econ"] == "EA") & (late["target"] == "hicp") & (late["model"] == "ar")])
        >= 1
    )
    lo = tables["late_live_origins"]
    assert list(lo["origin"]) == [origin_at(LATE_IDX).isoformat()]
    assert lo["days_late"].iloc[0] == 3 and lo["live_forecast_rows"].iloc[0] > 0


def test_levels_variant_uses_each_modes_base_observation(scored) -> None:
    syn, res, tables, tr, cum, _ = scored
    lv = tr[(tr["variant"] == "univariate_levels") & (tr["step"] == 1)]
    o = origin_at(0).isoformat()
    for mode in ("live", "realtime"):
        for econ, target in (("CA", "cpi"), ("EA", "unemp")):
            row = lv[
                (lv["origin"] == o)
                & (lv["input_mode"] == mode)
                & (lv["econ"] == econ)
                & (lv["target"] == target)
            ]
            assert len(row) == 1
            exp = syn.cum_hat[(o, mode, econ, target, 1)]
            assert row["q0.5"].iloc[0] == pytest.approx(exp, abs=1e-9)
    # non-positive level on a log-difference target: NaN, and no RuntimeWarning (fixture)
    bad = lv[
        (lv["origin"] == origin_at(NONPOS[0]).isoformat())
        & (lv["econ"] == NONPOS[1])
        & (lv["target"] == NONPOS[2])
    ]
    assert len(bad) == 2 and bad["q0.1"].isna().all() and bad["q0.5"].notna().all()
    # negative differences on a difference target are values, not NaN
    un = cum[(cum["target"] == "unemp")]
    assert (un["q0.1"] < 0).any() and un["q0.1"].notna().all()
    cl = tables["cumulative_levels"]
    r = cl[
        (cl["econ"] == "CA")
        & (cl["target"] == "cpi")
        & (cl["horizon"] == 3)
        & (cl["input_mode"] == "live")
        & (cl["outturn"] == "first_release")
    ]
    assert len(r) == 1 and r["n"].iloc[0] == N_ORIGINS - 1
    errs = []
    for i in range(N_ORIGINS - 1):
        oi = origin_at(i).isoformat()
        per = [syn.periods[(oi, "live", "CA", "cpi", s)] for s in (1, 2, 3)]
        truth = sum(syn.truth[("CA", "cpi", p)] for p in per)
        errs.append(truth - syn.cum_hat[(oi, "live", "CA", "cpi", 3)])
    assert r["rmsfe"].iloc[0] == pytest.approx(np.sqrt(np.mean(np.square(errs))), rel=1e-9)


def test_quarterly_rows_report_distinct_target_quarters(scored) -> None:
    syn, res, tables, *_ = scored
    for name in ("scores", "mcs", "pit"):
        t = tables[name]
        q, m = t[t["freq"] == "Q"], t[t["freq"] == "M"]
        assert len(q) and len(m)
        assert (q["n_target_periods"] < q["n"]).all() and (q["n_target_periods"] <= 5).all()
        assert set(q["overlap_caveat"]) == {sc.OVERLAP_CAVEAT}
        assert set(m["overlap_caveat"].fillna("")) == {""}
        assert (m["n_target_periods"] == m["n"]).all()
    live = tables["scores"][tables["scores"]["input_mode"] == "live"]
    fr = live[live["outturn"] == "first_release"]
    assert set(fr["first_release_note"]) == {sc.LIVE_FIRST_RELEASE_NOTE}


def test_q5_per_target(scored) -> None:
    syn, res, tables, *_ = scored
    q = tables["q5_per_target"]
    assert not (q["model"] == "ar").any()
    assert set(q["variant"]) <= {"univariate", "multivariate"}
    assert np.allclose(
        q["info_set_diff"], q["rel_rmsfe_live"] - q["rel_rmsfe_realtime"], equal_nan=True
    )
    row = q[
        (q["econ"] == "CA") & (q["target"] == "cpi") & (q["horizon"] == 1) & (q["model"] == "tirex")
    ]
    s = _scores(
        tables,
        econ="CA",
        target="cpi",
        horizon=1,
        model="tirex",
        input_mode="live",
        outturn="first_release",
    )
    assert row["rel_rmsfe_live"].iloc[0] == pytest.approx(s["rel_rmsfe"].iloc[0])
    assert row["n_live"].iloc[0] == N_ORIGINS - 1 and row["n_realtime"].iloc[0] == N_ORIGINS
    assert row["se_rel_rmsfe_live"].iloc[0] > 0
    assert row["backtest_rel_rmsfe"].iloc[0] == pytest.approx(0.9)  # sample "full"
    assert row["live_minus_backtest"].iloc[0] == pytest.approx(row["rel_rmsfe_live"].iloc[0] - 0.9)
    assert row["backtest_ex_covid_rel_rmsfe"].iloc[0] == pytest.approx(0.5)
    assert row["live_minus_backtest_ex_covid"].iloc[0] == pytest.approx(
        row["rel_rmsfe_live"].iloc[0] - 0.5
    )
    assert (q["se_rel_rmsfe_live"].dropna() > 0).all()


def test_q5_pooled(scored) -> None:
    syn, res, tables, *_ = scored
    p, q = tables["q5_pooled"], tables["q5_per_target"]
    assert {"M_h1", "M_h3", "Q_h1", "Q_h2", "all_h1"} <= set(p["pool"])
    r = p[(p["pool"] == "M_h1") & (p["model"] == "tirex") & (p["input_mode"] == "live")]
    assert len(r) == 1 and r["n_targets"].iloc[0] == 8
    rels = q[(q["freq"] == "M") & (q["horizon"] == 1) & (q["model"] == "tirex")]["rel_rmsfe_live"]
    assert len(rels) == 8
    assert r["pooled_rel_rmsfe"].iloc[0] == pytest.approx(np.sqrt(np.mean(rels**2)), rel=1e-9)
    assert r["mean_rel_rmsfe"].iloc[0] == pytest.approx(np.mean(rels), rel=1e-9)
    assert r["se_pooled_rel_rmsfe"].iloc[0] > 0 and r["n_origins"].iloc[0] == N_ORIGINS - 1
    a = p[(p["pool"] == "all_h1") & (p["model"] == "tirex") & (p["input_mode"] == "realtime")]
    assert a["n_targets"].iloc[0] == 10 and a["n_origins"].iloc[0] == N_ORIGINS
    assert set(p.loc[p["pool"].str.startswith("Q"), "overlap_caveat"]) == {sc.OVERLAP_CAVEAT}


def test_pooled_jackknife_matches_a_direct_computation() -> None:
    rng = np.random.default_rng(1)
    idx = [f"o{i}" for i in range(6)]
    cells = {
        t: (
            pd.Series(rng.normal(size=6) ** 2, index=idx),
            pd.Series(rng.normal(size=6) ** 2 + 0.1, index=idx),
        )
        for t in ("a", "b")
    }
    full = sc._pooled_stat(cells)
    exp = np.sqrt(np.mean([cells[t][0].sum() / cells[t][1].sum() for t in cells]))
    assert full == pytest.approx(exp)
    one = sc._pooled_stat(cells, drop="o2")
    exp1 = np.sqrt(
        np.mean([cells[t][0].drop("o2").sum() / cells[t][1].drop("o2").sum() for t in cells])
    )
    assert one == pytest.approx(exp1)


def test_se_rel_rmsfe_delta_method() -> None:
    rng = np.random.default_rng(0)
    em, ea = rng.normal(0, 1.2, 40), rng.normal(0, 1.0, 40)
    um, ua = em**2, ea**2
    mu_m, mu_a = um.mean(), ua.mean()
    r = np.sqrt(mu_m / mu_a)
    var = (
        (0.5 * r / mu_m) ** 2 * np.var(um)
        + (0.5 * r / mu_a) ** 2 * np.var(ua)
        - 2 * (0.5 * r / mu_m) * (0.5 * r / mu_a) * np.mean((um - mu_m) * (ua - mu_a))
    ) / len(um)
    assert sc.se_rel_rmsfe(em, ea, 1) == pytest.approx(np.sqrt(var), rel=1e-10)
    assert np.isfinite(sc.se_rel_rmsfe(em, ea, 3))
    assert np.isnan(sc.se_rel_rmsfe(em[:1], ea[:1], 1))
    assert np.isnan(sc.se_rel_rmsfe(em, np.zeros_like(ea), 1))


def test_nonpositive_median_level_does_not_drop_origin_from_mcs() -> None:
    """If a levels variant predicts q0.5 <= 0 on a log_diff target (q0.5 = NaN after log
    transform), that row is excluded for that variant without turning its RMSFE into NaN or
    shrinking the common-origin MCS sample of stationary models."""
    rows = []
    rng = np.random.default_rng(7)
    for i in range(12):
        y = float(rng.normal())
        for model, variant in (
            ("ar", "univariate"),
            ("tirex", "univariate"),
            ("chronos2", "univariate_levels"),
        ):
            med = y + float(rng.normal())
            qmap = {f"q{q:.1f}": med + z for q, z in zip(LEVELS, Z, strict=True)}
            if variant == "univariate_levels" and i == 2:
                for k in list(qmap)[:6]:  # q0.1..q0.6 are NaN
                    qmap[k] = np.nan
            rows.append(
                dict(
                    econ="CA",
                    target="retail",
                    freq="M",
                    horizon=1,
                    input_mode="live",
                    model=model,
                    variant=variant,
                    origin=origin_at(i).isoformat(),
                    target_period=f"2027-{i + 1:02d}",
                    first_release=y,
                    revised_12m=np.nan,
                    **qmap,
                )
            )
    qs = [f"q{q:.1f}" for q in LEVELS]
    scores, _, mcs_rows = sc._cell_tables(pd.DataFrame(rows), CFG, qs, np.array(LEVELS))
    s_df = pd.DataFrame(scores)
    lv = s_df[s_df["variant"] == "univariate_levels"].iloc[0]
    assert lv["n"] == 11 and np.isfinite(lv["rmsfe"])
    # Stationary models still have all 12 origins; MCS common-origin intersection has 11 (since
    # univariate_levels has 11 >= 8), NOT poisoned by NaN into 0 or crashing.
    st = s_df[s_df["model"] == "tirex"].iloc[0]
    assert st["n"] == 12 and np.isfinite(st["dm_p"])
    assert len(mcs_rows) == 3 and all(r["n"] == 11 for r in mcs_rows)


def test_end_to_end_real_outturns_and_cli_gate_then_score(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un-mocked integration of `build_registry_outturns` + `score_registry` + CLI `registry-score`
    across the realistic Year-1 schedule (2026-11-25 .. 2027-11-25, with weekend rolls)."""
    from typer.testing import CliRunner

    import ffcast.models.weights as w
    from ffcast.cli import app
    from ffcast.data.store import validate_table, write_table
    from ffcast.data.targets import series_id_for
    from ffcast.origins import origin_date
    from ffcast.registry.live import latest_series_ids

    monkeypatch.setattr(w, "MODELS_ROOT", tmp_path / "no-models")
    monkeypatch.setattr(
        core, "ots_stamp", lambda *a, **k: (_ for _ in ()).throw(AssertionError("net"))
    )
    paths = core.Paths(root=tmp_path / "registry", ledger=tmp_path / "ledger.jsonl")
    prereg = tmp_path / "PREREGISTRATION.md"
    prereg.write_text("# Pre-registration\n", encoding="utf-8")
    core.init_genesis(paths, prereg, CFG)

    def seal_month(idx: int) -> dt.date:
        y = 2026 + (10 + idx) // 12
        m = (10 + idx) % 12 + 1
        o = origin_date(y, m, 25)
        os_ = o.isoformat()
        cur_m = pd.Period(f"{y}-{m:02d}", "M")
        snap_rows = []
        frows, srows = [], []
        for econ, target in MONTHLY:
            spec = CFG.targets[econ][target]
            nat_sid = latest_series_ids(spec.latest, econ, set())[0]
            rt_sid = series_id_for(spec.vintages, econ, spec.freq, target)
            base_lvl = 100.0 if spec.transform == "log_diff" else 6.0
            # Snapshot at origin m contains observations up through cur_m - 1 in live, cur_m - 2 in rt
            for back in range(6, 0, -1):
                p = cur_m - back
                val = (
                    base_lvl * (1.002 ** (idx + 6 - back))
                    if spec.transform == "log_diff"
                    else base_lvl + 0.1 * ((idx + 6 - back) % 5)
                )
                snap_rows.append(
                    dict(
                        series_id=nat_sid,
                        ref_period=str(p),
                        value=float(val),
                        vintage_date=o - dt.timedelta(days=2),
                        action="R",
                        source=nat_sid.split(":")[0],
                        vintage_label=os_,
                    )
                )
                if back >= 2:
                    snap_rows.append(
                        dict(
                            series_id=rt_sid,
                            ref_period=str(p),
                            value=float(val),
                            vintage_date=pd.Period(p, "M").end_time.date() + dt.timedelta(days=20),
                            action="R",
                            source=rt_sid.split(":")[0],
                            vintage_label=os_,
                        )
                    )
            for mode, sid, last_p in (
                ("live", f"live:{econ}.{target}", cur_m - 1),
                ("realtime", rt_sid, cur_m - 2),
            ):
                last_val = (
                    base_lvl * (1.002 ** (idx + (5 if mode == "live" else 4)))
                    if spec.transform == "log_diff"
                    else base_lvl + 0.1 * ((idx + (5 if mode == "live" else 4)) % 5)
                )
                for model, space in (
                    ("ar", "transformed"),
                    ("chronos2", "transformed"),
                    ("chronos2", "level"),
                ):
                    if space == "transformed":
                        srows.append(
                            dict(
                                origin=os_,
                                econ=econ,
                                target=target,
                                freq="M",
                                model=model,
                                variant="univariate",
                                input_mode=mode,
                                status="ok",
                                note="",
                                series_id=sid,
                                source_role="primary",
                                last_period=str(last_p),
                                last_level=float(last_val),
                                n_history=180.0,
                                n_vars=1.0,
                            )
                        )
                    for step in (1, 3):
                        tp = str(last_p + step)
                        med = 0.25 if model == "ar" else 0.20
                        qv = med + 0.1 * Z
                        if space == "level":
                            qv = (
                                last_val * np.exp(qv / 100.0)
                                if spec.transform == "log_diff"
                                else last_val + qv
                            )
                        for q, v in zip(LEVELS, qv, strict=True):
                            frows.append(
                                dict(
                                    origin=os_,
                                    econ=econ,
                                    target=target,
                                    freq="M",
                                    model=model,
                                    variant="univariate",
                                    input_mode=mode,
                                    space=space,
                                    step=step,
                                    target_period=tp,
                                    quantile=q,
                                    value=float(v),
                                    mean=float(v) + 50.0,
                                    series_id=sid,
                                    source_role="primary",
                                )
                            )
        snap_dir = paths.origin_dir(o) / "snapshot" / "normalised"
        snap_dir.mkdir(parents=True, exist_ok=True)
        write_table(validate_table(pd.DataFrame(snap_rows)), snap_dir / "all.parquet")
        f, s = core._canonical(pd.DataFrame(frows), pd.DataFrame(srows))
        core.seal(
            CFG,
            paths,
            o,
            f,
            s,
            run_utc=f"{os_}T23:00:00+00:00",
            run_date=o,
            models=["chronos2"],
            weights={"chronos2": "0" * 64},
            snapshot_report={"series": 16, "problems": []},
            live_notes=[],
            dry_run=True,
            commit="0" * 40,
            dirty=False,
        )
        return o

    # Seal 12 origins (2026-11-25 .. 2027-10-25): only 11 origins have horizon-1 live outturns!
    for idx in range(12):
        seal_month(idx)

    bt_csv = tmp_path / "bt_scores.csv"
    pd.DataFrame(
        [
            dict(
                econ=econ,
                target=target,
                horizon=1,
                model="chronos2",
                variant="univariate",
                input_mode="realtime",
                outturn="first_release",
                sample=sample,
                window="primary",
                split="all",
                rel_rmsfe=val,
            )
            for econ, target in MONTHLY
            for sample, val in (("full", 0.92), ("ex_covid", 0.88))
        ]
    ).to_csv(bt_csv, index=False)

    out_dir = tmp_path / "e2e_scoring"
    real_read_csv = pd.read_csv

    def forbid_bt_read(path, *a, **kw):
        if Path(path) == bt_csv:
            raise AssertionError("backtest_scores CSV was read before the 12-origin gate passed")
        return real_read_csv(path, *a, **kw)

    with pytest.MonkeyPatch.context() as mp_refuse:
        _no_frames(mp_refuse)
        mp_refuse.setattr(pd, "read_csv", forbid_bt_read)
        r_refuse = CliRunner().invoke(
            app,
            [
                "registry-score",
                "--root",
                str(paths.root),
                "--ledger",
                str(paths.ledger),
                "--out",
                str(out_dir),
                "--backtest-scores",
                str(bt_csv),
            ],
        )
    assert r_refuse.exit_code == 2, r_refuse.output
    assert "2.4.5" in r_refuse.output and not out_dir.exists()

    # Seal 13th origin (2027-11-25): supplies 2027-10 outturns -> all 8 monthly targets reach 12!
    seal_month(12)
    r_ok = CliRunner().invoke(
        app,
        [
            "registry-score",
            "--root",
            str(paths.root),
            "--ledger",
            str(paths.ledger),
            "--out",
            str(out_dir),
            "--backtest-scores",
            str(bt_csv),
        ],
    )
    assert r_ok.exit_code == 0, r_ok.output
    assert (out_dir / "scores.csv").exists()
    assert (out_dir / "cumulative_levels.csv").exists()
    q5_t = pd.read_csv(out_dir / "q5_per_target.csv")
    q5_p = pd.read_csv(out_dir / "q5_pooled.csv")
    h1 = q5_t[(q5_t["horizon"] == 1) & (q5_t["model"] == "chronos2")]
    assert len(h1) == 8 and (h1["n_live"] == 12).all()
    assert np.allclose(h1["backtest_rel_rmsfe"], 0.92)
    assert np.allclose(h1["backtest_ex_covid_rel_rmsfe"], 0.88)
    p_m1 = q5_p[(q5_p["pool"] == "M_h1") & (q5_p["input_mode"] == "live")].iloc[0]
    assert p_m1["n_targets"] == 8
    assert p_m1["backtest_pooled_rel_rmsfe"] == pytest.approx(0.92)
    assert p_m1["backtest_ex_covid_pooled_rel_rmsfe"] == pytest.approx(0.88)


# ------------------------------------------------------------------ Round 1 review items


def test_default_output_folder_is_per_scoring_and_never_overwritten(
    tmp_path: Path, monkeypatch
) -> None:
    syn = build(tmp_path, monkeypatch, 12)
    res = sc.score_registry(syn.paths, CFG, outturns=syn.outturns)
    out = syn.paths.root / "scoring" / origin_at(11).isoformat()
    assert Path(res["out_dir"]) == out and (out / "scores.csv").exists()
    assert res["backtest_comparison"]["included"] is False
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "not included (no backtest scores file provided or found)" in readme
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    _no_frames(monkeypatch)
    with pytest.raises(sc.ScoringRefusedError, match="will not be overwritten"):
        sc.score_registry(syn.paths, CFG, outturns=syn.outturns)
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    # an explicitly requested backtest file that is missing refuses (after the gate)
    with pytest.raises(sc.ScoringRefusedError, match="backtest scores file not found"):
        sc.score_registry(
            syn.paths,
            CFG,
            out_dir=tmp_path / "other",
            outturns=syn.outturns,
            backtest_scores_path=tmp_path / "missing.csv",
            backtest_scores_required=True,
        )
    assert not (tmp_path / "other").exists()


def test_backtest_file_is_recorded(tmp_path: Path, monkeypatch) -> None:
    syn = build(tmp_path, monkeypatch, 12)
    # not required and missing: scored without the comparison, and said so
    res = sc.score_registry(
        syn.paths,
        CFG,
        out_dir=tmp_path / "a",
        outturns=syn.outturns,
        backtest_scores_path=tmp_path / "missing.csv",
    )
    assert res["backtest_comparison"] == {"included": False, "path": None, "source": None}
    bt = tmp_path / "bt.csv"
    pd.DataFrame(
        [
            dict(
                econ="CA",
                target="cpi",
                horizon=1,
                model="ar",
                variant="univariate",
                input_mode="realtime",
                outturn="first_release",
                sample="full",
                window="primary",
                split="all",
                rel_rmsfe=1.0,
            )
        ]
    ).to_csv(bt, index=False)
    res = sc.score_registry(
        syn.paths,
        CFG,
        out_dir=tmp_path / "b",
        outturns=syn.outturns,
        backtest_scores_path=bt,
        backtest_scores_required=True,
    )
    assert res["backtest_comparison"] == {"included": True, "path": str(bt), "source": "file"}
    assert str(bt) in (tmp_path / "b" / "README.md").read_text(encoding="utf-8")


def test_missing_required_backtest_file_is_not_checked_before_the_gate(
    tmp_path: Path, monkeypatch
) -> None:
    syn = build(tmp_path, monkeypatch, 3)
    _no_frames(monkeypatch)
    with pytest.raises(sc.ScoringRefusedError, match="2.4.5"):
        sc.score_registry(
            syn.paths,
            CFG,
            out_dir=tmp_path / "o",
            outturns=syn.outturns,
            backtest_scores_path=tmp_path / "missing.csv",
            backtest_scores_required=True,
        )


def test_configured_threshold_cannot_go_below_twelve(tmp_path: Path, monkeypatch) -> None:
    raw = CFG.model_dump()
    raw["registry"] = {**raw["registry"], "first_scoring_min_origins": 2}
    low = type(CFG)(**raw)
    syn = build(tmp_path, monkeypatch, 3)
    _no_frames(monkeypatch)
    gate = sc.check_scoring_gate(syn.paths, low, outturns=syn.outturns)
    assert gate["min_origins"] == 12 and not gate["ready"]
    assert set(gate["counts"].values()) == {3}
    with pytest.raises(sc.ScoringRefusedError, match="at least 12"):
        sc.score_registry(syn.paths, low, out_dir=tmp_path / "o", outturns=syn.outturns)


def _ar1(rng: np.random.Generator, n: int, phi: float) -> np.ndarray:
    x = np.zeros(n)
    for t in range(1, n):
        x[t] = phi * x[t - 1] + rng.normal()
    return x


def test_quarterly_se_rel_rmsfe_allows_for_overlapping_errors() -> None:
    rng = np.random.default_rng(11)
    em, ea = _ar1(rng, 60, 0.9) + 1.0, _ar1(rng, 60, 0.9)  # persistent errors
    se_m, se_q = sc.se_rel_rmsfe(em, ea, 1, "M"), sc.se_rel_rmsfe(em, ea, 1, "Q")
    assert np.isfinite(se_m) and se_q > se_m
    # quarterly h = 1 uses the same bandwidth (3) as monthly h = 3
    assert se_q == pytest.approx(sc.se_rel_rmsfe(em, ea, 3, "M"), rel=1e-12)


def test_block_jackknife() -> None:
    rng = np.random.default_rng(5)
    n = 60
    shocks = rng.normal(size=n + 2)
    ma2 = shocks[2:] + shocks[1:-1] + shocks[:-2]  # MA(2): three-step overlap
    idx = [f"o{i:03d}" for i in range(n)]
    cells = {
        "a": (pd.Series(ma2**2, index=idx), pd.Series(1.0 + 0.1 * rng.random(n), index=idx)),
    }
    se1 = sc._block_jackknife_se(cells, idx, 1)
    se3 = sc._block_jackknife_se(cells, idx, 3)
    assert np.isfinite(se1) and se3 > se1
    # b = 1 is exactly the delete-one jackknife
    reps = np.array([sc._pooled_stat(cells, drop=o) for o in idx])
    exact = np.sqrt((n - 1) / n * np.sum((reps - reps.mean()) ** 2))
    assert se1 == pytest.approx(exact, rel=1e-12)
    # the delete-b formula by hand at b = 3
    k = n - 2
    reps3 = np.array([sc._pooled_stat(cells, drop=idx[j : j + 3]) for j in range(k)])
    assert se3 == pytest.approx(
        np.sqrt((n - 3) / (3 * k) * np.sum((reps3 - reps3.mean()) ** 2)), rel=1e-12
    )
    # a set of origins can be dropped too
    assert sc._pooled_stat(cells, drop={"o000", "o001"}) == pytest.approx(
        sc._pooled_stat(cells, drop=["o000", "o001"])
    )
    # fewer than two blocks
    assert np.isnan(sc._block_jackknife_se(cells, idx[:5], 3))
    assert np.isfinite(sc._block_jackknife_se(cells, idx[:6], 3))


def test_q5_pooled_reports_distinct_target_periods(scored) -> None:
    syn, res, tables, *_ = scored
    p = tables["q5_pooled"]
    cols = list(p.columns)
    assert cols.index("min_n_target_periods") == cols.index("max_n_origins") + 1
    q = p[p["pool"] == "Q_h1"]
    assert len(q) and (q["max_n_target_periods"] <= 5).all()
    assert (q["max_n_target_periods"] < q["max_n_origins"]).all()
    m = p[(p["pool"] == "M_h1") & (p["model"] == "tirex") & (p["input_mode"] == "live")]
    assert len(m) == 1
    assert (m["min_n_target_periods"] == m["n_origins"]).all()
    assert (m["max_n_target_periods"] == m["n_origins"]).all()
    # realtime: EA/retail lost one first release to the late-release flag (§8)
    r = p[(p["pool"] == "M_h1") & (p["model"] == "tirex") & (p["input_mode"] == "realtime")]
    assert r["max_n_target_periods"].iloc[0] == r["n_origins"].iloc[0] == N_ORIGINS
    assert r["min_n_target_periods"].iloc[0] == N_ORIGINS - 1
    assert set(p.loc[p["pool"].str.startswith("Q"), "overlap_caveat"]) == {sc.OVERLAP_CAVEAT}
    assert "3h" in sc.OVERLAP_CAVEAT and "overstate evidence" in sc.OVERLAP_CAVEAT


def test_partial_cumulative_key_mismatch_raises(scored) -> None:
    syn, *_ = scored
    out_df, cum = syn.outturns
    bad = cum.copy()
    bad.loc[bad.index[0], "last_period"] = "1999-01"
    with pytest.raises(RuntimeError, match="matched no cumulative outturn"):
        sc.load_live_scored_frames(syn.paths, CFG, (out_df, bad))


def test_late_realtime_first_releases_are_counted(scored) -> None:
    syn, res, tables, *_, out = scored
    lfr = tables["late_first_releases"]
    assert list(lfr.columns) == sc.LATE_FR_COLS
    row = lfr[(lfr["econ"] == LATE_RELEASE[0]) & (lfr["target"] == LATE_RELEASE[1])]
    per = syn.periods[(origin_at(0).isoformat(), "realtime", *LATE_RELEASE, 1)]
    assert len(row) == 1 and row["n_late_excluded"].iloc[0] == 1
    assert row["late_periods"].iloc[0] == per
    assert row["n_first_releases"].iloc[0] >= N_ORIGINS
    assert lfr["n_late_excluded"].sum() == 1  # the live late flag is not counted (2.4.2)
    readme = (out / "README.md").read_text(encoding="utf-8")
    assert "excluded from first-release scoring (§8): 1" in readme


def test_in_memory_backtest_is_recorded(scored) -> None:
    syn, res, tables, *_, out = scored
    assert res["backtest_comparison"] == {
        "included": True,
        "path": None,
        "source": "in-memory frame",
    }
    assert "in-memory frame" in (out / "README.md").read_text(encoding="utf-8")
