"""Command-line entry points. Phase 1 stubs; later phases fill them in."""

from __future__ import annotations

import typer

app = typer.Typer(no_args_is_help=True, help="foundation-forecast tasks")


@app.command()
def data() -> None:
    """Download and normalise vintage data into data/raw and data/normalised."""
    from .data.pipeline import run_data

    rep = run_data()
    for sid, meta in sorted(rep.series.items()):
        typer.echo(f"{sid}: {meta['rows']} rows  sha256 {meta['sha256'][:12]}")
    if rep.problems:
        typer.echo(
            f"\n{len(rep.problems)} problem(s) recorded in data/normalised/problems.txt:", err=True
        )
        for p in rep.problems:
            typer.echo(f"  - {p}", err=True)


@app.command()
def quality() -> None:
    """Validate the RTD rebuild against ECB bulk files and write docs/data_quality.md."""
    from pathlib import Path

    from .config import load_config
    from .data import quality as q
    from .data import validate
    from .data.raw import RAW_ROOT
    from .data.store import NORMALISED_ROOT, read_all

    cfg = load_config()
    table = read_all()
    if table.empty:
        typer.echo("no normalised data; run `ffcast data` first", err=True)
        raise typer.Exit(code=2)
    bulk = None
    zips = sorted(RAW_ROOT.glob("rtd-bulk/*/quarterly.zip"))
    if zips:
        res = []
        for key in validate.BULK_COLUMN_PATTERNS:
            if f"rtd:{key}" in set(table["series_id"]):
                res += validate.compare_key(table, key, zips[-1])
        bulk = validate.summarise(res)
        bad = [r for r in res if not r.ok]
        typer.echo(
            f"bulk validation: {len(res)} vintage files compared, {len(bad)} with differences"
        )
        for r in bad[:10]:
            typer.echo(
                f"  {r.key} {r.bulk_file}: bulk {r.n_bulk} rebuilt {r.n_rebuilt} "
                f"match {r.n_match}; e.g. {r.mismatches[:3]}"
            )
    problems_file = NORMALISED_ROOT / "problems.txt"
    problems = (
        problems_file.read_text(encoding="utf-8").splitlines() if problems_file.exists() else []
    )
    text = q.build_report(table, cfg, bulk, problems)
    out = Path(__file__).resolve().parents[2] / "docs" / "data_quality.md"
    q.write_report(text, out)
    typer.echo(f"wrote {out}")


@app.command()
def smoke(
    origin: str = typer.Option("2024-06-25", help="Origin date YYYY-MM-DD"),
    models: str = typer.Option("", help="Comma-separated foundation models to run (default all)"),
    skip_bench: bool = typer.Option(False, help="Skip the classical benchmarks"),
) -> None:
    """Phase 3 smoke test: every model and benchmark forecasts every target at one origin."""
    import datetime as dt
    import subprocess
    import sys
    from pathlib import Path

    from .models import lean

    dt.date.fromisoformat(origin)  # validate
    root = Path(__file__).resolve().parents[2]
    suffix = "_fm" if skip_bench else ""
    workdir = root / "data" / "smoke" / f"{origin}{suffix}"
    out = root / "data" / "smoke" / f"smoke_{origin}{suffix}.csv"
    # stage 1 (heavy, exits): panels, benchmarks, worker request files
    r1 = subprocess.run(
        [
            sys.executable,
            "-m",
            "ffcast.models.smoke",
            "stage1",
            origin,
            str(workdir),
            models,
            "0" if skip_bench else "1",
        ],
        cwd=str(root),
    )
    if r1.returncode != 0:
        raise typer.Exit(code=r1.returncode)
    # stage 2 (this lean process): workers one at a time
    status = lean.run_all(workdir / "requests", workdir / "responses")
    for k, v in status.items():
        typer.echo(f"worker {k}: {'ok' if v == 'ok' else 'FAILED: ' + v.splitlines()[-1][:160]}")
    # stage 3 (heavy): checks and tables
    r3 = subprocess.run(
        [sys.executable, "-m", "ffcast.models.smoke", "stage3", str(workdir), str(out)],
        cwd=str(root),
    )
    raise typer.Exit(code=r3.returncode)


