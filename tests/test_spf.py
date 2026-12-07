"""ECB SPF parsing and survey-definition arithmetic on synthetic inputs."""

from __future__ import annotations

import datetime as dt
import zipfile

import numpy as np
import pandas as pd
import pytest

from ffcast.eval import spf
from ffcast.eval.spf_rounds import parse_window


def test_parse_window_phrasings():
    assert parse_window("The survey was conducted between 2 and 7 October 2026.") == (
        dt.date(2026, 10, 2),
        dt.date(2026, 10, 7),
    )
    assert parse_window("conducted between 30 June and 4 July 2025") == (
        dt.date(2025, 6, 30),
        dt.date(2025, 7, 4),
    )
    assert parse_window("conducted between 31 of March and 6 April 2016") == (
        dt.date(2016, 3, 31),
        dt.date(2016, 4, 6),
    )
    assert parse_window("The survey was conducted between 4 and 11 January.", 2017) == (
        dt.date(2017, 1, 4),
        dt.date(2017, 1, 11),
    )
    assert parse_window("The survey was conducted on 1–11 October 2021 with 58 responses") == (
        dt.date(2021, 10, 1),
        dt.date(2021, 10, 11),
    )
    assert parse_window("conducted over 4–10 April. The total", 2018) == (
        dt.date(2018, 4, 4),
        dt.date(2018, 4, 10),
    )
    assert parse_window("was conducted between 7 and 13 of January 2020; 72 responses") == (
        dt.date(2020, 1, 7),
        dt.date(2020, 1, 13),
    )
    assert parse_window("the round conducted in the first quarter of 2026") is None
    assert parse_window("between 4 and 11 January.") is None  # no year and no round year


def test_load_microdata_from_synthetic_zip(tmp_path):
    csv = (
        "INFLATION EXPECTATIONS; YEAR-ON-YEAR CHANGE IN HICP,,,\n"
        "TARGET_PERIOD,FCT_SOURCE,POINT,TN1_0\n"
        "2024,1,2.5,0\n2024,6,2.4,0\n2025Jun,1,2.1,\n2025Jun,6,,\n2029,1,2.0,\n"
        ",,,\n"
        "GROWTH EXPECTATIONS; YEAR-ON-YEAR CHANGE IN REAL GDP,,,\n"
        "TARGET_PERIOD,FCT_SOURCE,POINT,TN1_0\n"
        "2025Q1,1,1.2,\n2025,1,1.3,\n"
        ",,,\nASSUMPTIONS,,,\nTARGET_PERIOD,FCT_SOURCE,IR,OIL\n2024,1,3.5,80\n"
    )
    z = tmp_path / "spf.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("2024Q3.csv", "﻿" + csv)
    m = spf.load_microdata(z)
    assert len(m) == 6  # the empty POINT and the ASSUMPTIONS block are dropped
    assert set(m["variable"]) == {"HICP", "RGDP"}
    tt = dict(zip(m["target"], m["target_type"], strict=False))
    assert (
        tt["2024"] == "calendar"
        and tt["2025Jun"] == "rolling_m"
        and tt["2025Q1"] == "rolling_q"
        and tt["2029"] == "longterm"
    )


