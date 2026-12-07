"""Phase 1 smoke test: the package imports and the config loads."""

import ffcast


def test_package_imports() -> None:
    assert ffcast.__name__ == "ffcast"


def test_stage3_keeps_every_model_when_task_ids_repeat(tmp_path):
    """Task ids repeat across models (same target, same variant); stage 3 must report all of
    them rather than the last model only (regression: 2026-11-18)."""
    import json

    from ffcast.models.smoke import stage3

    w = tmp_path
    (w / "requests").mkdir()
    (w / "responses").mkdir()
    (w / "bench_rows.json").write_text("[]", encoding="utf-8")
    meta = {}
    for m in ("alpha", "beta"):
        meta[f"{m}:CA.gdp.univariate"] = {
            "tid": "CA.gdp.univariate",
            "econ": "CA",
            "target": "gdp",
            "model": m,
            "variant": "univariate",
            "horizon": 2,
            "lo": -10.0,
            "hi": 10.0,
            "expected_step1": "2024-Q2",
            "n_vars": 1,
        }
        (w / "requests" / f"{m}.json").write_text(
            json.dumps({"weights_digest": "abc123def456xyz"}), encoding="utf-8"
        )
        (w / "responses" / f"{m}.json").write_text(
            json.dumps(
                {
                    "results": {
                        "CA.gdp.univariate": {
                            "quantiles": [[0.0, 0.5, 1.0], [0.0, 0.5, 1.0]],
                            "runtime_s": 0.1,
                        }
                    },
                    "errors": {},
                    "versions": {},
                    "wall_s": 1.0,
                }
            ),
            encoding="utf-8",
        )
    (w / "task_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    df = stage3(w, w / "out.csv")
    checked = df[df["variant"] != "wall"]
    assert sorted(checked["model"]) == ["alpha", "beta"]
    assert checked["ok"].all()
    assert sorted(df[df["variant"] == "wall"]["model"]) == ["alpha", "beta"]


def test_smoke_run_benchmarks_passes_em_initialization(monkeypatch):
    import copy
    import datetime as dt

    import numpy as np
    import pandas as pd

    from ffcast.config import load_config
    from ffcast.models import smoke
    from ffcast.models.interface import QuantileForecast
    from ffcast.models.panel import Panel

    seen_kwargs: list[dict] = []

    class _FakeDFM:
        def __init__(
            self,
            factors,
            factor_order,
            idiosyncratic_ar1,
            max_vars,
            maxiter=200,
            em_initialization=True,
        ) -> None:
            seen_kwargs.append(
                {
                    "factors": factors,
                    "factor_order": factor_order,
                    "idiosyncratic_ar1": idiosyncratic_ar1,
                    "max_vars": max_vars,
                    "maxiter": maxiter,
                    "em_initialization": em_initialization,
                }
            )

        def forecast(
            self, monthly, horizon, quantiles, quarterly=None, target_is_quarterly=False
        ) -> QuantileForecast:
            qs = tuple(quantiles)
            return QuantileForecast(
                qs,
                np.zeros((horizon, len(qs)), dtype=float),
                np.zeros(horizon, dtype=float),
                {"step1_period": "2024-01", "n_monthly": monthly.shape[1]},
            )

    monkeypatch.setattr(smoke, "DynamicFactorMQBench", _FakeDFM)

    idx = [f"{y}-{m:02d}" for y in range(2020, 2024) for m in range(1, 13)]
    tr = pd.Series(np.sin(np.arange(len(idx)) * 0.3), index=idx, name="s1")
    lv = pd.Series(100.0 + np.cumsum(tr.to_numpy()), index=idx, name="s1")
    panel = Panel(
        origin=dt.date(2024, 1, 25),
        econ="CA",
        target="unemp",
        target_sid="s1",
        source_role="primary",
        freq="M",
        kind="diff",
        target_levels=lv,
        target_tr=tr,
        monthly=tr.to_frame(),
        quarterly=pd.DataFrame(),
    )

    cfg = load_config()
    out = smoke.run_benchmarks(cfg, panel, horizon=2, qs=(0.1, 0.5, 0.9))
    assert "dfm" in out and out["dfm"][0] is not None
    assert seen_kwargs[-1]["em_initialization"] is False

    models_copy = copy.deepcopy(cfg.models)
    models_copy["benchmarks"]["dfm"].pop("em_initialization", None)
    cfg_omitted = cfg.model_copy(update={"models": models_copy})
    out2 = smoke.run_benchmarks(cfg_omitted, panel, horizon=2, qs=(0.1, 0.5, 0.9))
    assert "dfm" in out2 and out2["dfm"][0] is not None
    assert seen_kwargs[-1]["em_initialization"] is True
