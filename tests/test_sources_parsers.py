"""Parser tests on inline synthetic files shaped like the real ones."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from ffcast.data.sources import ecb_rtd, oecd
from ffcast.data.store import as_of

RTD_CSV = """KEY,FREQ,REF_AREA,ADJUSTMENT,RT_ECON_CONCEPT,RT_DENOM,TIME_PERIOD,OBS_VALUE,OBS_STATUS,ACTION,VALID_FROM,VALID_TO
RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2000-Q1,100.0,A,Replace,2001-01-03T14:30:00Z,
RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2000-Q1,101.0,A,Replace,2001-03-07T14:30:00Z,
RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2000-Q2,200.0,A,Replace,2001-03-07T14:30:00Z,
RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,1990-Q1,5.0,A,Replace,2001-01-03T14:30:00Z,
RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,1990-Q1,,,Delete,,2002-05-02T13:30:00Z
"""


def test_rtd_changelog_as_of(tmp_path: Path):
    p = tmp_path / "rtd.csv"
    p.write_text(RTD_CSV, encoding="utf-8")
    table, problems = ecb_rtd.normalise(p)
    assert problems == []
    sid = "rtd:Q.S0.S.G_GDPM_TO_C.E"
    v1 = as_of(table, [sid], dt.date(2001, 2, 1))[sid]
    assert v1.to_dict() == {"1990-Q1": 5.0, "2000-Q1": 100.0}
    v2 = as_of(table, [sid], dt.date(2001, 4, 1))[sid]
    assert v2.to_dict() == {"1990-Q1": 5.0, "2000-Q1": 101.0, "2000-Q2": 200.0}
    v3 = as_of(table, [sid], dt.date(2002, 6, 1))[sid]
    assert v3.to_dict() == {"2000-Q1": 101.0, "2000-Q2": 200.0}  # 1990-Q1 deleted
    # same-day strictness: the 2001-03-07 vintage is not visible at an origin on 2001-03-07
    assert as_of(table, [sid], dt.date(2001, 3, 7))[sid].to_dict() == v1.to_dict()


def test_rtd_replace_without_date_is_a_problem_not_a_guess(tmp_path: Path):
    bad = RTD_CSV + "RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2000-Q3,300.0,A,Replace,,\n"
    p = tmp_path / "rtd.csv"
    p.write_text(bad, encoding="utf-8")
    table, problems = ecb_rtd.normalise(p)
    assert len(problems) == 1 and "without VALID_FROM" in problems[0]
    assert "2000-Q3" not in set(table["ref_period"])


OECD_CSV = """DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,EDITION,TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT_MULT,DECIMALS,BASE_PER
X,CAN,M,CP,IX,_Z,202401,2023-10,100.0,A,0,0,2015
X,CAN,M,CP,IX,_Z,202401,2023-11,101.0,A,0,0,2015
X,CAN,M,CP,IX,_Z,202402,2023-10,100.0,A,0,0,2015
X,CAN,M,CP,IX,_Z,202402,2023-11,101.5,A,0,0,2015
X,CAN,M,CP,IX,_Z,202402,2023-12,102.0,A,0,0,2015
X,CAN,M,CP,IX,_Z,202403,2023-11,101.5,A,0,0,2015
X,CAN,M,CP,IX,_Z,202403,2023-12,102.0,A,0,0,2015
X,CAN,M,CP,IX,_Z,202403,2024-01,103.0,A,0,0,2015
"""


def test_oecd_editions_to_changelog_same_month_rule(tmp_path: Path):
    p = tmp_path / "oecd.csv"
    p.write_text(OECD_CSV, encoding="utf-8")
    table = oecd.normalise(p, rule="same_month_eve", day_of_month=25)
    sid = "oecd:CAN.M.CP.IX._Z"
    assert set(table["vintage_date"]) == {
        dt.date(2024, 1, 24),
        dt.date(2024, 2, 24),
        dt.date(2024, 3, 24),
    }
    # origin 24 Feb 2024 (strict): only the January edition is visible
    assert as_of(table, [sid], dt.date(2024, 2, 24))[sid].to_dict() == {
        "2023-10": 100.0,
        "2023-11": 101.0,
    }
    # origin 25 Feb (the origin day): February edition visible, revision to 2023-11 applied
    assert as_of(table, [sid], dt.date(2024, 2, 25))[sid].to_dict() == {
        "2023-10": 100.0,
        "2023-11": 101.5,
        "2023-12": 102.0,
    }
    # March edition dropped 2023-10: it must disappear, not persist from an older edition
    assert as_of(table, [sid], dt.date(2024, 4, 1))[sid].to_dict() == {
        "2023-11": 101.5,
        "2023-12": 102.0,
        "2024-01": 103.0,
    }


def test_oecd_same_month_rule_visible_at_every_origin(tmp_path: Path):
    """Under same_month_eve, edition M must be visible at the month-M origin for every month,
    including months where the origin rolls forward over a weekend."""
    from ffcast.data.sources.oecd import edition_vintage_date
    from ffcast.origins import origin_date

    for y in range(2015, 2027):
        for m in range(1, 13):
            ed = f"{y}{m:02d}"
            vd = edition_vintage_date(ed, "same_month_eve", 25)
            o = origin_date(y, m, 25)
            assert vd < o, (ed, vd, o)
            vd_c = edition_vintage_date(ed, "conservative", 25)
            assert vd_c > o, (ed, vd_c, o)


def test_oecd_conservative_rule_shifts_to_next_month(tmp_path: Path):
    p = tmp_path / "oecd.csv"
    p.write_text(OECD_CSV, encoding="utf-8")
    table = oecd.normalise(p, rule="conservative", day_of_month=25)
    assert set(table["vintage_date"]) == {
        dt.date(2024, 2, 1),
        dt.date(2024, 3, 1),
        dt.date(2024, 4, 1),
    }
    sid = "oecd:CAN.M.CP.IX._Z"
    assert as_of(table, [sid], dt.date(2024, 2, 25))[sid].to_dict() == {
        "2023-10": 100.0,
        "2023-11": 101.0,
    }


def test_oecd_edition_content_check(tmp_path: Path):
    p = tmp_path / "oecd.csv"
    p.write_text(OECD_CSV, encoding="utf-8")
    chk = oecd.edition_content_check(p)
    assert chk["lag_months"].tolist() == [2, 2, 2]


def test_statcan_manual_latest_selects_one_vector_by_labels(tmp_path: Path):
    import datetime as dt
    import zipfile

    import pytest

    from ffcast.data.sources import statcan

    csv = (
        '"REF_DATE","GEO","DGUID","Products and product groups","UOM","UOM_ID","SCALAR_FACTOR",'
        '"SCALAR_ID","VECTOR","COORDINATE","VALUE","STATUS","SYMBOL","TERMINATED","DECIMALS"\n'
        '"2020-01","Canada","2016A000011124","All-items","2002=100","17","units","0","v41690973","2.2","136.8","","","","1"\n'
        '"2020-01","Canada","2016A000011124","All-items excluding food and energy","2002=100","17","units","0","v41691233","2.9","131.0","","","","1"\n'
        '"2020-02","Canada","2016A000011124","All-items excluding food and energy","2002=100","17","units","0","v41691233","2.9","131.5","","","","1"\n'
        '"2020-03","Canada","2016A000011124","All-items excluding food and energy","2002=100","17","units","0","v41691233","2.9","","..","","","1"\n'
        '"2020-01","Ontario","2016A000235","All-items excluding food and energy","2002=100","17","units","0","v41691999","9.9","130.0","","","","1"\n'
    )
    z = tmp_path / "18100004-eng.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("18100004.csv", "\ufeff" + csv)
        zf.writestr("18100004_MetaData.csv", "x")
    member = {"GEO": "Canada", "Products and product groups": "All-items excluding food and energy"}
    table, sid = statcan.normalise_manual_latest(z, "18100004", member, dt.date(2026, 11, 18))
    assert sid == "statcan:18100004:v41691233"
    got = dict(zip(table["ref_period"], table["value"], strict=True))
    assert got == {"2020-01": 131.0, "2020-02": 131.5}  # '..' row dropped, Ontario excluded
    assert set(table["vintage_date"]) == {dt.date(2026, 11, 18)}
    with pytest.raises(ValueError, match="available"):
        statcan.select_member(
            statcan.read_table_zip(z), {"GEO": "Canada", "Products and product groups": "Core"}
        )
    with pytest.raises(ValueError, match="vectors"):
        statcan.select_member(
            statcan.read_table_zip(z),
            {"Products and product groups": "All-items excluding food and energy"},
        )


def test_statcan_wds_vector_json_parses_monthly_and_quarterly(tmp_path: Path):
    import json

    import pytest

    from ffcast.data.sources import statcan

    def pt(ref, val, freq, status=0, release="2026-11-16T08:30"):
        return {
            "refPer": ref,
            "value": val,
            "decimals": 1,
            "scalarFactorCode": 0,
            "symbolCode": 0,
            "statusCode": status,
            "securityLevelCode": 0,
            "releaseTime": release,
            "frequencyCode": freq,
        }

    monthly = [
        {
            "status": "SUCCESS",
            "object": {
                "responseStatusCode": 0,
                "productId": 18100256,
                "coordinate": "1.9.0.0.0.0.0.0.0.0",
                "vectorId": 1675033092,
                "vectorDataPoint": [
                    pt("2026-07-01", 158.5, 6, status=8),  # 'F' too unreliable: dropped
                    pt("2026-08-01", 158.9, 6, status=3),  # quality 'A': kept
                    pt("2026-09-01", None, 6, status=1),  # '..' not available
                    pt("2026-10-01", 159.2, 6),
                ],
            },
        }
    ]
    pm = tmp_path / "18100256_v1675033092.json"
    pm.write_text(json.dumps(monthly), encoding="utf-8")
    table, sid = statcan.normalise_wds_latest(pm, "18100256", 1675033092, dt.date(2026, 11, 18))
    assert sid == "statcan:18100256:v1675033092"
    assert dict(zip(table["ref_period"], table["value"], strict=True)) == {
        "2026-08": 158.9,
        "2026-10": 159.2,
    }
    assert set(table["vintage_date"]) == {dt.date(2026, 11, 18)}
    with pytest.raises(ValueError, match="wanted v41690973"):
        statcan.normalise_wds_latest(pm, "18100256", "v41690973", dt.date(2026, 11, 18))

    quarterly = [
        {
            "status": "SUCCESS",
            "object": {
                "productId": 36100104,
                "vectorId": 62305752,
                "vectorDataPoint": [pt("2026-01-01", 2400000, 9), pt("2026-04-01", 2410000, 9)],
            },
        }
    ]
    pq = tmp_path / "36100104_v62305752.json"
    pq.write_text(json.dumps(quarterly), encoding="utf-8")
    _, vid, ser, info = statcan.parse_vector_json(pq)
    assert vid == "62305752" and list(ser.index) == ["2026-Q1", "2026-Q2"]
    assert info["frequencyCode"] == 9 and info["last_release_time"] == "2026-11-16T08:30"
    pq.write_text(json.dumps([{"status": "FAILED", "object": "bad vector"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="not SUCCESS"):
        statcan.parse_vector_json(pq)


class _FakeResp:
    def __init__(self, status_code: int, content: bytes, url: str) -> None:
        self.status_code = status_code
        self.content = content
        self.url = url


def test_raw_store_diagnostic_vs_required_failures(tmp_path: Path, monkeypatch):
    import pytest

    from ffcast.data import raw
    from ffcast.data.raw import DownloadError, RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=300):
        calls.append(url)
        return _FakeResp(403, b"forbidden", url)

    monkeypatch.setattr(raw.requests, "get", fake_get)

    store = RawStore(root=tmp_path / "raw", today=dt.date(2026, 12, 25))
    with pytest.raises(DownloadError):
        store.fetch("rtd-bulk", "quarterly.zip", "https://example.test/q.zip", required=False)
    assert store.failures == []
    assert store.required_failed == set()
    assert store.required_ok == set()
    assert len(store.diagnostic_failures) == 1
    assert "rtd-bulk/quarterly.zip" in store.diagnostic_failures[0]

    # Same-session deduplication for diagnostic failure: no new HTTP calls or duplicate messages
    n_calls = len(calls)
    with pytest.raises(DownloadError):
        store.fetch("rtd-bulk", "quarterly.zip", "https://example.test/q.zip", required=False)
    assert len(calls) == n_calls
    assert len(store.diagnostic_failures) == 1


def test_raw_store_quarantine_and_same_session_dedup(tmp_path: Path, monkeypatch):
    import json

    import pytest

    from ffcast.data import raw
    from ffcast.data.raw import DownloadError, RawStore, sha256_bytes

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    calls: list[str] = []
    payload = b"<html>cloudflare</html>"

    def fake_get(url, params=None, headers=None, timeout=300):
        calls.append(url)
        return _FakeResp(200, payload, url)

    monkeypatch.setattr(raw.requests, "get", fake_get)

    day = dt.date(2026, 12, 25)
    raw_root = tmp_path / "raw"
    store = RawStore(root=raw_root, today=day)
    rf = store.fetch("dbnomics", "bad.json", "https://example.test/bad.json", required=True)
    assert ("dbnomics", "bad.json") in store.required_ok
    assert ("dbnomics", "bad.json") not in store.required_failed

    msg = store.quarantine(rf, "ValueError: bad json", required=True)
    assert "dbnomics/bad.json: quarantined (ValueError: bad json)" == msg
    assert ("dbnomics", "bad.json") not in store.required_ok
    assert ("dbnomics", "bad.json") in store.required_failed
    assert store.failures == [msg]

    # Original file renamed to *.quarantine.<sha12> with bytes intact; manifest verify stays clean
    qname = f"bad.json.quarantine.{sha256_bytes(payload)[:12]}"
    qpath = rf.path.parent / qname
    assert not rf.path.exists()
    assert qpath.exists()
    assert qpath.read_bytes() == payload
    assert store.verify("dbnomics", day) == []
    manifest = json.loads(store.manifest_path("dbnomics", day).read_text(encoding="utf-8"))
    assert "bad.json" not in manifest["files"]
    assert manifest["files"][qname]["quarantined"] == "ValueError: bad json"

    # Second fetch in the SAME session raises immediately without hitting requests.get or duplicating failure
    n_calls = len(calls)
    with pytest.raises(DownloadError, match="quarantined"):
        store.fetch("dbnomics", "bad.json", "https://example.test/bad.json", required=True)
    assert len(calls) == n_calls
    assert store.failures == [msg]

    # New RawStore session on the same day with reuse=True re-fetches from network and succeeds
    good_payload = b'{"ok": true}'
    monkeypatch.setattr(raw.requests, "get", lambda url, **kw: _FakeResp(200, good_payload, url))
    store2 = RawStore(root=raw_root, today=day)
    rf2 = store2.fetch("dbnomics", "bad.json", "https://example.test/bad.json", required=True)
    assert rf2.path.exists()
    assert rf2.path.read_bytes() == good_payload
    assert ("dbnomics", "bad.json") in store2.required_ok
    assert store2.required_failed == set()
    assert store2.failures == []
    assert qpath.exists()  # quarantined bytes kept on disk
    assert store2.verify("dbnomics", day) == []


def test_raw_store_same_session_network_failure_dedup(tmp_path: Path, monkeypatch):
    import pytest

    from ffcast.data import raw
    from ffcast.data.raw import DownloadError, RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    calls = 0

    def fake_get(url, **kw):
        nonlocal calls
        calls += 1
        return _FakeResp(503, b"unavailable", url)

    monkeypatch.setattr(raw.requests, "get", fake_get)
    store = RawStore(root=tmp_path / "raw", today=dt.date(2026, 12, 25))
    with pytest.raises(DownloadError):
        store.fetch("oecd", "series.csv", "https://example.test/s.csv", required=True)
    assert calls == 3
    assert len(store.failures) == 1
    assert ("oecd", "series.csv") in store.required_failed

    with pytest.raises(DownloadError):
        store.fetch("oecd", "series.csv", "https://example.test/s.csv", required=True)
    assert calls == 3  # no extra retries in the same session
    assert len(store.failures) == 1


def test_statcan_try_download_full_table_handles_403_and_bad_200_diagnostics(
    tmp_path: Path, monkeypatch
):
    import json

    from ffcast.data import raw
    from ffcast.data.raw import RawStore
    from ffcast.data.sources import statcan

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)

    # 1. HTTP 403 on link JSON
    monkeypatch.setattr(raw.requests, "get", lambda url, **kw: _FakeResp(403, b"denied", url))
    s1 = RawStore(root=tmp_path / "r1", today=day)
    assert statcan.try_download_full_table(s1, "36100431", required=False) is None
    assert s1.failures == []
    assert len(s1.diagnostic_failures) == 1

    # 2. HTTP 200 with malformed JSON
    monkeypatch.setattr(raw.requests, "get", lambda url, **kw: _FakeResp(200, b"not-json", url))
    s2 = RawStore(root=tmp_path / "r2", today=day)
    assert statcan.try_download_full_table(s2, "36100431", required=False) is None
    assert s2.failures == []
    assert len(s2.diagnostic_failures) == 1
    assert s2.verify("statcan", day) == []

    # 3. HTTP 200 with FAILED / missing object URL
    monkeypatch.setattr(
        raw.requests,
        "get",
        lambda url, **kw: _FakeResp(200, json.dumps({"status": "FAILED"}).encode(), url),
    )
    s3 = RawStore(root=tmp_path / "r3", today=day)
    assert statcan.try_download_full_table(s3, "36100431", required=False) is None
    assert s3.failures == []
    assert len(s3.diagnostic_failures) == 1
    assert s3.verify("statcan", day) == []

    # 4. HTTP 200 link JSON pointing to HTTP 200 HTML non-zip payload
    def html_zip_get(url, **kw):
        if "getFullTableDownloadCSV" in url:
            return _FakeResp(
                200, json.dumps({"object": "https://example.test/36100431.zip"}).encode(), url
            )
        return _FakeResp(200, b"<html>challenge</html>", url)

    monkeypatch.setattr(raw.requests, "get", html_zip_get)
    s4 = RawStore(root=tmp_path / "r4", today=day)
    assert statcan.try_download_full_table(s4, "36100431", required=False) is None
    assert s4.failures == []
    assert len(s4.diagnostic_failures) == 1
    assert s4.verify("statcan", day) == []


def test_run_data_diagnostic_vs_required_quarantine_and_retry(tmp_path: Path, monkeypatch):
    import json

    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    base_cfg = load_config()

    # Minimal synthetic config:
    # - CA/gdp: statcan_rt (36100431 probe diagnostic + dbnomics required) + fallback oecd (B1GQ_Q) + latest valet
    # - CA/consumption: shares dbnomics 36100431
    # - cross_check_oecd: overlaps CA B1GQ_Q (must stay required=True, not duplicated) + EA PRVM (diagnostic)
    # - cross_check_rtd_keys: one non-overlapping RTD key (diagnostic)
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA"],
            "targets": {
                "CA": {
                    "gdp": Target(
                        name="GDP",
                        freq="Q",
                        vintages={
                            "source": "statcan_rt",
                            "table": "36100431",
                            "fallback": {
                                "source": "oecd",
                                "measure": "B1GQ_Q",
                                "unit": "XDC",
                                "activity": "_T",
                            },
                        },
                        latest={"source": "valet", "series": "V_TEST"},
                        transform="log_diff",
                    ),
                    "consumption": Target(
                        name="Consumption",
                        freq="Q",
                        vintages={
                            "source": "statcan_rt",
                            "table": "36100431",
                        },
                        latest={"source": "valet", "series": "V_TEST2"},
                        transform="log_diff",
                    ),
                }
            },
            "conditioning": {"CA": []},
            "vintage_sources": {
                **base_cfg.vintage_sources,
                "cross_check_oecd": [
                    {
                        "econ": "CA",
                        "freq": "Q",
                        "measure": "B1GQ_Q",
                        "unit": "XDC",
                        "activity": "_T",
                    },
                    {"econ": "EA", "freq": "M", "measure": "PRVM", "unit": "IX", "activity": "BTE"},
                ],
                "cross_check_rtd_keys": ["M.S0.Y.I_XCONS.X"],
            },
        }
    )

    good_dbnomics = json.dumps(
        {
            "series": {
                "num_found": 2,
                "docs": [
                    {
                        "dimensions": {
                            "estim": "estim_24",
                            "price": "price_1",
                            "sea_adj": "sea_adj_1",
                            "relea": "R1",
                        },
                        "dimensions_labels": {"relea": "January 15, 2026"},
                        "period": ["2025-Q3"],
                        "value": [100.0],
                    },
                    {
                        "dimensions": {
                            "estim": "estim_12",
                            "price": "price_1",
                            "sea_adj": "sea_adj_1",
                            "relea": "R1",
                        },
                        "dimensions_labels": {"relea": "January 15, 2026"},
                        "period": ["2025-Q3"],
                        "value": [50.0],
                    },
                ],
            },
            "dataset": {"dimensions_values_labels": {"relea": {"R1": "January 15, 2026"}}},
        }
    ).encode()
    good_oecd_ca = (
        b"DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,EDITION,TIME_PERIOD,OBS_VALUE\n"
        b"X,CAN,Q,B1GQ_Q,XDC,_T,202612,2026-Q3,100.0\n"
    )
    good_valet_1 = json.dumps(
        {"observations": [{"d": "2026-11-01", "V_TEST": {"v": "10.0"}}]}
    ).encode()
    empty_valet_2 = json.dumps(
        {"observations": [{"d": "2026-11-01", "V_TEST2": {"v": ""}}]}
    ).encode()
    good_valet_2 = json.dumps(
        {"observations": [{"d": "2026-11-01", "V_TEST2": {"v": "20.0"}}]}
    ).encode()

    # Pass 1:
    # - Diagnostic failures: 36100431 probe (403), EA PRVM (403), RTD cross-check (200 corrupt CSV), RTD_BULK (403)
    # - Required failure: V_TEST2 returns HTTP 200 with 0 finite observations (quarantined)
    # - Required failure: dbnomics returns HTTP 200 corrupt JSON (quarantined; shared by gdp & consumption)
    mode = {"bad": True}
    statcan_probe_calls = 0

    def fake_get(url, params=None, headers=None, timeout=300):
        nonlocal statcan_probe_calls
        if "statcan.gc.ca" in url:
            statcan_probe_calls += 1
            return _FakeResp(403, b"cf", url)
        if "db.nomics.world" in url:
            return _FakeResp(200, b"{corrupt" if mode["bad"] else good_dbnomics, url)
        if "sdmx.oecd.org" in url and "/CAN." in url:
            return _FakeResp(200, good_oecd_ca, url)
        if "sdmx.oecd.org" in url:
            return _FakeResp(403, b"denied", url)
        if "V_TEST2" in url:
            return _FakeResp(200, empty_valet_2 if mode["bad"] else good_valet_2, url)
        if "V_TEST" in url:
            return _FakeResp(200, good_valet_1, url)
        if "service/data/RTD" in url:
            return _FakeResp(200, b"<html>error</html>", url)
        if "data.ecb.europa.eu" in url:
            return _FakeResp(403, b"not found", url)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(raw.requests, "get", fake_get)

    raw_root = tmp_path / "raw"
    out_root = tmp_path / "norm"
    store1 = RawStore(root=raw_root, today=day)
    rep1 = pipeline.run_data(cfg, store1, out_root=out_root)

    # 36-10-0431 full-table zip probed at most once despite two statcan_rt targets (403 does not retry)
    assert statcan_probe_calls == 1
    assert len(store1.required_failed) == 2
    assert (
        "dbnomics",
        "STATCAN_36100431_estim_24-estim_12_price_1_sea_adj_1.json",
    ) in store1.required_failed
    assert ("valet", "V_TEST2.json") in store1.required_failed
    assert len(store1.failures) == 2  # deduplicated across CA/gdp and CA/consumption
    assert ("oecd", "CAN_Q_B1GQ_Q_XDC__T.csv") in store1.required_ok
    assert ("valet", "V_TEST.json") in store1.required_ok
    assert not (out_root / "valet_V_TEST2.parquet").exists()
    assert not (
        out_root / "dbnomics_STATCAN_36100431_estim_24-estim_12_price_1_sea_adj_1.parquet"
    ).exists()
    # Diagnostic failures captured in rep.problems + diagnostic_failures without polluting store.failures
    assert any("rtd-bulk" in m for m in store1.diagnostic_failures)
    assert any("rtd/RTD_M_S0_Y_I_XCONS_X_history.csv" in m for m in store1.diagnostic_failures)
    assert any("oecd/EA18_M_PRVM_IX_BTE.csv" in m for m in store1.diagnostic_failures)
    assert any("statcan/36100431_download_link.json" in m for m in store1.diagnostic_failures)
    assert any("RTD bulk" in p for p in rep1.problems)

    # Pass 2: retry on the same day after required sources recover
    mode["bad"] = False
    store2 = RawStore(root=raw_root, today=day)
    rep2 = pipeline.run_data(cfg, store2, out_root=out_root)
    assert store2.failures == []
    assert store2.required_failed == set()
    assert (
        "dbnomics",
        "STATCAN_36100431_estim_24-estim_12_price_1_sea_adj_1.json",
    ) in store2.required_ok
    assert ("valet", "V_TEST2.json") in store2.required_ok
    assert (out_root / "valet_V_TEST2.parquet").exists()
    assert "valet:V_TEST2" in rep2.series
    assert "dbnomics:STATCAN/36100431/estim_24.price_1.sea_adj_1" in rep2.series
    assert "dbnomics:STATCAN/36100431/estim_12.price_1.sea_adj_1" in rep2.series
    # Verify statcan_probe_done didn't fail or pollute required_failed
    assert store2.verify("dbnomics", day) == []
    assert store2.verify("valet", day) == []


def test_run_data_statcan_wds_quarantine_falls_back_to_manual(tmp_path: Path, monkeypatch):
    import zipfile

    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA"],
            "targets": {
                "CA": {
                    "cpi_core": Target(
                        name="Core CPI",
                        freq="M",
                        vintages=None,
                        latest={
                            "source": "statcan_wds",
                            "table": "18100256",
                            "vector": 1675033092,
                            "fallback": {
                                "source": "statcan_manual",
                                "table": "18100256",
                                "member": {"GEO": "Canada", "Products": "Core"},
                            },
                        },
                        transform="log_diff",
                    )
                }
            },
            "conditioning": {"CA": []},
            "vintage_sources": {
                **base_cfg.vintage_sources,
                "cross_check_oecd": [],
                "cross_check_rtd_keys": [],
            },
        }
    )

    csv = (
        '"REF_DATE","GEO","Products","VECTOR","VALUE"\n'
        '"2026-10","Canada","Core","v1675033092","159.2"\n'
    )
    manual_zip = tmp_path / "18100256-eng.zip"
    with zipfile.ZipFile(manual_zip, "w") as zf:
        zf.writestr("18100256.csv", "\ufeff" + csv)

    raw_root = tmp_path / "raw"
    out_root = tmp_path / "norm"
    store = RawStore(root=raw_root, today=day)
    store.register_manual("statcan", manual_zip, "owner download")

    def fake_get(url, **kw):
        if "statcan.gc.ca" in url:
            return _FakeResp(200, b'[{"status": "FAILED", "object": "bad"}]', url)
        return _FakeResp(403, b"diag", url)

    monkeypatch.setattr(raw.requests, "get", fake_get)
    rep = pipeline.run_data(cfg, store, out_root=out_root)
    assert ("statcan-wds", "18100256_v1675033092.json") in store.required_failed
    assert len(store.failures) == 1
    assert "statcan:18100256:v1675033092" in rep.series
    assert any("using fallback latest source" in p for p in rep.problems)
    assert store.verify("statcan-wds", day) == []


def test_local_paths_scrubbed_from_quarantine_and_attribute_error_caught(
    tmp_path: Path, monkeypatch
):
    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    store = RawStore(root=tmp_path / "raw", today=day)

    # JSON shape triggering AttributeError in statcan.parse_vector_json (1-char string -> d[0].get)
    monkeypatch.setattr(raw.requests, "get", lambda url, **kw: _FakeResp(200, b'"x"', url))
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA"],
            "targets": {
                "CA": {
                    "unemp": Target(
                        name="Unemp",
                        freq="M",
                        vintages={},
                        latest={"source": "statcan_wds", "table": "14100287", "vector": 2062815},
                        transform="diff",
                    )
                }
            },
            "conditioning": {"CA": []},
            "vintage_sources": {
                **base_cfg.vintage_sources,
                "cross_check_oecd": [],
                "cross_check_rtd_keys": [],
            },
        }
    )
    rep = pipeline.run_data(cfg, store, out_root=tmp_path / "norm")
    assert len(store.failures) == 1
    assert "AttributeError" in store.failures[0]
    assert rep.series == {}

    # Local repo and home prefixes are scrubbed from quarantine reasons
    rf = raw.RawFile(
        "oecd",
        day,
        "x.csv",
        tmp_path / "x.csv",
        "0" * 64,
        "https://e.test",
        "2026-12-25T00:00:00Z",
        200,
    )
    msg = store.quarantine(
        rf, f"bad file at {raw.REPO_ROOT / 'secret'} and {Path.home() / 'cache'}", required=True
    )
    assert str(raw.REPO_ROOT) not in msg
    assert str(Path.home()) not in msg
    assert "<repo>" in msg and "~" in msg


def test_raw_store_max_timeout_caps_requests_timeout(tmp_path: Path, monkeypatch):
    from ffcast.data import raw
    from ffcast.data.raw import RawStore

    seen_timeouts: list[int] = []

    def fake_get(url, params=None, headers=None, timeout=300):
        seen_timeouts.append(timeout)
        return _FakeResp(200, b"ok", url)

    monkeypatch.setattr(raw.requests, "get", fake_get)
    store = RawStore(root=tmp_path / "raw", today=dt.date(2026, 12, 25), max_timeout=120)
    store.fetch("oecd", "s.csv", "https://example.test/s.csv", timeout=600)
    store.fetch("valet", "v.json", "https://example.test/v.json", timeout=60)
    assert seen_timeouts == [120, 60]


def test_ea_oecd_series_attempts_all_areas_without_short_circuit(tmp_path: Path, monkeypatch):
    from ffcast.data import pipeline, raw
    from ffcast.data.pipeline import RunReport
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    spec = {"measure": "TOVM", "unit": "IX", "activity": "G47"}

    # 1. All 3 EA areas fail -> all 3 recorded in required_failed
    monkeypatch.setattr(raw.requests, "get", lambda url, **kw: _FakeResp(403, b"denied", url))
    s_all = RawStore(root=tmp_path / "r_all", today=day)
    rep_all = RunReport(download_date=day)
    saved_all: list[str] = []
    pipeline._oecd_series(
        s_all,
        rep_all,
        lambda sid, *_args: saved_all.append(sid),
        "EA",
        "M",
        spec,
        "conservative",
        25,
        required=True,
    )
    assert len(s_all.required_failed) == 3
    assert s_all.required_ok == set()
    assert saved_all == []

    # 2. EA18 fails (corrupt 200), EA19 and EA20 succeed -> 1 failed, 2 ok, no partial spliced output
    good_ea19 = (
        b"DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,EDITION,TIME_PERIOD,OBS_VALUE\n"
        b"X,EA19,M,TOVM,IX,G47,202611,2026-10,100.0\n"
    )
    good_ea20 = (
        b"DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,EDITION,TIME_PERIOD,OBS_VALUE\n"
        b"X,EA20,M,TOVM,IX,G47,202612,2026-11,101.0\n"
    )

    def partial_get(url, **kw):
        if "/EA18." in url:
            return _FakeResp(200, b"<html>bad</html>", url)
        if "/EA19." in url:
            return _FakeResp(200, good_ea19, url)
        if "/EA20." in url:
            return _FakeResp(200, good_ea20, url)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(raw.requests, "get", partial_get)
    s_part = RawStore(root=tmp_path / "r_part", today=day)
    rep_part = RunReport(download_date=day)
    saved_part: list[str] = []
    pipeline._oecd_series(
        s_part,
        rep_part,
        lambda sid, *_args: saved_part.append(sid),
        "EA",
        "M",
        spec,
        "conservative",
        25,
        required=True,
    )
    assert len(s_part.required_failed) == 1
    assert ("oecd", "EA18_M_TOVM_IX_G47.csv") in s_part.required_failed
    assert s_part.required_ok == {
        ("oecd", "EA19_M_TOVM_IX_G47.csv"),
        ("oecd", "EA20_M_TOVM_IX_G47.csv"),
    }
    assert saved_part == []


def test_shared_dbnomics_quarantine_removes_sibling_parquet(tmp_path: Path, monkeypatch):
    import json

    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA"],
            "targets": {
                "CA": {
                    "gdp": Target(
                        name="GDP",
                        freq="Q",
                        vintages={"source": "statcan_rt", "table": "36100431"},
                        latest={"source": "valet", "series": "V_TEST"},
                        transform="log_diff",
                    ),
                    "consumption": Target(
                        name="Consumption",
                        freq="Q",
                        vintages={"source": "statcan_rt", "table": "36100431"},
                        latest={"source": "valet", "series": "V_TEST2"},
                        transform="log_diff",
                    ),
                }
            },
            "conditioning": {"CA": []},
            "vintage_sources": {
                **base_cfg.vintage_sources,
                "cross_check_oecd": [],
                "cross_check_rtd_keys": [],
            },
        }
    )

    # estim_24 (gdp) has finite obs, estim_12 (consumption) has zero obs
    partial_dbnomics = json.dumps(
        {
            "series": {
                "num_found": 1,
                "docs": [
                    {
                        "dimensions": {
                            "estim": "estim_24",
                            "price": "price_1",
                            "sea_adj": "sea_adj_1",
                            "relea": "R1",
                        },
                        "dimensions_labels": {"relea": "January 15, 2026"},
                        "period": ["2025-Q3"],
                        "value": [100.0],
                    }
                ],
            },
            "dataset": {"dimensions_values_labels": {"relea": {"R1": "January 15, 2026"}}},
        }
    ).encode()
    good_valet_1 = json.dumps(
        {"observations": [{"d": "2026-11-01", "V_TEST": {"v": "10.0"}}]}
    ).encode()
    good_valet_2 = json.dumps(
        {"observations": [{"d": "2026-11-01", "V_TEST2": {"v": "20.0"}}]}
    ).encode()

    def fake_get(url, **kw):
        if "statcan.gc.ca" in url:
            return _FakeResp(403, b"cf", url)
        if "db.nomics.world" in url:
            return _FakeResp(200, partial_dbnomics, url)
        if "V_TEST2" in url:
            return _FakeResp(200, good_valet_2, url)
        if "V_TEST" in url:
            return _FakeResp(200, good_valet_1, url)
        if "data.ecb.europa.eu" in url:
            return _FakeResp(403, b"diag", url)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(raw.requests, "get", fake_get)
    out_root = tmp_path / "norm"
    store = RawStore(root=tmp_path / "raw", today=day)
    rep = pipeline.run_data(cfg, store, out_root=out_root)

    gdp_sid = "dbnomics:STATCAN/36100431/estim_24.price_1.sea_adj_1"
    cons_sid = "dbnomics:STATCAN/36100431/estim_12.price_1.sea_adj_1"
    assert (
        "dbnomics",
        "STATCAN_36100431_estim_24-estim_12_price_1_sea_adj_1.json",
    ) in store.required_failed
    assert gdp_sid not in rep.series
    assert cons_sid not in rep.series
    assert not (out_root / f"{pipeline.safe_name(gdp_sid)}.parquet").exists()
    assert not (out_root / f"{pipeline.safe_name(cons_sid)}.parquet").exists()
    # Both valet latest series still succeeded
    assert "valet:V_TEST" in rep.series
    assert "valet:V_TEST2" in rep.series


def _write_norm_series(out_root: Path, rep, sid: str, periods: list[str], vd: dt.date) -> Path:
    import pandas as pd

    from ffcast.data import pipeline
    from ffcast.data.store import write_table

    tbl = pd.DataFrame(
        {
            "series_id": sid,
            "ref_period": periods,
            "value": [100.0 + i for i in range(len(periods))],
            "vintage_date": vd,
            "action": "R",
            "source": sid.split(":")[0],
            "vintage_label": vd.isoformat(),
        }
    )
    p = out_root / f"{pipeline.safe_name(sid)}.parquet"
    sha = write_table(tbl, p)
    rep.add(sid, p, sha, len(tbl), sid.split(":")[0], [])
    return p


def test_check_target_interior_gaps_contiguous_series_reports_no_problems(tmp_path: Path):
    from ffcast.config import Target, load_config
    from ffcast.data import pipeline
    from ffcast.data.pipeline import RunReport

    day = dt.date(2026, 12, 25)
    out_root = tmp_path / "norm"
    out_root.mkdir()
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA", "EA"],
            "targets": {
                "CA": {
                    "cpi": Target(
                        name="CPI",
                        freq="M",
                        vintages={
                            "source": "pseudo",
                            "base": "valet:V_CPI",
                            "months_after_period": 1,
                            "fallback": {
                                "source": "oecd",
                                "measure": "CP",
                                "unit": "IX",
                                "activity": "_Z",
                            },
                        },
                        latest={"source": "statcan_wds", "table": "18100004", "vector": 41690973},
                        transform="log_diff",
                    ),
                    "blocked_t": Target(
                        name="Blocked",
                        freq="M",
                        vintages=None,
                        latest={"source": "valet", "series": "V_BLOCKED"},
                        transform="diff",
                        blocked="missing source",
                    ),
                },
                "EA": {
                    "gdp": Target(
                        name="GDP",
                        freq="Q",
                        vintages={
                            "source": "ecb_rtd",
                            "key": "Q.S0.S.G_GDPM_TO_C.E",
                            "fallback": {
                                "source": "oecd",
                                "measure": "B1GQ_Q",
                                "unit": "XDC",
                                "activity": "_T",
                            },
                        },
                        latest={
                            "source": "eurostat",
                            "dataset": "namq_10_gdp",
                            "filters": {"na_item": "B1GQ", "unit": "CLV_I15", "s_adj": "SCA"},
                        },
                        transform="log_diff",
                    )
                },
            },
        }
    )

    rep = RunReport(download_date=day)
    m_periods = ["2024-01", "2024-02", "2024-03", "2024-04"]
    q_periods = ["2024-Q1", "2024-Q2", "2024-Q3", "2024-Q4"]
    paths = [
        _write_norm_series(out_root, rep, "pseudo:valet:V_CPI", m_periods, day),
        _write_norm_series(out_root, rep, "oecd:CA.M.CP.IX._Z", m_periods, day),
        _write_norm_series(out_root, rep, "statcan:18100004:v41690973", m_periods, day),
        _write_norm_series(out_root, rep, "rtd:Q.S0.S.G_GDPM_TO_C.E", q_periods, day),
        _write_norm_series(out_root, rep, "oecd:EA.Q.B1GQ_Q.XDC._T", q_periods, day),
        _write_norm_series(
            out_root,
            rep,
            "eurostat:namq_10_gdp[geo=EA21.na_item=B1GQ.s_adj=SCA.unit=CLV_I15]",
            q_periods,
            day,
        ),
        # Blocked target has a gap, must be skipped
        _write_norm_series(out_root, rep, "valet:V_BLOCKED", ["2024-01", "2024-04"], day),
    ]
    before_bytes = {p: p.read_bytes() for p in paths}

    pipeline._check_target_interior_gaps(cfg, rep)
    assert rep.problems == []
    assert {p: p.read_bytes() for p in paths} == before_bytes


def test_check_target_interior_gaps_records_monthly_and_quarterly_gaps_without_mutating_parquets(
    tmp_path: Path, monkeypatch
):
    import json

    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.raw import RawStore

    monkeypatch.setattr(raw, "RETRY_WAITS", (0, 0))
    day = dt.date(2026, 12, 25)
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA", "EA"],
            "targets": {
                "CA": {
                    "unemp": Target(
                        name="Unemp",
                        freq="M",
                        vintages={},
                        latest={"source": "valet", "series": "V_UNEMP"},
                        transform="diff",
                    )
                },
                "EA": {
                    "gdp": Target(
                        name="GDP",
                        freq="Q",
                        vintages={"source": "ecb_rtd", "key": "Q.S0.S.G_GDPM_TO_C.E"},
                        latest={
                            "source": "eurostat",
                            "dataset": "namq_10_gdp",
                            "filters": {"na_item": "B1GQ", "unit": "CLV_I15", "s_adj": "SCA"},
                        },
                        transform="log_diff",
                    )
                },
            },
            "conditioning": {"CA": [], "EA": []},
            "vintage_sources": {
                **base_cfg.vintage_sources,
                "cross_check_oecd": [],
                "cross_check_rtd_keys": [],
            },
        }
    )

    # Monthly series missing 2024-02 and 2024-04 (2 interior gaps)
    valet_json = json.dumps(
        {
            "observations": [
                {"d": "2024-01-01", "V_UNEMP": {"v": "5.8"}},
                {"d": "2024-03-01", "V_UNEMP": {"v": "6.0"}},
                {"d": "2024-05-01", "V_UNEMP": {"v": "6.2"}},
            ]
        }
    ).encode()
    # Quarterly RTD series missing 2024-Q2 (1 interior gap)
    rtd_csv = (
        b"KEY,FREQ,REF_AREA,ADJUSTMENT,RT_ECON_CONCEPT,RT_DENOM,TIME_PERIOD,OBS_VALUE,OBS_STATUS,ACTION,VALID_FROM,VALID_TO\n"
        b"RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2024-Q1,100.0,A,Replace,2025-01-10T10:00:00Z,\n"
        b"RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2024-Q3,101.0,A,Replace,2025-01-10T10:00:00Z,\n"
        b"RTD.Q.S0.S.G_GDPM_TO_C.E,Q,S0,S,G_GDPM_TO_C,E,2024-Q4,102.0,A,Replace,2025-04-10T10:00:00Z,\n"
    )
    # Contiguous Eurostat latest series (no gaps)
    eurostat_json = json.dumps(
        {
            "version": "2.0",
            "id": ["time"],
            "size": [4],
            "dimension": {
                "time": {
                    "category": {"index": {"2024-Q1": 0, "2024-Q2": 1, "2024-Q3": 2, "2024-Q4": 3}}
                }
            },
            "value": {"0": 100.0, "1": 100.5, "2": 101.0, "3": 102.0},
        }
    ).encode()

    def fake_get(url, **kw):
        if "V_UNEMP" in url:
            return _FakeResp(200, valet_json, url)
        if "service/data/RTD" in url:
            return _FakeResp(200, rtd_csv, url)
        if "ec.europa.eu/eurostat" in url:
            return _FakeResp(200, eurostat_json, url)
        if "data.ecb.europa.eu" in url:
            return _FakeResp(200, b"PK\x05\x06" + b"\x00" * 18, url)
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(raw.requests, "get", fake_get)
    store = RawStore(root=tmp_path / "raw", today=day)
    out_root = tmp_path / "norm"
    rep = pipeline.run_data(cfg, store, out_root=out_root)

    # Diagnostic only: never marks store.required_failed or store.failures
    assert store.required_failed == set()
    assert store.failures == []
    assert rep.problems == [
        "CA/unemp (valet:V_UNEMP): 2 interior gap(s) in latest vintage (e.g. 2024-02, 2024-04)",
        "EA/gdp (rtd:Q.S0.S.G_GDPM_TO_C.E): 1 interior gap(s) in latest vintage (e.g. 2024-Q2)",
    ]
    assert (out_root / "problems.txt").read_text(encoding="utf-8").splitlines() == rep.problems

    # Re-running _check_target_interior_gaps leaves every normalised parquet byte-identical
    parquet_Paths = [Path(info["path"]) for info in rep.series.values()]
    before = {p: p.read_bytes() for p in parquet_Paths}
    rep_direct = pipeline.RunReport(download_date=day, series=dict(rep.series))
    pipeline._check_target_interior_gaps(cfg, rep_direct)
    assert rep_direct.problems == rep.problems
    assert {p: p.read_bytes() for p in parquet_Paths} == before


def test_check_target_interior_gaps_survives_missing_or_corrupt_parquet_and_scrubs_paths(
    tmp_path: Path,
):
    from ffcast.config import Target, load_config
    from ffcast.data import pipeline, raw
    from ffcast.data.pipeline import RunReport
    from ffcast.registry import live

    assert live.latest_series_ids is pipeline.latest_series_ids
    assert pipeline.latest_series_ids(None, "CA", set()) == []

    day = dt.date(2026, 12, 25)
    out_root = tmp_path / "norm"
    out_root.mkdir()
    base_cfg = load_config()
    cfg = base_cfg.model_copy(
        update={
            "economies": ["CA"],
            "targets": {
                "CA": {
                    "missing_t": Target(
                        name="Missing",
                        freq="M",
                        vintages=None,
                        latest={"source": "valet", "series": "V_MISSING"},
                        transform="diff",
                    ),
                    "corrupt_t": Target(
                        name="Corrupt",
                        freq="M",
                        vintages=None,
                        latest={"source": "valet", "series": "V_CORRUPT"},
                        transform="diff",
                    ),
                    "good_gap_t": Target(
                        name="GoodWithGap",
                        freq="Q",
                        vintages=None,
                        latest={"source": "valet", "series": "V_GOOD_GAP"},
                        transform="log_diff",
                    ),
                }
            },
        }
    )

    rep = RunReport(download_date=day)
    # 1. Non-existent path inside REPO_ROOT (never created or touched) -> FileNotFoundError with <repo> scrubbed
    missing_path = raw.REPO_ROOT / "nonexistent_interior_gap_probe.parquet"
    rep.add("valet:V_MISSING", missing_path, "0" * 64, 1, "valet", [])

    # 2. Corrupt parquet file under tmp_path (under Path.home()) -> ArrowInvalid/OSError with ~ scrubbed
    corrupt_path = out_root / "corrupt.parquet"
    corrupt_path.write_bytes(b"not a valid parquet payload")
    rep.add("valet:V_CORRUPT", corrupt_path, "1" * 64, 1, "valet", [])

    # 3. Valid sibling target with an interior gap -> still checked and reported cleanly
    _write_norm_series(out_root, rep, "valet:V_GOOD_GAP", ["2024-Q1", "2024-Q3", "2024-Q4"], day)

    pipeline._check_target_interior_gaps(cfg, rep)

    assert len(rep.problems) == 3
    assert rep.problems[0].startswith("CA/missing_t (valet:V_MISSING): interior-gap check failed (")
    assert rep.problems[1].startswith("CA/corrupt_t (valet:V_CORRUPT): interior-gap check failed (")
    assert (
        rep.problems[2]
        == "CA/good_gap_t (valet:V_GOOD_GAP): 1 interior gap(s) in latest vintage (e.g. 2024-Q2)"
    )
    for msg in rep.problems:
        assert str(raw.REPO_ROOT) not in msg
        assert str(Path.home()) not in msg
    assert "<repo>" in rep.problems[0]