@app.command()
def backtest(
    window: str = typer.Option("primary", help="primary | extension | all"),
    first: str = typer.Option("", help="First origin YYYY-MM-DD (overrides the window start)"),
    last: str = typer.Option("", help="Last origin YYYY-MM-DD (overrides the window end)"),
    models: str = typer.Option("", help="Comma-separated foundation models (default all)"),
    modes: str = typer.Option("", help="Comma-separated input modes (default from config)"),
    skip_bench: bool = typer.Option(False, help="Do not run the classical benchmarks"),
    skip_fm: bool = typer.Option(False, help="Do not run the foundation models"),
    processes: int = typer.Option(0, help="Benchmark processes (default from config)"),
    force: bool = typer.Option(False, help="Recompute even when the cache key matches"),
    note: str = typer.Option(
        "", help="Recorded in run_manifest.json (e.g. why the config changed since the first run)"
    ),
    verify: int = typer.Option(
        0, help="Recompute benchmarks at N stored origins and compare instead of running"
    ),
) -> None:
    """Phase 4 backtest: three stages (heavy stage 1 and 3 in subprocesses, lean stage 2)."""
    import datetime as dt
    import json
    import subprocess
    import sys
    from pathlib import Path

    from .config import load_config
    from .eval.backtest import BACKTEST_ROOT, origin_list
    from .models import lean

    cfg = load_config()
    origins = origin_list(cfg, window, first or None, last or None)
    root = Path(__file__).resolve().parents[2]
    if verify:
        import random

        rng = random.Random(0)
        from .eval.store import read_meta

        have = sorted({dt.date.fromisoformat(o) for o in read_meta()["origin"].unique()})
        pick = rng.sample(have, min(verify, len(have)))
        spec = json.dumps({"origins": [o.isoformat() for o in pick]})
        r = subprocess.run(
            [sys.executable, "-m", "ffcast.eval.backtest", "verify", spec], cwd=str(root)
        )
        raise typer.Exit(code=r.returncode)
    workdir = BACKTEST_ROOT / "work" / dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    spec = {
        "origins": [o.isoformat() for o in origins],
        "workdir": str(workdir),
        "modes": [m for m in modes.split(",") if m] or None,
        "run_bench": not skip_bench,
        "models": [] if skip_fm else ([m for m in models.split(",") if m] or None),
        "processes": processes or None,
        "force": force,
        "note": note,
    }
    typer.echo(f"{len(origins)} origins {origins[0]} .. {origins[-1]}; workdir {workdir}")
    r1 = subprocess.run(
        [sys.executable, "-m", "ffcast.eval.backtest", "stage1", json.dumps(spec)], cwd=str(root)
    )
    if r1.returncode != 0:
        raise typer.Exit(code=r1.returncode)
    if (workdir / "requests").exists() and any((workdir / "requests").glob("*.json")):
        status = lean.run_all(workdir / "requests", workdir / "responses")
        for k, v in status.items():
            typer.echo(
                f"worker {k}: {'ok' if v == 'ok' else 'FAILED: ' + v.splitlines()[-1][:160]}"
            )
    r3 = subprocess.run(
        [
            sys.executable,
            "-m",
            "ffcast.eval.backtest",
            "stage3",
            json.dumps({"workdir": str(workdir), "note": note}),
        ],
        cwd=str(root),
    )
    raise typer.Exit(code=r3.returncode)


@app.command()
def score() -> None:
    """Regenerate every scoring table from the forecast store (Phase 4). Output stays under
    data/backtest/tables (private until Gate 4)."""
    from .eval.backtest import build_outturns
    from .eval.bias import write_bias_tables
    from .eval.scoring import score_tables, write_tables

    rep = build_outturns()
    typer.echo(f"outturns: {rep}")
    tables = score_tables()
    if not tables:
        typer.echo("no forecasts stored")
        raise typer.Exit(code=1)
    d = write_tables(tables)
    typer.echo(f"wrote {d} ({', '.join(f'{k}={len(v)}' for k, v in tables.items())})")
    typer.echo(f"wrote {write_bias_tables()}")
    # The SPF table is rebuilt from stored model points when an SPF run exists, so that `just
    # score` regenerates every table; the model runs themselves need `ffcast spf`.
    from .eval.spf import SPF_ROOT, run_spf
    from .eval.summary import write_summary

    if (SPF_ROOT / "work" / "task_meta.json").exists():
        typer.echo(f"spf tables: {run_spf(skip_models=True)}")
    typer.echo(f"wrote {write_summary()}")


@app.command()
def spf(
    models: str = typer.Option("", help="Comma-separated foundation models (default all)"),
    skip_bench: bool = typer.Option(False, help="Do not run the classical benchmarks"),
    skip_models: bool = typer.Option(False, help="Only rebuild tables from stored model points"),
) -> None:
    """ECB SPF comparison (Phase 4, Q4): survey windows, matched model runs at the survey
    deadlines, outturns in survey definitions and fixed-event regressions. Tables stay under
    data/backtest/tables."""
    from .eval.spf import run_spf

    rep = run_spf(
        models=[m for m in models.split(",") if m] or None,
        run_bench=not skip_bench,
        skip_models=skip_models,
    )
    typer.echo(str(rep))