def test_survey_definitions_on_level_paths():
    idx = [f"{y}-{mo:02d}" for y in range(2023, 2027) for mo in range(1, 13)]
    path = pd.Series(100 * 1.02 ** (np.arange(len(idx)) / 12), index=idx)
    assert spf.survey_value(path, "HICP", "2025", "M") == pytest.approx(2.0, abs=1e-9)
    assert spf.survey_value(path, "HICP", "2025Jun", "M") == pytest.approx(2.0, abs=1e-9)
    assert spf.survey_value(path, "HICP", "2027", "M") is None  # incomplete year
    u = pd.Series(np.linspace(6, 7, len(idx)), index=idx)
    assert spf.survey_value(u, "UNEM", "2025", "M") == pytest.approx(
        u[[p.startswith("2025") for p in idx]].mean()
    )
    assert spf.survey_value(u, "UNEM", "2025May", "M") == pytest.approx(float(u["2025-05"]))
    qidx = [f"{y}-Q{q}" for y in range(2023, 2028) for q in range(1, 5)]
    q = pd.Series(100 * 1.01 ** np.arange(len(qidx)), index=qidx)
    assert spf.survey_value(q, "RGDP", "2025Q1", "Q") == pytest.approx(100 * (1.01**4 - 1))
    assert spf.survey_value(q, "RGDP", "2025", "Q") == pytest.approx(100 * (1.01**4 - 1))
    # level path from a point path in log-differences
    lp = spf.level_path(
        pd.Series({"2024-04": 100.0, "2024-05": 101.0}), np.array([1.0, 1.0]), "log_diff", "M"
    )
    assert list(lp.index) == ["2024-04", "2024-05", "2024-06", "2024-07"]
    assert lp["2024-07"] == pytest.approx(101.0 * np.exp(0.02))
    assert spf._horizon("M", "2024-05", 2024) == 31 and spf._horizon("Q", "2024-Q1", 2024) == 11


def test_fixed_event_rows_and_within_transform():
    df = pd.DataFrame(
        {
            "forecaster": [1, 1, 1, 2, 2],
            "variable": ["HICP"] * 5,
            "target": ["2025"] * 5,
            "round": ["2024Q1", "2024Q2", "2024Q3", "2024Q1", "2024Q2"],
            "point": [2.0, 2.2, 2.1, 1.8, 1.9],
            "first_release": [2.3] * 5,
        }
    )
    fe = spf.fixed_event_rows(df, "forecaster", "first_release")
    assert len(fe) == 3
    r1 = fe[fe["id"] == 1].sort_values("round")
    assert r1["revision"].tolist() == pytest.approx([0.2, -0.1]) and r1[
        "error"
    ].tolist() == pytest.approx([0.1, 0.2])
    w = spf._within(fe, "id")
    assert abs(w.groupby("id")["error"].mean()).max() < 1e-12


def test_fixed_event_rows_per_row_outturn_nan_first_round_and_dedup():
    df = pd.DataFrame(
        {
            "model": ["ar"] * 5,
            "variable": ["UNEM"] * 5,
            "target": ["2024"] * 5,
            "round": ["2024Q1", "2024Q2", "2024Q3", "2024Q3", "2024Q4"],
            "point": [6.5, 6.8, 7.0, 7.0, 6.9],
            # Round 0 missing outturn; round 1 fallback outturn; rounds 2..3 primary outturn
            "first_release": [np.nan, 7.2, 7.5, 7.5, 7.5],
        }
    )
    fe = spf.fixed_event_rows(df, "model", "first_release")
    assert list(fe["round"]) == ["2024Q2", "2024Q3", "2024Q4"]
    assert fe["revision"].tolist() == pytest.approx([0.3, 0.2, -0.1])
    assert fe["error"].tolist() == pytest.approx([7.2 - 6.8, 7.5 - 7.0, 7.5 - 6.9])

    empty_df = spf.fixed_event_rows(
        df.assign(first_release=np.nan),
        "model",
        "first_release",
    )
    assert empty_df.empty
    assert list(empty_df.columns) == ["id", "variable", "target", "round", "revision", "error"]


