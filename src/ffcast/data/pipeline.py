"""`ffcast data`: download every configured source into data/raw, normalise into
data/normalised/*.parquet, and write a manifest with content hashes. Failures are recorded in
data/normalised/problems.txt and never patched over."""

from __future__ import annotations

import datetime as dt
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from ..config import Config, load_config
from . import pseudo
from .raw import DownloadError, RawFile, RawStore, _scrub_local_paths
from .sources import dbnomics, ecb_rtd, eurostat, financial, oecd, statcan, valet
from .store import NORMALISED_ROOT, as_of, read_table, snapshots_to_changelog, write_table
from .targets import series_id_for

_PARSE_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    pd.errors.ParserError,
    pd.errors.EmptyDataError,
    zipfile.BadZipFile,
    UnicodeDecodeError,
)


def _has_finite_obs(table: pd.DataFrame) -> bool:
    if table.empty:
        return False
    vals = pd.to_numeric(table["value"], errors="coerce")
    return bool(((table["action"] == "R") & np.isfinite(vals)).any())


def _normalise_and_save(
    store: RawStore,
    rep: RunReport,
    save,
    rf: RawFile,
    fn,
    sid: str,
    source: str,
    label: str,
    *,
    required: bool = True,
) -> bool:
    try:
        table = fn()
    except _PARSE_ERRORS as e:
        msg = store.quarantine(rf, f"{type(e).__name__}: {e}", required=required)
        rep.problem(f"{label}: {msg}")
        return False
    if not _has_finite_obs(table):
        msg = store.quarantine(rf, "zero finite observations", required=required)
        rep.problem(f"{label}: {msg}")
        return False
    save(sid, table, source, [str(rf.path)])
    return True


OECD_AREAS = {"CA": ["CAN"], "EA": ["EA18", "EA19", "EA20"]}
MAX_EDITION_LAG_MONTHS = 12  # an edition whose newest observation is older than this is broken
EUROSTAT_GEO_DEFAULT = {"EA": "EA21"}
RTD_BULK = {
    "quarterly.zip": "https://data.ecb.europa.eu/sites/default/files/2024-08/quarterly.zip",
    "monthly.zip": "https://data.ecb.europa.eu/sites/default/files/2024-08/monthly.zip",
}


@dataclass
class RunReport:
    download_date: dt.date
    series: dict[str, dict] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def add(self, sid: str, path: Path, sha: str, rows: int, source: str, raw: list[str]) -> None:
        self.series[sid] = {
            "path": str(path),
            "sha256": sha,
            "rows": rows,
            "source": source,
            "raw_files": raw,
        }

    def problem(self, msg: str) -> None:
        self.problems.append(msg)