def _registry_paths(root: str, ledger: str):
    from pathlib import Path

    from .registry.core import LEDGER_PATH, REGISTRY_ROOT, Paths

    r = Path(root) if root else REGISTRY_ROOT
    led = Path(ledger) if ledger else (LEDGER_PATH if not root else r / "ledger.jsonl")
    return Paths(root=r, ledger=led)


@app.command("registry-init")
def registry_init(
    root: str = typer.Option("", help="Registry folder (default: registry/; scratch for a trial)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
    prereg: str = typer.Option("", help="Pre-registration text (default: PREREGISTRATION.md)"),
) -> None:
    """First ledger entry: the hash of the pre-registration text (Phase 5, after Gate 5)."""
    from pathlib import Path

    from .registry import core

    paths = _registry_paths(root, ledger)
    if not root:
        from .config import load_config

        if not load_config().registry.get("enabled", False):
            typer.echo(
                "registry.enabled is false: the real ledger waits for HUMAN GATE 5", err=True
            )
            raise typer.Exit(code=2)
    e = core.init_genesis(paths, Path(prereg) if prereg else core.PREREG_PATH)
    typer.echo(f"entry 0: pre-registration {e['payload_sha256']}  entry hash {e['entry_hash']}")


@app.command("registry-run")
def registry_run(
    origin: str = typer.Argument("", help="Origin date YYYY-MM-DD (default: the current origin)"),
    root: str = typer.Option("", help="Registry folder (default: registry/; scratch for a trial)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
    dry_run: bool = typer.Option(False, help="Trial in a scratch root; recorded in the manifest"),
    accept_incomplete: bool = typer.Option(
        False, help="Seal although some downloads failed (affected targets are skipped)"
    ),
    min_required_share: float | None = typer.Option(
        None,
        help="With --accept-incomplete: seal only if at least this share (0 to 1) of the "
        "required downloads succeeded (the scheduled end-of-day attempt passes 0.5)",
    ),
    allow_worker_failure: bool = typer.Option(
        False,
        help="Owner override: seal although a foundation-model worker failed; recorded in "
        "manifest.json as worker_override (Amendment 2, item 2.2)",
    ),
    incomplete_after: str | None = typer.Option(
        None,
        help="HH:MM in America/Toronto: if the snapshot finishes at or after this time on the "
        "run day, apply --accept-incomplete (scheduled job passes 23:15)",
    ),
) -> None:
    """Run one live registry origin: snapshot, forecast, seal, ledger entry (Phase 5)."""
    import datetime as dt
    import json

    from .registry import core

    if min_required_share is not None and not 0.0 <= min_required_share <= 1.0:
        raise typer.BadParameter("must be within [0, 1]", param_hint="--min-required-share")
    if incomplete_after is not None:
        try:
            core._parse_hhmm(incomplete_after)
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--incomplete-after") from e
    res = core.registry_run(
        dt.date.fromisoformat(origin) if origin else None,
        paths=_registry_paths(root, ledger),
        dry_run=dry_run,
        accept_incomplete=accept_incomplete,
        min_required_share=min_required_share,
        allow_worker_failure=allow_worker_failure,
        incomplete_after=incomplete_after,
    )
    if "status_counts" in res:  # absent when an interrupted run was only completed
        res["status_counts"] = {"/".join(k): int(v) for k, v in res["status_counts"].items()}
    typer.echo(json.dumps(res, indent=1, default=str))


@app.command("registry-status")
def registry_status(
    root: str = typer.Option("", help="Registry folder (default: registry/)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
) -> None:
    """Print whether a run is due today, as JSON (the scheduled job reads `due`)."""
    import json

    from .registry import core

    typer.echo(json.dumps(core.status(_registry_paths(root, ledger))))


@app.command("registry-verify")
def registry_verify(
    root: str = typer.Option("", help="Registry folder (default: registry/)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
    recompute: str = typer.Option("", help="Also rerun this origin from its stored snapshot"),
) -> None:
    """Check every ledger entry against the private files; optionally rerun one origin."""
    import datetime as dt

    from .registry import core

    paths = _registry_paths(root, ledger)
    problems = core.verify(paths)
    for p in problems:
        typer.echo(f"PROBLEM: {p}", err=True)
    if recompute:
        same = core.recompute(dt.date.fromisoformat(recompute), paths)
        typer.echo(f"recompute {recompute}: {same}")
        if not all(same.values()):
            problems.append("recomputed files differ")
    typer.echo("ledger verified: every entry matches" if not problems else "verification FAILED")
    raise typer.Exit(code=1 if problems else 0)


@app.command("registry-score")
def registry_score(
    root: str = typer.Option("", help="Registry folder (default: registry/)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
    out: str = typer.Option(
        "",
        help="Output folder (default: <root>/scoring/<last_origin>/); an existing non-empty "
        "folder is never overwritten",
    ),
    backtest_scores: str = typer.Option(
        "",
        help="Backtest scores.csv for the Q5 comparison (default: "
        "data/backtest/tables/scores.csv if present; an explicit path must exist)",
    ),
) -> None:
    """Score the live record (PREREGISTRATION.md §9). Refused, with nothing computed or written,
    unless the ledger verifies and every monthly target has at least 12 counting origins
    (Amendment 2, item 2.4.5). There is no override."""
    import json
    from pathlib import Path

    from .eval.store import BACKTEST_ROOT
    from .registry.scoring import ScoringRefusedError, score_registry

    paths = _registry_paths(root, ledger)
    bt_path = (
        Path(backtest_scores)
        if backtest_scores
        else (BACKTEST_ROOT / "tables" / "scores.csv" if not root else None)
    )
    try:
        res = score_registry(
            paths,
            out_dir=Path(out) if out else None,
            backtest_scores_path=bt_path,
            backtest_scores_required=bool(backtest_scores),
        )
    except ScoringRefusedError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps(res, indent=1, default=str))


@app.command("site-export")
def site_export(
    out: str = typer.Option("", help="Output directory (default site/public/data)"),
    root: str = typer.Option("", help="Backtest store (default data/backtest)"),
) -> None:
    """Export the published backtest for the public site (Phase 7): score tables, per-origin
    medians and interval bounds, and first-release outturns, as JSON under site/public/data.
    Refuses unless the private tables are the published ones. Nothing is pushed or deployed."""
    from pathlib import Path

    from .eval.store import BACKTEST_ROOT
    from .site_export import SITE_DATA, ExportError, build, write

    try:
        files = build(root=Path(root) if root else BACKTEST_ROOT)
    except ExportError as e:
        typer.echo(f"refused: {e}")
        raise typer.Exit(code=1) from e
    d = write(files, Path(out) if out else SITE_DATA)
    for name, data in files.items():
        typer.echo(f"{len(data):>9,d}  {name}")
    typer.echo(f"wrote {len(files)} files, {sum(map(len, files.values())):,d} bytes, to {d}")


@app.command("registry-publish")
def registry_publish(
    origin: str = typer.Argument(..., help="Origin date YYYY-MM-DD"),
    out: str = typer.Option("", help="Staging folder (default: registry/public/<origin>/)"),
    release: bool = typer.Option(False, help="Create the GitHub release registry-<origin>"),
    root: str = typer.Option("", help="Registry folder (default: registry/)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
) -> None:
    """Disclose one sealed origin under Amendment 1: stage byte-identical copies, optionally
    upload them as a GitHub release."""
    from pathlib import Path

    from .registry import publish

    paths = _registry_paths(root, ledger)
    dest = Path(out) if out else paths.root / "public" / origin
    try:
        staged = publish.bundle(paths, origin, dest)
        for p in staged:
            typer.echo(f"staged {p}")
        if release:
            typer.echo(publish.release(origin, staged))
    except publish.PublishError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command("registry-publish-pending")
def registry_publish_pending(
    dry_run: bool = typer.Option(False, help="List what would be published, publish nothing"),
    root: str = typer.Option("", help="Registry folder (default: registry/)"),
    ledger: str = typer.Option("", help="Ledger file (default: ledger/ledger.jsonl)"),
) -> None:
    """Publish, as GitHub releases, every sealed origin whose ledger line is on the public remote
    and that has no release yet (Amendment 1). The scheduled job calls this."""
    from .registry import publish

    try:
        done = publish.publish_pending(_registry_paths(root, ledger), dry_run=dry_run)
    except publish.PublishError as exc:
        typer.echo(f"refused: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    verb = "would publish" if dry_run else "published"
    typer.echo(f"{verb}: {', '.join(done) if done else 'nothing pending'}")


def _not_implemented(name: str) -> int:
    typer.echo(f"{name}: not implemented yet (see STATUS.md for the current phase)", err=True)
    return 2