def _synthetic_spf_switch_fixture():
    from ffcast.config import load_config

    cfg = load_config()
    fm_members = list(cfg.models["benchmarks"]["combo_fm"]["of"])
    rounds_for_target = {
        "2022": ["2021Q2", "2021Q3", "2021Q4", "2022Q1", "2022Q2"],
        "2023": ["2022Q2", "2022Q3", "2022Q4", "2023Q1", "2023Q2"],
        "2024": ["2023Q2", "2023Q3", "2023Q4", "2024Q1", "2024Q2"],
        "2025": ["2024Q2", "2024Q3", "2024Q4", "2025Q1", "2025Q2"],
    }
    all_rounds = sorted({r for rs in rounds_for_target.values() for r in rs})
    rounds = {r: {"start": "2024-01-01", "end": "2024-01-07"} for r in all_rounds}

    var_sids = {
        "UNEM": ("rtd:M.S0.S.L_UNETO.F", "oecd:EA.M.UNEMP.PT_LF._T"),
        "RGDP": ("rtd:Q.S0.S.G_GDPM_TO_C.E", "oecd:EA.Q.B1GQ_Q.XDC._T"),
    }
    # Distinct outturns per source; for 2025 primary is NaN so survey falls back to OECD
    out_rows = []
    out_map: dict[tuple[str, str, str], tuple[float, float]] = {}
    for var_idx, (var, (prim_sid, fb_sid)) in enumerate(var_sids.items()):
        for t_idx, target in enumerate(rounds_for_target):
            base = 5.0 + var_idx * 2.0 + 0.4 * t_idx
            fb_fr, fb_rev = base, base + 0.2
            if target == "2025":
                pr_fr, pr_rev = np.nan, np.nan
            else:
                # Large offset between primary and fallback so wrong routing changes beta sharply
                pr_fr, pr_rev = base + 8.0, base + 8.3
            out_map[(var, target, fb_sid)] = (fb_fr, fb_rev)
            out_map[(var, target, prim_sid)] = (pr_fr, pr_rev)
            out_rows.append(
                {
                    "variable": var,
                    "target": target,
                    "series_id": fb_sid,
                    "first_release": fb_fr,
                    "revised_12m": fb_rev,
                }
            )
            out_rows.append(
                {
                    "variable": var,
                    "target": target,
                    "series_id": prim_sid,
                    "first_release": pr_fr,
                    "revised_12m": pr_rev,
                }
            )
    outturns = pd.DataFrame(out_rows)

    # Non-constant cumulative paths so revisions vary across k=1..4 (fallback k=0..2, primary k=3..4)
    step_offsets = [0.0, 0.3, 0.8, 2.0, 3.7]
    micro_rows = []
    point_rows = []
    for var_idx, (var, (prim_sid, fb_sid)) in enumerate(var_sids.items()):
        for t_idx, (target, rlist) in enumerate(rounds_for_target.items()):
            for k, rnd in enumerate(rlist):
                p_base = 2.0 + 0.3 * var_idx + 0.25 * t_idx + step_offsets[k] * (1.0 + 0.1 * t_idx)
                for f_idx, fid in enumerate((101, 102, 103)):
                    micro_rows.append(
                        {
                            "round": rnd,
                            "variable": var,
                            "target": target,
                            "forecaster": fid,
                            "point": p_base + (f_idx - 1) * (0.15 + 0.03 * k),
                            "target_type": "calendar",
                        }
                    )
                is_prim = k >= 3
                sid = prim_sid if is_prim else fb_sid
                role = "primary" if is_prim else "fallback"
                point_rows.append(
                    {
                        "round": rnd,
                        "variable": var,
                        "target": target,
                        "model": "ar",
                        "point": p_base + 0.1,
                        "series_id": sid,
                        "source_role": role,
                    }
                )
                for m_idx, m in enumerate(fm_members):
                    point_rows.append(
                        {
                            "round": rnd,
                            "variable": var,
                            "target": target,
                            "model": m,
                            "point": p_base + (m_idx - 2) * 0.05,
                            "series_id": sid,
                            "source_role": role,
                        }
                    )
    # Rolling target rows must be ignored by calendar-year regressions
    micro_rows.append(
        {
            "round": "2024Q1",
            "variable": "UNEM",
            "target": "2025Jun",
            "forecaster": 101,
            "point": 6.1,
            "target_type": "rolling_m",
        }
    )
    point_rows.append(
        {
            "round": "2024Q1",
            "variable": "UNEM",
            "target": "2025Jun",
            "model": "ar",
            "point": 6.2,
            "series_id": "rtd:M.S0.S.L_UNETO.F",
            "source_role": "primary",
        }
    )
    return cfg, pd.DataFrame(micro_rows), pd.DataFrame(point_rows), outturns, rounds, out_map