def safe_name(sid: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", sid)


def run_data(
    cfg: Config | None = None, store: RawStore | None = None, out_root: Path = NORMALISED_ROOT
) -> RunReport:
    cfg = cfg or load_config()
    store = store or RawStore()
    rep = RunReport(download_date=store.today)
    rule = cfg.vintage_sources["oecd_edition_rule"]
    day = cfg.origins.day_of_month
    out_root.mkdir(parents=True, exist_ok=True)

    def save(sid: str, table: pd.DataFrame, source: str, raw: list[str]) -> None:
        if table.empty:
            rep.problem(f"{sid}: normalised table is empty; not written")
            return
        p = out_root / f"{safe_name(sid)}.parquet"
        sha = write_table(table, p)
        rep.add(sid, p, sha, len(table), source, raw)

    oecd_done: set[tuple] = set()
    rtd_done: set[str] = set()
    statcan_probe_done: dict[str, RawFile | None] = {}
    pseudo_specs: list[tuple[str, str, dict]] = []
    for econ, targets in cfg.targets.items():
        for tname, t in targets.items():
            if t.blocked:
                rep.problem(f"{econ}/{tname}: BLOCKED: {t.blocked}")
            specs = []
            if t.vintages:
                specs.append(t.vintages)
                if t.vintages.get("fallback"):
                    specs.append(t.vintages["fallback"])
            for spec in specs:
                src = spec["source"]
                try:
                    if src == "pseudo":
                        pseudo_specs.append((econ, tname, spec))
                    elif src == "oecd":
                        k = (econ, t.freq, spec["measure"], spec["unit"], spec["activity"])
                        if k in oecd_done:
                            continue
                        oecd_done.add(k)
                        _oecd_series(store, rep, save, econ, t.freq, spec, rule, day, required=True)
                    elif src == "ecb_rtd":
                        key = spec["key"]
                        if key in rtd_done:
                            continue
                        rtd_done.add(key)
                        _rtd_series(store, rep, save, key, required=True)
                    elif src == "statcan_rt":
                        _statcan_realtime(
                            store, rep, save, spec["table"], tname, statcan_probe_done
                        )
                    else:
                        rep.problem(f"{econ}/{tname}: unknown vintage source {src}")
                except DownloadError as e:
                    rep.problem(f"{econ}/{tname} [{src}]: {e}")
            # latest data
            try:
                _latest(store, rep, save, econ, tname, t.latest)
            except DownloadError as e:
                rep.problem(f"{econ}/{tname} [latest {t.latest.get('source')}]: {e}")

    # pseudo-vintages are built from the latest snapshots downloaded above
    for econ, tname, spec in pseudo_specs:
        base = spec["base"]
        p = out_root / f"{safe_name(base)}.parquet"
        if not p.exists() and base.startswith(f"{valet.SOURCE}:"):
            # the base is not this target's `latest` source (Canadian headline CPI since
            # 2026-11-19: live source StatCan, pseudo-vintage base still the Valet mirror, so the
            # backtest rule and its cache keys are unchanged): download the base for itself
            series = base.split(":", 1)[1]
            try:
                rf = valet.download(store, series)
                _normalise_and_save(
                    store,
                    rep,
                    save,
                    rf,
                    lambda rf=rf, series=series: valet.normalise(rf.path, series, store.today),
                    valet.series_id(series),
                    valet.SOURCE,
                    f"{econ}/{tname} [pseudo base {base}]",
                )
            except DownloadError as e:
                rep.problem(f"{econ}/{tname} [pseudo base {base}]: {e}")
        if not p.exists():
            rep.problem(f"{econ}/{tname}: pseudo-vintage base {base} not available")
            continue
        snap = as_of_latest(read_table(p), base)
        table = pseudo.build(
            snap, base, spec["months_after_period"], day, store.today, spec.get("late_months")
        )
        save(pseudo.pseudo_series_id(base), table, "pseudo", [str(p)])

    # conditioning set
    for econ, items in cfg.conditioning.items():
        for spec in items:
            src = spec["source"]
            try:
                if src == "oecd":
                    k = (econ, spec["freq"], spec["measure"], spec["unit"], spec["activity"])
                    if k in oecd_done:
                        continue
                    oecd_done.add(k)
                    _oecd_series(
                        store, rep, save, econ, spec["freq"], spec, rule, day, required=True
                    )
                elif src == "ecb_rtd":
                    key = spec["key"]
                    if key in rtd_done:
                        continue
                    rtd_done.add(key)
                    _rtd_series(store, rep, save, key, required=True)
                elif src == "ecb_sdw":
                    rf = financial.download_ecb(store, spec["flow"], spec["key"])
                    _normalise_and_save(
                        store,
                        rep,
                        save,
                        rf,
                        lambda rf=rf, spec=spec: financial.normalise_ecb(
                            rf.path, spec["flow"], spec["key"]
                        ),
                        financial.ecb_series_id(spec["flow"], spec["key"]),
                        "ecb",
                        f"conditioning {econ} {spec.get('name', spec)}",
                    )
                elif src == "valet_monthly":
                    rf = financial.download_valet(store, spec["series"])
                    _normalise_and_save(
                        store,
                        rep,
                        save,
                        rf,
                        lambda rf=rf, spec=spec: financial.normalise_valet_monthly(
                            rf.path, spec["series"]
                        ),
                        financial.valet_series_id(spec["series"]),
                        "valet",
                        f"conditioning {econ} {spec.get('name', spec)}",
                    )
                elif src == "valet_daily":
                    rf = financial.download_valet(store, spec["series"])
                    _normalise_and_save(
                        store,
                        rep,
                        save,
                        rf,
                        lambda rf=rf, spec=spec: financial.normalise_valet_daily(
                            rf.path, spec["series"]
                        ),
                        financial.valet_series_id(spec["series"]),
                        "valet",
                        f"conditioning {econ} {spec.get('name', spec)}",
                    )
                else:
                    rep.problem(f"conditioning {econ}: unknown source {src}")
            except DownloadError as e:
                rep.problem(f"conditioning {econ} {spec.get('name', spec)}: {e}")

    for spec in cfg.vintage_sources.get("cross_check_oecd", []):
        k = (spec["econ"], spec["freq"], spec["measure"], spec["unit"], spec["activity"])
        if k in oecd_done:
            continue
        oecd_done.add(k)
        try:
            _oecd_series(
                store, rep, save, spec["econ"], spec["freq"], spec, rule, day, required=False
            )
        except DownloadError as e:
            rep.problem(f"cross-check OECD {k}: {e}")

    for key in cfg.vintage_sources.get("cross_check_rtd_keys", []):
        if key in rtd_done:
            continue
        rtd_done.add(key)
        try:
            _rtd_series(store, rep, save, key, required=False)
        except DownloadError as e:
            rep.problem(f"cross-check RTD {key}: {e}")

    for name, url in RTD_BULK.items():
        try:
            store.fetch("rtd-bulk", name, url, timeout=900, required=False)
        except DownloadError as e:
            rep.problem(f"RTD bulk {name}: {e}")

    _check_target_interior_gaps(cfg, rep)

    (out_root / "manifest.json").write_text(
        json.dumps(
            {"download_date": rep.download_date.isoformat(), "series": rep.series},
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    (out_root / "problems.txt").write_text(
        "\n".join(rep.problems) + ("\n" if rep.problems else ""), encoding="utf-8"
    )
    return rep


def as_of_latest(table: pd.DataFrame, sid: str) -> pd.Series:
    last = max(pd.to_datetime(table["vintage_date"]).dt.date)
    return as_of(table, [sid], last, strict=False)[sid]


def latest_series_ids(spec: dict | None, econ: str, table_sids: set[str]) -> list[str]:
    """Series ids the `latest` spec (and its fallback) may have produced, in order of preference."""
    if not spec:
        return []
    out: list[str] = []
    src = spec.get("source")
    if src == "eurostat":
        filters = dict(spec["filters"])
        geo = filters.pop("geo", EUROSTAT_GEO_DEFAULT.get(econ, "EA21"))
        out.append(eurostat.series_id(spec["dataset"], {**filters, "geo": geo}))
    elif src == "valet":
        out.append(valet.series_id(spec["series"]))
    elif src == "statcan_wds":
        out.append(f"statcan:{spec['table']}:v{spec['vector']}")
    elif src == "statcan_manual":
        out += sorted(s for s in table_sids if s.startswith(f"statcan:{spec['table']}:"))
    if spec.get("fallback"):
        out += [s for s in latest_series_ids(spec["fallback"], econ, table_sids) if s not in out]
    return out


def _check_target_interior_gaps(cfg: Config, rep: RunReport) -> None:
    table_sids = set(rep.series)
    for econ, targets in cfg.targets.items():
        for tname, t in targets.items():
            if t.blocked:
                continue
            sids: list[str] = []
            if t.vintages:
                try:
                    sids.append(series_id_for(t.vintages, econ, t.freq, tname))
                except (KeyError, ValueError):
                    pass
                fb = t.vintages.get("fallback")
                if fb:
                    try:
                        fb_sid = series_id_for(fb, econ, t.freq, tname)
                        if fb_sid not in sids:
                            sids.append(fb_sid)
                    except (KeyError, ValueError):
                        pass
            try:
                lsids = latest_series_ids(t.latest, econ, table_sids)
            except (KeyError, ValueError, TypeError):
                lsids = []
            for lsid in lsids:
                if lsid not in sids:
                    sids.append(lsid)
            for sid in sids:
                if sid not in rep.series:
                    continue
                try:
                    tbl = read_table(Path(rep.series[sid]["path"]))
                    if tbl.empty:
                        continue
                    ser = as_of_latest(tbl, sid).dropna().sort_index()
                    if len(ser) < 2:
                        continue
                    pidx = pd.PeriodIndex(
                        [str(p).replace("-Q", "Q") for p in ser.index], freq=t.freq
                    )
                    full = pd.period_range(pidx.min(), pidx.max(), freq=t.freq)
                    missing = full.difference(pidx).sort_values()
                    if len(missing) > 0:
                        formatted = [
                            f"{p.year}-Q{p.quarter}" if t.freq == "Q" else str(p) for p in missing
                        ]
                        rep.problem(
                            f"{econ}/{tname} ({sid}): {len(missing)} interior gap(s) in latest vintage "
                            f"(e.g. {', '.join(formatted[:3])})"
                        )
                except Exception as e:  # noqa: BLE001
                    rep.problem(
                        f"{econ}/{tname} ({sid}): interior-gap check failed "
                        f"({type(e).__name__}: {_scrub_local_paths(str(e))[:200]})"
                    )


def _oecd_series(store, rep, save, econ, freq, spec, rule, day, *, required: bool = True):
    raw_files, raws, tables = [], [], []
    any_failed = False
    for area in OECD_AREAS[econ]:
        try:
            rf = oecd.download(
                store,
                area,
                freq,
                spec["measure"],
                spec["unit"],
                spec["activity"],
                required=required,
            )
        except DownloadError as e:
            rep.problem(f"{econ} {spec['measure']} [oecd {area}]: {e}")
            any_failed = True
            continue
        try:
            df_area = oecd.parse_csv(rf.path)
        except _PARSE_ERRORS as e:
            msg = store.quarantine(rf, f"{type(e).__name__}: {e}", required=required)
            rep.problem(f"OECD {econ} {spec['measure']} [{area}]: {msg}")
            any_failed = True
            continue
        if not np.isfinite(df_area["OBS_VALUE"]).any():
            msg = store.quarantine(rf, "zero finite observations", required=required)
            rep.problem(f"OECD {econ} {spec['measure']} [{area}]: {msg}")
            any_failed = True
            continue
        raw_files.append(rf)
        raws.append(str(rf.path))
        tables.append(df_area)
    if any_failed:
        return
    df = pd.concat(tables, ignore_index=True)
    # Splice: each edition must come from exactly one area code
    per_ed = df.groupby("EDITION")["REF_AREA"].nunique()
    multi = per_ed[per_ed > 1]
    if not multi.empty:
        rep.problem(
            f"OECD {econ} {spec['measure']}: editions with more than one area code: {list(multi.index)[:5]}"
        )
        df = df[~df["EDITION"].isin(multi.index)]
    sid = f"oecd:{econ}.{freq}.{spec['measure']}.{spec['unit']}.{spec['activity']}"

    def snaps():
        for ed, g in df.groupby("EDITION", sort=True):
            s = pd.Series(g["OBS_VALUE"].to_numpy(), index=g["TIME_PERIOD"].to_numpy())
            s = s[~s.index.duplicated(keep="last")].dropna()
            if s.empty:
                rep.problem(f"{sid}: edition {ed} is empty; dropped")
                continue
            lag = oecd.months_between(ed, max(s.index))
            if lag > MAX_EDITION_LAG_MONTHS:
                # A truncated edition (newest observation years old) is a broken vintage. It is
                # dropped, never patched: the previous edition stays visible until the next
                # complete one. Recorded here and in docs/data_quality.md.
                rep.problem(
                    f"{sid}: edition {ed} truncated (newest period {max(s.index)}, lag {lag} months); dropped"
                )
                continue
            yield oecd.edition_vintage_date(ed, rule, day), f"{ed}:{g['REF_AREA'].iloc[0]}", s

    try:
        changelog = snapshots_to_changelog(snaps(), sid, oecd.SOURCE)
    except _PARSE_ERRORS as e:
        for rf in raw_files:
            msg = store.quarantine(rf, f"{type(e).__name__}: {e}", required=required)
            rep.problem(f"OECD {econ} {spec['measure']} [{rf.name}]: {msg}")
        return
    if not _has_finite_obs(changelog):
        for rf in raw_files:
            msg = store.quarantine(
                rf, "zero finite observations after normalisation", required=required
            )
            rep.problem(f"OECD {econ} {spec['measure']} [{rf.name}]: {msg}")
        return
    save(sid, changelog, oecd.SOURCE, raws)


def _rtd_series(store, rep, save, key, *, required: bool = True):
    rf = ecb_rtd.download_history(store, key, required=required)
    try:
        table, problems = ecb_rtd.normalise(rf.path)
    except _PARSE_ERRORS as e:
        msg = store.quarantine(rf, f"{type(e).__name__}: {e}", required=required)
        rep.problem(f"RTD {key}: {msg}")
        return
    for p in problems:
        rep.problem(p)
    if not _has_finite_obs(table):
        msg = store.quarantine(rf, "zero finite observations", required=required)
        rep.problem(f"RTD {key}: {msg}")
        return
    save(ecb_rtd.series_id(key), table, ecb_rtd.SOURCE, [str(rf.path)])


def _statcan_realtime(store, rep, save, table_id, tname, statcan_probe_done=None):
    """Vintages of a StatCan real-time table. The source of record for the backtest is the
    DBnomics mirror of 36-10-0431 (fixed before the first full run); the StatCan zip is fetched
    when the WDS lets it through and kept as evidence for the planned switch to direct parsing
    (`statcan.normalise_realtime_table`), which changes series ids and therefore cache keys and
    is done only as a recorded source change after the run."""
    if statcan_probe_done is None or table_id not in statcan_probe_done:
        rf = statcan.try_download_full_table(store, table_id, required=False)
        if statcan_probe_done is not None:
            statcan_probe_done[table_id] = rf
        if rf is None:
            rep.problem(f"statcan {table_id}: full-table zip challenged; using DBnomics mirror")
        else:
            rep.problem(
                f"statcan {table_id}: full-table zip downloaded ({rf.sha256[:16]}); DBnomics mirror "
                "remains the source of record until the direct-parsing switch is recorded"
            )
    if table_id != "36100431":
        rep.problem(f"statcan {table_id}: no mirror available; vintages not loaded")
        return
    estim = {"gdp": "estim_24", "consumption": "estim_12"}[tname]
    raw = dbnomics.download_realtime(
        store, table_id, ["estim_24", "estim_12"], "price_1", "sea_adj_1"
    )
    ok = _normalise_and_save(
        store,
        rep,
        save,
        raw,
        lambda: dbnomics.normalise(raw.path, table_id, estim, "price_1", "sea_adj_1"),
        dbnomics.series_id(table_id, estim, "price_1", "sea_adj_1"),
        dbnomics.SOURCE,
        f"dbnomics {table_id} ({tname})",
    )
    if not ok:
        for sib_estim in ("estim_24", "estim_12"):
            sib_sid = dbnomics.series_id(table_id, sib_estim, "price_1", "sea_adj_1")
            entry = rep.series.pop(sib_sid, None)
            if entry is not None:
                Path(entry["path"]).unlink(missing_ok=True)


def _latest(store, rep, save, econ, tname, spec):
    src = spec["source"]
    if src == "eurostat":
        filters = dict(spec["filters"])
        geo = filters.pop("geo", EUROSTAT_GEO_DEFAULT.get(econ, "EA21"))
        rf = eurostat.download(store, spec["dataset"], filters, geo)
        _normalise_and_save(
            store,
            rep,
            save,
            rf,
            lambda: eurostat.normalise(
                rf.path, spec["dataset"], {**filters, "geo": geo}, store.today
            ),
            eurostat.series_id(spec["dataset"], {**filters, "geo": geo}),
            eurostat.SOURCE,
            f"{econ}/{tname} [latest {src}]",
        )
    elif src == "valet":
        rf = valet.download(store, spec["series"])
        _normalise_and_save(
            store,
            rep,
            save,
            rf,
            lambda: valet.normalise(rf.path, spec["series"], store.today),
            valet.series_id(spec["series"]),
            valet.SOURCE,
            f"{econ}/{tname} [latest {src}]",
        )
    elif src == "statcan":
        rf = statcan.try_download_full_table(store, spec["table"], required=True)
        if rf is None:
            rep.problem(
                f"{econ}/{tname}: statcan latest table {spec['table']} unreachable (Cloudflare challenge)"
            )
    elif src == "statcan_wds":
        try:
            rf = statcan.download_vector(store, spec["table"], spec["vector"])
        except DownloadError as e:
            if not spec.get("fallback"):
                raise
            rep.problem(f"{econ}/{tname}: statcan_wds failed ({e}); using fallback latest source")
            _latest(store, rep, save, econ, tname, spec["fallback"])
            return
        try:
            table, sid = statcan.normalise_wds_latest(
                rf.path, spec["table"], spec["vector"], rf.download_date
            )
        except _PARSE_ERRORS as e:
            msg = store.quarantine(rf, f"{type(e).__name__}: {e}", required=True)
            if spec.get("fallback"):
                rep.problem(
                    f"{econ}/{tname}: statcan_wds failed ({msg}); using fallback latest source"
                )
                _latest(store, rep, save, econ, tname, spec["fallback"])
            else:
                rep.problem(f"{econ}/{tname} [latest {src}]: {msg}")
            return
        if not _has_finite_obs(table):
            msg = store.quarantine(rf, "zero finite observations", required=True)
            if spec.get("fallback"):
                rep.problem(
                    f"{econ}/{tname}: statcan_wds failed ({msg}); using fallback latest source"
                )
                _latest(store, rep, save, econ, tname, spec["fallback"])
            else:
                rep.problem(f"{econ}/{tname} [latest {src}]: {msg}")
            return
        save(sid, table, statcan.SOURCE, [str(rf.path)])
    elif src == "statcan_manual":
        rf = statcan.find_manual_table(store, spec["table"])
        if rf is None:
            rep.problem(
                f"{econ}/{tname}: no owner-supplied StatCan file {spec['table']}-eng.zip under data/raw/statcan-manual"
            )
        else:
            try:
                table, sid = statcan.normalise_manual_latest(
                    rf.path, spec["table"], dict(spec["member"]), rf.download_date
                )
            except _PARSE_ERRORS as e:
                rep.problem(
                    f"{econ}/{tname} [latest {src}]: {type(e).__name__}: {_scrub_local_paths(str(e))}"
                )
                return
            if not _has_finite_obs(table):
                rep.problem(f"{econ}/{tname} [latest {src}]: zero finite observations")
                return
            save(sid, table, statcan.SOURCE, [str(rf.path)])
    else:
        rep.problem(f"{econ}/{tname}: unknown latest source {src}")