def test_spf_regressions_source_switch_no_duplication_and_outturn_routing():
    from ffcast.eval.bias import _hac_ols

    cfg, micro, points, outturns, rounds, out_map = _synthetic_spf_switch_fixture()

    # 1. survey_outturns deduplicates to 1 row per (variable, target), preferring primary else fallback
    so = spf.survey_outturns(cfg, outturns, points)
    assert len(so) == 8
    assert not so.duplicated(["variable", "target"]).any()
    so_idx = so.set_index(["variable", "target"])
    assert so_idx.loc[("UNEM", "2024"), "first_release"] == pytest.approx(
        out_map[("UNEM", "2024", "rtd:M.S0.S.L_UNETO.F")][0]
    )
    assert so_idx.loc[("UNEM", "2025"), "first_release"] == pytest.approx(
        out_map[("UNEM", "2025", "oecd:EA.M.UNEMP.PT_LF._T")][0]
    )
    assert so_idx.loc[("RGDP", "2024"), "first_release"] == pytest.approx(
        out_map[("RGDP", "2024", "rtd:Q.S0.S.G_GDPM_TO_C.E")][0]
    )
    assert so_idx.loc[("RGDP", "2025"), "first_release"] == pytest.approx(
        out_map[("RGDP", "2025", "oecd:EA.Q.B1GQ_Q.XDC._T")][0]
    )

    # Custom synthetic series_ids not in cfg also resolve primary via points.source_role == "primary"
    custom_out = pd.DataFrame(
        [
            {
                "variable": "CUSTOM",
                "target": "2024",
                "series_id": "fb:x",
                "first_release": 1.0,
                "revised_12m": 1.1,
            },
            {
                "variable": "CUSTOM",
                "target": "2024",
                "series_id": "pr:x",
                "first_release": 9.0,
                "revised_12m": np.nan,
            },
        ]
    )
    custom_pts = pd.DataFrame(
        [{"variable": "CUSTOM", "series_id": "pr:x", "source_role": "primary"}]
    )
    c_so = spf.survey_outturns(cfg, custom_out, custom_pts)
    assert len(c_so) == 1
    assert c_so.iloc[0]["first_release"] == pytest.approx(9.0)
    assert c_so.iloc[0]["revised_12m"] == pytest.approx(1.1)

    # 2. spf_regressions: exact n counts (never doubled), combo_fm formed, and exact beta per routing rule
    reg = spf.spf_regressions(cfg, micro, points, outturns, rounds)
    r_fr = reg[reg["outturn"] == "first_release"].set_index(["who", "variable"])

    for var in ("UNEM", "RGDP"):
        # Survey: 4 targets * 4 consecutive transitions = 16 for consensus, 3 * 16 = 48 for individual FE
        assert r_fr.loc[("spf_consensus", var), "n"] == 16
        assert r_fr.loc[("spf_individual_fe", var), "n"] == 48
        assert r_fr.loc[("spf_individual_fe", var), "n_ids"] == 3
        # Models: 3 targets * 4 transitions + 2 fallback transitions on 2025 (primary NaN) = 14
        assert r_fr.loc[("model:ar", var), "n"] == 14
        assert r_fr.loc[("model:combo_fm", var), "n"] == 14

        # Verify consensus beta matches primary-else-fallback outturn (and NOT pure fallback)
        cal_micro = micro[(micro["variable"] == var) & (micro["target_type"] == "calendar")].merge(
            so, on=["variable", "target"], how="left"
        )
        cons_df = (
            cal_micro.groupby(["round", "variable", "target", "first_release"], dropna=False)[
                "point"
            ]
            .mean()
            .reset_index()
            .assign(forecaster="consensus")
        )
        fe_cons = spf.fixed_event_rows(cons_df, "forecaster", "first_release")
        assert (fe_cons["revision"] != 0.0).all()
        exp_b_cons, *_ = _hac_ols(fe_cons["error"].to_numpy(), fe_cons["revision"].to_numpy(), 3)
        assert r_fr.loc[("spf_consensus", var), "beta"] == pytest.approx(exp_b_cons, abs=1e-12)

        # Verify individual FE beta
        fe_ind = spf.fixed_event_rows(cal_micro, "forecaster", "first_release")
        assert (fe_ind["revision"] != 0.0).all()
        w_ind = spf._within(fe_ind, "id")
        exp_b_ind, *_ = _hac_ols(w_ind["error"].to_numpy(), w_ind["revision"].to_numpy(), 3)
        assert r_fr.loc[("spf_individual_fe", var), "beta"] == pytest.approx(exp_b_ind, abs=1e-12)

        # Verify model:ar uses oecd outturn at k=1,2 and rtd outturn at k=3,4
        ar_pts = points[
            (points["variable"] == var)
            & (points["model"] == "ar")
            & (points["target"].str.len() == 4)
        ].copy()
        ar_pts["first_release"] = [
            out_map[(r.variable, r.target, r.series_id)][0] for r in ar_pts.itertuples()
        ]
        fe_ar = spf.fixed_event_rows(ar_pts, "model", "first_release")
        assert len(fe_ar) == 14
        assert (fe_ar["revision"] != 0.0).all()
        exp_b_ar, *_ = _hac_ols(fe_ar["error"].to_numpy(), fe_ar["revision"].to_numpy(), 3)
        assert r_fr.loc[("model:ar", var), "beta"] == pytest.approx(exp_b_ar, abs=1e-12)

        # Counterfactual check: if model:ar had used survey_outturns (primary everywhere), beta would differ
        ar_wrong = ar_pts.drop(columns="first_release").merge(
            so, on=["variable", "target"], how="left"
        )
        fe_wrong = spf.fixed_event_rows(ar_wrong, "model", "first_release")
        wrong_b_ar, *_ = _hac_ols(fe_wrong["error"].to_numpy(), fe_wrong["revision"].to_numpy(), 3)
        assert abs(r_fr.loc[("model:ar", var), "beta"] - wrong_b_ar) > 0.5

    # Missing one foundation-model member suppresses combo_fm
    reg_incomplete = spf.spf_regressions(
        cfg, micro, points[points["model"] != "tirex2"], outturns, rounds
    )
    assert "model:combo_fm" not in set(reg_incomplete["who"])


def test_recompute_spf_regressions_from_store_and_overwrite_guards(tmp_path):
    import json

    from ffcast.data.raw import RawStore

    cfg, micro, points, outturns, rounds, _ = _synthetic_spf_switch_fixture()
    spf_dir = tmp_path / "spf"
    spf_dir.mkdir()
    micro.to_parquet(spf_dir / "spf_microdata.parquet", index=False)
    points.to_parquet(spf_dir / "model_points.parquet", index=False)
    outturns.to_parquet(spf_dir / "outturns_spf.parquet", index=False)

    day = dt.date(2026, 12, 1)
    store = RawStore(root=tmp_path / "raw", today=day)
    wdir = store.dir_for("ecb-spf", day)
    wdir.mkdir(parents=True, exist_ok=True)
    (wdir / "survey_windows.json").write_text(json.dumps({"rounds": rounds}), encoding="utf-8")

    expected = spf.spf_regressions(cfg, micro, points, outturns, rounds)
    out_csv = tmp_path / "recomputed" / "bias_spf_recomputed.csv"
    got = spf.recompute_spf_regressions_from_store(
        cfg, spf_root=spf_dir, store=store, out_csv=out_csv
    )
    pd.testing.assert_frame_equal(got, expected)
    assert out_csv.exists()
    pd.testing.assert_frame_equal(pd.read_csv(out_csv), expected)

    # Refuses to overwrite an existing file
    sentinel = out_csv.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="overwrite"):
        spf.recompute_spf_regressions_from_store(
            cfg, spf_root=spf_dir, store=store, out_csv=out_csv
        )
    assert out_csv.read_text(encoding="utf-8") == sentinel

    # Refuses to write the published bias_spf_fixed_event.csv or SUMMARY.md
    with pytest.raises(ValueError, match="protected"):
        spf.recompute_spf_regressions_from_store(
            cfg,
            spf_root=spf_dir,
            store=store,
            out_csv=spf.BACKTEST_ROOT / "tables" / "bias_spf_fixed_event.csv",
        )
    with pytest.raises(ValueError, match="protected"):
        spf.recompute_spf_regressions_from_store(
            cfg, spf_root=spf_dir, store=store, out_csv=tmp_path / "SUMMARY.md"
        )
