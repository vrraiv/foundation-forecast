# Live registry (Phase 5)

Purpose: a forecast record that can later be proven to have existed at each date, without
publishing the forecasts. What the record contains and how it will be scored is fixed in
`PREREGISTRATION.md`; this file describes the machinery, the trial run, and the two proposals
the plan asks for (backup, scheduling). State on 2026-11-19: the registry is enabled in the
configuration and the scheduled task is registered, on the owner's instruction, but no live run
can happen until the owner has approved the pre-registration text and `ffcast registry-init` has
hashed it into ledger line 0.

## Commands

    uv run ffcast registry-init                 # entry 0: hash of PREREGISTRATION.md
    uv run ffcast registry-run [YYYY-MM-DD]     # one origin: snapshot, forecast, seal, ledger entry
    uv run ffcast registry-verify [--recompute YYYY-MM-DD]

All three take `--root` (and `--ledger`) to work in a scratch folder; `registry-run --dry-run`
requires one. A live run additionally requires `registry.enabled: true`, a clean working tree
and a pre-registration entry in the ledger. An origin in the future, a date that is not an
origin, and an origin already in the ledger are refused.

## What a run does

1. **Snapshot.** The data pipeline of `ffcast data` downloads every source into
   `registry/origins/<origin>/snapshot/raw` and writes the normalised change-log tables to
   `.../snapshot/normalised`. The backtest's `data/normalised` is never touched (its file hashes
   are in every backtest cache key). About 0.6 GB per origin, mostly OECD editions and the ECB
   real-time database.
2. **Forecast.** Two information sets from the one snapshot (`PREREGISTRATION.md`, section 3):
   `realtime`, the backtest rule at the origin, and `live`, everything public at the run. Both go
   through the backtest's own functions (`stage1_origin` for panels, benchmarks and task
   building, the worker processes, `stage3` for parsing and the validity guard); `live` mode
   feeds them a re-dated copy of the snapshot table and a config whose targets point at the
   national series (`ffcast.registry.live`). No second panel builder exists. Models: the active
   foundation models only (`Config.active_foundation_models()`), so a retired model never runs.
3. **Seal.** `forecasts.parquet` and `status.parquet` are written with fixed column order, sorted
   rows, no timestamps, runtimes or cache keys, and no writer metadata, so the bytes depend only
   on the values. A 256-bit salt is drawn from the operating system. The configuration and the
   lockfiles (root and each active model environment) are copied to `pins/`. `manifest.json`
   records the origin, run time (UTC), lateness, code commit, design hash, pre-registration
   hash, the salted commitments `SHA-256(salt || file)` to both parquet files, the snapshot
   digest (SHA-256 over the sorted list of every snapshot file's path and hash), the pins'
   hashes and each model's weights digest.
4. **Ledger.** One line is appended to `ledger/ledger.jsonl`: sequence number, kind, origin,
   SHA-256 of the manifest file, the time of appending (UTC), the previous line's hash, and the
   line's own hash.
   The line is then time-stamped (`registry.opentimestamps`: `stub` writes a placeholder and
   contacts nobody; `ots` obtains an OpenTimestamps proof). In `ots` mode the line's hash is
   written to a small text file and a standard `.ots` proof is stored next to it. What is sent
   to the public calendar servers is one 32-byte value: the SHA-256 of that file's hash followed
   by a random nonce, so not even the line's hash leaves the machine. The proof starts as a
   calendar commitment and can be upgraded to a Bitcoin attestation and checked later with any
   OpenTimestamps client or the opentimestamps.org page, using the text file and the `.ots`
   file. The reference command-line client does not run on Windows (its Bitcoin library fails
   to load OpenSSL), so the registry uses the client's library (`opentimestamps` 0.5.0, in the
   root lockfile) directly. Tested once on 2026-11-19 with the trial entry's hash: accepted by
   all three default calendars, 584-byte proof, proof check passes.

Private layout (`registry/` is git-ignored):

    registry/prereg/PREREGISTRATION.md        the text as hashed, plus proofs/
    registry/origins/<origin>/snapshot/       raw downloads and normalised tables
    registry/origins/<origin>/forecasts.parquet, status.parquet, salt.hex, manifest.json
    registry/origins/<origin>/pins/           config and lockfiles used
    registry/origins/<origin>/proofs/         time-stamp proof of the ledger line
    registry/origins/<origin>/work/           worker requests and responses (not hashed)

Public: `ledger/ledger.jsonl` only. It contains dates and hashes. The salt keeps a guessed
forecast file from being confirmed against the ledger; the manifest itself is private because it
lists counts of failed models and data problems, which are forecast-adjacent.

## Verify

`registry-verify` reports a problem if any of these fails: the chain (sequence, each `prev`, each
line's own hash, the first line being the pre-registration, one line per origin); the private
copy of the pre-registration against line 0; for every run line, the manifest against the
ledger, the forecast and status files against the salted commitments, the snapshot against its
digest, the pinned files against their hashes, the local weights against the digests where the
weights are present, the time-stamp proof or placeholder against the line's hash; and a sealed
origin on disk that has no ledger line (a truncated ledger). `--recompute` reruns one origin
from its stored snapshot and pinned configuration and compares both files byte for byte.

Tests (`tests/test_registry.py`, synthetic files, no model and no network): a clean registry
verifies; 17 kinds of tampering each make it fail (forecast, status, snapshot edit and added
file, manifest, salt, pinned lockfile, pre-registration text, a ledger field, a ledger line
rewritten with a fresh hash, a removed middle line, a removed last line, reordered lines, a
deleted forecast file, a deleted origin, forecast files swapped between origins, a removed
proof); the ledger refuses a second line for an origin, a second pre-registration, and a run
before the pre-registration; live runs are refused before Gate 5; the forecast file's bytes do
not depend on row order; the plain hash of the forecast file appears in neither manifest nor
ledger; `live` mode joins the national series to the vintage history as specified; an interrupted run
is completed without touching sealed files; and an overtaken origin is refused.

What the machinery cannot prove by itself: that an entry existed at its date. That is what the
independent time stamps are for (approved by the owner on 2026-11-19; switched on with the
registry) together with the public git history of the ledger. `registry-verify` checks that
each proof belongs to its ledger line and carries an attestation; it does not check the Bitcoin
attestation itself, which any OpenTimestamps client can do once the proof has been upgraded.

## Trial run

Run on 2026-11-19 in a scratch folder (`data/registry_trial_20261119/`, git-ignored), with a
placeholder pre-registration, time-stamping on `stub`, origin 2026-10-26. The origin had passed,
so this was also a test of the late-run rule. No forecast value was read or printed; only
statuses, dates and hashes were inspected.

- **First attempt failed, usefully.** After 32 minutes of downloading, the ECB data service
  timed out and the unhandled network error ended the run. Nothing had been sealed and the
  ledger still held only the placeholder entry. Fix: every download now gets three attempts
  (waits of 10 and 40 seconds; network errors, HTTP 429 and 5xx); a download that still fails is
  listed, and a run refuses to seal an incomplete snapshot unless `--accept-incomplete` is given,
  in which case the failures go into the manifest. Repeating a run the same day reuses the files
  already downloaded.
- **Second attempt sealed.** 28 minutes, most of it download. Snapshot: 175 files, 76 series,
  576 MB, no failed download. All five model workers ok in both modes. Status rows: 224 ok in
  `realtime`, 228 ok in `live`, none skipped, none in error (the difference is four multivariate
  cells for one target whose balanced panel has a single column under the backtest rule).
  37,872 forecast rows, 280 KB. Manifest: late by 24 days, trial, working tree not clean (the
  Phase 5 code was uncommitted), all recorded.
- **The two information sets differ as designed.** Last observed period of each target,
  `realtime` versus `live`: Canadian CPI and CPI-XFET 2026-09 / 2026-10, unemployment 2026-08 /
  2026-10, retail 2026-06 / 2026-08, GDP and consumption 2026-Q2 in both; euro-area HICP
  2026-08 / 2026-10, core HICP 2026-09 / 2026-10, unemployment and retail 2026-07 / 2026-09,
  GDP 2026-Q2 / 2026-Q3, consumption 2026-Q2 in both. (For a late run `live` uses the run day's
  data, which is why it is reported separately.)
- **Like for like with the backtest.** The backtest store already holds origin 2026-10-26. The
  trial's `realtime` rows, from a fresh download made 24 days after the origin, are identical to
  the store's for that origin: 18,720 of 18,720 rows, same target periods, every benchmark and
  all five models, the pseudo-vintage targets included.
- **Joined history.** Four targets take early history from the vintage source in `live` mode:
  Canadian retail (from 2017-01, 312 earlier months from the OECD), Canadian CPI (1995-01, 420
  months), Canadian unemployment (1976-01, 192 months), euro-area retail (2000-01, 60 months).
- **National series against the vintage sources on their overlap** (largest absolute difference
  of the transformed series): Canadian GDP, consumption and unemployment 0; Canadian retail 0.008
  percentage points over 115 months, joined to the OECD history at 2017-01; Canadian CPI 0.012;
  euro-area GDP and consumption 0.001; HICP 0.010; unemployment 0.1 (one decimal of rounding);
  euro-area retail 0.12, the only pair where the two sources visibly differ.
- **Verification and rerun.** `registry-verify --recompute 2026-10-26` (5 minutes): every ledger
  entry matches its private files, and the rerun from the stored snapshot and pinned
  configuration reproduced `forecasts.parquet` and `status.parquet` byte for byte, with all
  models rerun.

Not exercised by the trial: an on-time run (the next origin is 2026-11-25), the scheduled job,
and a run from a clean committed tree. Real time-stamping was tested separately (step 4 above).

## Proposal: backup (plan step 7)

The owner asked on 2026-11-19 for an encrypted cloud backup of all git-ignored work on their
OneDrive, with restic or similar. Proposal, nothing set up:

- **Tool:** restic with its rclone backend pointed at OneDrive. restic encrypts on this machine
  before upload (the store holds unpublished forecasts), deduplicates (monthly snapshots repeat
  most raw files), and verifies with `restic check`.
- **Scope:** `registry/` in full (it cannot be rebuilt: the snapshots are the only record of
  what was public on each run day, and the salts are needed for every proof) and `data/` except
  `data/models/` (weights are re-downloadable at pinned revisions and verified by hash) and the
  virtual environments (rebuilt from lockfiles). About 5 GB to start, about 0.6 GB per month.
- **When:** after every registry run, as the last step of the scheduled job, and once now for
  `data/`.
- **Password:** in the owner's password manager, not on this machine in a file and not in the
  repository. Without it the backup is unreadable; with only it and OneDrive the registry is
  recoverable.
- **Restore test:** once after setup and once a year: restore to a scratch folder and run
  `registry-verify --root` on it.
- **Owner steps:** create the rclone OneDrive remote (an interactive login), choose the folder,
  choose the password. The agent can write the two-line backup script and the restore test once
  the remote exists.
- A second copy on an external disk would protect against losing access to the account.

## Backup as built (2026-11-19)

Differs from the proposal in one way: no rclone. The repository is an ordinary folder inside
the owner's OneDrive-synced directory, and the OneDrive client uploads it; restic encrypts
before writing, so only ciphertext reaches OneDrive. `scripts/registry_backup.ps1` backs up
`registry/` and `data/` (minus `data/models/`) and runs `restic check`; `scripts/restic.ps1`
runs any restic command against this repository using `FFCAST_RESTIC_REPOSITORY` and
`FFCAST_RESTIC_PASSWORD_FILE` from the user's Windows profile and ignores the generic
`RESTIC_*` variables. First backup 451 MiB stored for 2.5 GiB read (raw OECD and ECB text
compresses to a few percent). Restore test passed: restored copies of the trial run and of
`registry/` verify with `registry-verify`, and the restored trial equals the original file
for file. To restore after a loss: install restic, point the two variables at the repository
folder and a file holding the password, `pwsh scripts/restic.ps1 restore latest --target <dir>`,
then `ffcast registry-verify --root <dir>/registry`.

## Storage outlook and possible futures (owner's note, 2026-11-19)

Nothing here is decided or built. The owner flagged two possibilities to keep on record: after
two or three years the local footprint may no longer be welcome on this machine, so that a
project like this becomes a candidate for cloud-only storage; or the project runs for only one
or two years and is then archived.

Measured on 2026-11-19: `data/` 5.8 GB, of which model weights 3.9 GB, the backtest store 1.4 GB
(1.1 GB of it one-off worker files), raw backtest downloads 0.6 GB, the trial run 0.6 GB. Each
monthly origin adds about 0.6 GB locally, almost all raw OECD and ECB downloads, which compress
to a few percent: the backup stored 451 MiB for 2.5 GiB read. Projection, local / backup: about
13 GB / under 2 GB after one year, about 41 GB / 3 to 5 GB after five (the backup figures are
estimates from one backup).

What has to stay on this machine for the monthly run: the code, the environments, the weights
of the five active models (about 2.8 GB; TimesFM 3.0's 1.3 GB is needed only to reproduce its
published backtest), `registry/prereg/`, and the ledger. A run does not read earlier origins.

What could live in the cloud only, with the backup as the sole copy:

- The data snapshots of past origins (`registry/origins/<origin>/snapshot/`), which are nearly
  all of the growth. Consequence: `registry-verify` checks every origin's snapshot against its
  digest and would report an offloaded one as changed. Offloading therefore needs a small
  addition first: an explicit "archived" state per origin, in which verify checks the manifest,
  the commitments and the proof locally and names the snapshot as held in the backup, plus a
  command that restores an origin for a full check or a rerun. That is a change to tooling, not
  to the design, and needs no amendment; it must not alter any sealed file.
- Scoring needs the snapshots back for `live` outturns (the registry's own monthly snapshots
  are the vintages), so the first scoring, after 12 origins, restores them.
- The backtest's one-off worker files (`data/backtest/work/`, 1.1 GB) and the trial run
  (0.6 GB) can be dropped locally at any time once they are in the backup.
- Before anything exists only in the cloud, the backup should stop being a single copy: a
  second repository or an offline copy, and a restore test of what is about to be removed.

Storing snapshots compressed locally was considered and not done: it would change how sealed
files are stored for 7 GB a year.

If the project is archived after one or two years:

- Stop: disable the scheduled task and set `registry.enabled: false`. The ledger then simply
  ends; `scripts/check_ledger.py --expect` and the scheduled GitHub check would report the
  missing origins, so the workflow's schedule is removed in the same commit and the end is
  stated in STATUS and, as a dated note, in `PREREGISTRATION_AMENDMENTS.md`.
- The pre-registration's scoring rule still applies to what exists: no score before 12 origins
  have outturns, and outturns keep arriving for up to 12 months after the last origin (the
  12-step horizon) and another 12 for the revised outturn. Archiving early means either running
  the data snapshots (without forecasts) long enough to collect outturns, or scoring only what
  the vintage sources can supply later. That choice should be written down before the last run.
- Keep, permanently: the ledger and its git history, the time-stamp proofs (upgraded to
  complete Bitcoin attestations while the calendars still hold them), the salts, manifests,
  forecast and status files, pinned configs and lockfiles, and the pre-registration copy. These
  are small (well under 1 MB per origin). The data snapshots are what make a byte-for-byte rerun
  possible; without them the commitments still prove what was forecast and when.
- A final full backup, a restore test, and the password kept as long as the archive matters.

## Proposal: scheduling (plan step 8; not enabled)

Requirement: one run on each origin day, at a fixed time, with an alert on failure, and no run
that silently does not happen.

| Option | How | For | Against |
|---|---|---|---|
| A. Windows Task Scheduler on this machine | A task on the 25th to 28th at 18:00 that runs `ffcast registry-run` only if today is the origin day or the origin was missed, then the backup, then pushes the ledger | Models, weights, environments and the private store are already here; nothing private leaves the machine; no cost | The machine must be on and awake; memory pressure has stopped jobs here before (one origin needs far less than the backtest did); a failure is only seen if the alert works |
| B. Scheduled workflow in a private repository (GitHub Actions) | Monthly cron; the runner downloads data and weights, runs, and stores the private files as an encrypted artifact or pushes them to private storage | Independent of this machine; the run time is recorded by a third party | The private forecasts and salts would live on a third-party service, against "forecasts are private" unless encrypted with a key held in the service's secrets; 1.3 GB of weights and six environments per run; Statistics Canada blocked scripted access from a GitHub runner on 2026-11-18 (36 attempts, all refused) and the fix reported on 2026-11-19 has not been tested from there; cron on hosted runners can be delayed |
| C. A plus a monthly reminder | Option A, and a calendar reminder for the owner on the origin day to look at the tracker | Covers the main weakness of A at no cost | Relies on the owner once a month |

Recommendation: **C**. The run is light (one origin), everything it needs is on this machine,
and the late-run rule turns a missed evening into a recorded late run instead of a gap.

Failure handling, for any option:

- The job writes a one-line result (ok, late by n days, failed with the reason) to a log and
  updates the tracker artifact; on failure it also raises a Windows notification. An e-mail alert
  is possible but needs an account the owner chooses.
- A run that fails before sealing leaves no ledger line and can simply be repeated the same day.
  The order of the last writes is: sealed files and manifest, then the ledger line, then the
  time stamp (which needs the network once real stamping is on). A run interrupted between them
  is finished by repeating `registry-run` for that origin: it finds the sealed manifest, appends
  the missing line or requests the missing stamp, and changes no sealed file (tested).
- Late rule: as in `PREREGISTRATION.md`, section 2. The job retries on the following days of the
  same month; each attempt after the origin day is a late run and says so in its manifest.
- Pushing the ledger: one commit per origin containing only `ledger/ledger.jsonl`. Whether the
  job pushes by itself or the owner pushes is the owner's choice at Gate 5.

## Decided on 2026-11-19 and built (not switched on)

The owner chose option C, the ledger in this repository with its own workflow, and asked for a
fallback because scheduled GitHub workflows in their other repositories sometimes start late or
never. Division of labour:

- **The run is local.** `scripts/registry_job.ps1`, started daily at 18:00 by Windows Task
  Scheduler (registration command in the script's header; "start when available" catches up
  after the machine was off). It asks `ffcast registry-status` whether the current origin is
  done; if not, it runs, verifies, backs up (once `scripts/registry_backup.ps1` exists) and
  publishes the ledger. Because it starts every day, a failed or missed evening is retried the
  next day as a late run, with no separate retry logic (since Amendment 2 it also repeats every
  45 minutes through the evening, with an end-of-day cut-off: see the section after this one).
  It commits and pushes
  `ledger/ledger.jsonl` only, and refuses to push if any other local commit is ahead of the
  remote, so it can never publish the owner's unpushed work. Tried once with the registry off:
  it logged "nothing due" and changed nothing.
- **GitHub only checks.** `.github/workflows/ledger.yml` never forecasts and never sees private
  data. On every push that touches the ledger it runs `scripts/check_ledger.py` (standard
  library only): the hash chain holds and the file only grew. On a schedule (27th to 3rd, 14:00
  UTC) it also requires a line for every origin that is due, and on failure opens an issue,
  which GitHub mails to the owner.
- **No single alarm is trusted.** (1) The local job retries daily and its failures show in Task
  Scheduler's last result and in `registry/job.log`. (2) The scheduled workflow is tried on up
  to eight days per month, so one skipped or delayed start does not silence it. (3) The owner's
  calendar reminder on the origin day. (4) The time stamp of each line does not depend on
  GitHub at all, so a delayed push does not weaken the proof of date.
- Remaining single point of failure: this machine. If it is unavailable for a whole month, that
  origin is missing from the record and the ledger shows it.

## Evening retries, end-of-day cut-off and worker failures (Amendment 2, items 2.1 and 2.2)

Applies from the 2026-12-25 run (Amendment 2, item 2.5). Where this section differs from the
2026-11-19 description above, this section governs.

- **Calendar day.** Origin eligibility (`registry-status`, `registry-run`), the raw-store folder
  date of the snapshot and same-day reuse of downloaded files all use one `America/Toronto`
  calendar day (`run_date`), resolved once per run (`core.toronto_today()`), whatever the
  machine's clock zone and whatever the UTC date (which turns over at 19:00 or 20:00 Toronto
  time).
- **Intra-evening retries.** The scheduled task starts at 18:00 `America/Toronto` and repeats
  every 45 minutes for 5 hours 30 minutes: attempts at 18:00, 18:45, 19:30, 20:15, 21:00, 21:45,
  22:30 and 23:15 (registration command in the header of `scripts/registry_job.ps1`;
  `-MultipleInstances IgnoreNew`). The job also holds `registry\job.lock` while it works; a
  start that finds the lock held logs `SKIPPED` and exits 0. Once an origin is sealed, later
  attempts log "nothing due". A failed attempt seals nothing; the next one reuses the valid files
  already downloaded that `America/Toronto` day.
- **Cut-off time: 23:15 `America/Toronto`.** This is the cut-off time of the final scheduled
  attempt cited by Amendment 2, item 2.1.3. Every scheduled attempt runs
  `ffcast registry-run <origin> --incomplete-after 23:15 --min-required-share 0.5`, and
  `registry_run` reads the `America/Toronto` clock *when the snapshot stage finishes*, not when
  the attempt started:
  - finished before 23:15 on the run day: only a complete snapshot (every required download
    succeeded) is sealed; otherwise nothing is sealed and the next start retries;
  - finished at or after 23:15 on the run day (or after midnight, on a later day): §4's
    incomplete-snapshot rule is applied (failed required downloads listed in `manifest.json`,
    the affected targets skipped) only if at least half of the snapshot's distinct required
    downloads succeeded, i.e. `ok / (ok + failed) >= 0.5` (55 of 60 seals; 10 of 60, or 0 of 0,
    does not).

  So an attempt that started at 22:30 and is still downloading when the 23:15 start is skipped
  (lock held) applies the end-of-day rule itself if it finishes at, say, 23:25. If fewer than
  half succeeded (for example during a host network outage), nothing is sealed and the job
  retries the next day as a late run under §2, with the same rule at that day's cut-off, until
  the next origin overtakes it. Diagnostic downloads (item 2.1.1) never block sealing; their
  failures are recorded in the manifest's `snapshot.diagnostic_failures`, beside
  `required_downloads_ok` and `required_downloads_failed`. The owner may still run
  `--accept-incomplete` by hand at any time, without the 50% condition.
- **Each attempt rebuilds the snapshot's tables.** `take_snapshot` deletes
  `snapshot/normalised` at the start of every attempt, so a normalised table written by an
  earlier attempt (possibly on an earlier day) can never stand in for a source that failed in
  this one. `snapshot/raw` is kept: valid files from the same `America/Toronto` day are reused
  from it, and `.error` and `.quarantine` files stay there as the record of what was received
  (they are part of the snapshot digest). Each HTTP GET attempt in a registry snapshot is capped
  at 120 seconds (`SNAPSHOT_MAX_TIMEOUT`), so even a complete hang of all OECD endpoints (~3.8 h)
  finishes inside the task's 8-hour execution limit.
- **Worker-level failures (item 2.2).** If, in either information set (`realtime` or `live`), an
  active foundation model's worker does not complete (`status != "ok"`: memory pre-flight
  refusal, crash, timeout) or returns an execution error for every task sent to it, the run
  fails and nothing is sealed, also at the 23:15 attempt and also with `--accept-incomplete`; the
  next scheduled attempt (or day) retries, as a late run once past the origin day. Not failures:
  a model with no tasks in an information set because every target was skipped (no worker is
  started), and forecasts the worker returned that §5's numerical-validity guard then rejects
  (stored as `error` rows even if every forecast trips it). If a persistent environment failure
  blocks a worker across retries, the owner may seal by hand with
  `ffcast registry-run <origin> --allow-worker-failure` (combinable with `--accept-incomplete`);
  the manifest then carries `worker_override: {"allowed": true, "failures": [...]}`. The job
  never passes this flag.
- **Early warning.** `registry-status` reports `tree_dirty`; when nothing is due and the working
  tree is dirty, the job logs a WARNING, because a live run on the origin day would be refused
  until the tree is clean.
- **Publishing the ledger.** Local changes are compared with `origin/main...HEAD` (three dots:
  the local commits only). If `origin/main` has moved on and the only local commits touch
  `ledger/ledger.jsonl`, the job rebases them onto `origin/main` after sealing (never before a
  run), and only on a clean tree; a failed rebase is aborted, logged, and the commit stays local
  for the owner.
- **`statcan_manual` is intentionally inactive in live snapshots.** In `configs/default.yaml` it
  is only the `fallback` of the `statcan_wds` `latest` source of Statistics Canada table
  `18100256` (core CPI): an owner-supplied, hash-registered browser download of the full table
  under `data/raw/statcan-manual/<day>/` (2026-11-18). A registry snapshot's raw store is
  `<origin>/snapshot/raw`, which has no `statcan-manual` folder, so if the scripted `statcan_wds`
  download fails the fallback finds nothing and the gap is recorded in the snapshot's `problems`
  (and the failed download handled as above). This is deliberate: copying the older static zip
  into a snapshot would put data dated before `run_date` into the `live` information set as if
  it had been fetched at the run (§3), make the snapshot something other than the public data
  downloaded at the run (§4), and silently substitute one source for another (Rule 5 of
  `STARTUP_PROMPT.md`). `data/raw/statcan-manual` is used by the backtest data only.

## Live outturns and scoring (Bucket 2)

Two modules implement §8 and §9 as clarified by Amendment 2, items 2.3 and 2.4:

- **`ffcast.registry.outturns`** (`build_registry_outturns(paths, cfg)`) builds the outturn
  frames from the sealed registry snapshots: `live` first releases from the first snapshot of
  the national series that contains the period (never the initial snapshot itself, whose
  observations predate the first forecast), revised values from the snapshot 12 scheduled
  origins later (item 2.4.1). It also builds the cumulative outturns of the levels variant. By
  its interface contract it computes no forecast error and never reads forecast values
  (`value`, `mean`).
- **`ffcast.registry.scoring`** scores the record. Its command is `ffcast registry-score [--root
  R --ledger L --out DIR --backtest-scores CSV]`. By default it writes to
  `<root>/scoring/<last_origin>/`, named after the latest sealed origin, so each scoring keeps
  its own folder (§9: every scoring is reported). It refuses to write into an existing non-empty
  folder, whether that is the default or `--out`. On the default registry it reads
  `data/backtest/tables/scores.csv` for the Q5 comparison if that file exists. A path given with
  `--backtest-scores` must exist, or the run is refused. Either way, the backtest file is
  checked only after the 12-origin gate has passed. Whether the comparison was included, and
  from which file, is recorded in the result (`backtest_comparison`) and in the output's
  `README.md`. There is no `--force`.

### The gate cannot be bypassed

`score_registry` runs these steps in order and stops at the first that fails:

1. `core.verify(paths)` must report no problem. Otherwise `ScoringRefusedError("registry
   verification failed: ...")` is raised.
2. `check_scoring_gate` counts origins for each monthly target under item 2.4.5. An origin
   counts when four conditions hold:
   - the run was on time (`manifest["late"]` is false);
   - the target was not `skipped` in `live` mode;
   - the AR (`univariate`) has status `ok` and a finite horizon-1 `live` `q0.5`;
   - that forecast's target period has a finite `live` first release.

   The threshold is `registry.first_scoring_min_origins` (12) for **every** monthly target
   (CA and EA `cpi`, `cpi_core`, `unemp`, `retail`). The code applies a floor of 12, so a
   configuration value can raise the threshold but never lower it below §9's 12. The 12 origins may differ from one target
   to another. The gate only checks that values exist; it computes no forecast error.

Below the threshold the command raises `ScoringRefusedError` and exits with code 2. At that
point no forecast has been compared with an outturn and nothing has been written, so the output
folder is not even created. Before writing anything, scoring also checks that the outturn join
matched every first release the gate counted. A key mismatch, for example in `series_id`,
therefore stops the run instead of producing short tables. The same holds for the levels
variant: every level forecast row must match a cumulative outturn on `(origin, econ, target,
input_mode, series_id, last_period, target_period)`. Otherwise the run raises and names up to
three unmatched rows.

After the gate, and still before anything is read or written, the run is refused if the
output folder already holds files, or if an explicitly requested backtest scores file is
missing.

§9 allows scoring at most once every 12 origins. The code does not enforce this; it is the
owner's procedure, and every scoring is reported.

### Rules applied

- **Point forecast is `q0.5`** for every model, benchmark and combination (item 2.3). The
  stored `mean` is never used. `combo_fm` is formed at scoring as the equal-weight mean of its
  five members' quantiles, only where all five exist.
- **No exclusion window and no weights-date split.** §9 excludes no period of the live record,
  and under §6 every origin postdates every model's weights.
- **Late runs (§2).** The main tables include every `realtime` origin, late ones included, and
  only on-time `live` origins. Late `live` forecasts are scored separately in
  `scores_live_late.csv`, and their origins are listed in `late_live_origins.csv` with
  `days_late`.
- **First releases.** A `realtime` first release flagged late by the outturn builder is excluded
  as in the backtest (§8). These exclusions are counted per `realtime` series in
  `late_first_releases.csv` (`n_first_releases`, `n_late_excluded`, `late_periods`), and the
  total appears in the README. `live` first releases take no lateness exclusion (item 2.4.2).
  Every `live` first-release row carries `first_release_note`: a first release can already include a
  revision made in the same month (§8).
- **Levels variant.** `(last_period, last_level)` is matched by `(origin, econ, target,
  input_mode)` (item 2.4.3). A non-positive level ratio on a log-difference target gives NaN,
  with no warning.
- **Quarterly targets.** Every row of `scores`, `pit`, `mcs` and `cumulative_levels` carries
  `n_target_periods` (distinct target periods) beside `n`, and an `overlap_caveat` for
  quarterly targets (item 2.4.4). The caveat also says that the standard errors allow for the
  overlap with $3h-1$ Bartlett lags or $3h$-origin blocks but stay noisy with few distinct quarters. The DM and MCS
  formulas are those of `ffcast.eval.scoring`, unchanged.
- **MCS sample size.** The moving-block bootstrap uses the pre-registered block length
  $\max(2, h)$, which needs at least that many common origins. A cell gets an MCS only with at
  least $\max(8, h)$ common origins, so horizon 12 needs 12. Below that the cell has no MCS
  row, and the block is never shortened.

### Output tables

`scores`, `pit`, `mcs`, `cumulative_levels`, `q5_per_target`, `q5_pooled`, `scores_live_late`,
`late_live_origins` and `late_first_releases`, written as CSV. The folder also holds `outturns.parquet`,
`cumulative_outturns.parquet` and a `README.md`.

### Sampling error of relative RMSFE

Let $e_{m,o}$ and $e_{a,o}$ be the model's and the AR's errors at origin $o$, over the $n$
origins the two share. Define $u_m = e_m^2$ and $u_a = e_a^2$, and write $\mu_m$ and $\mu_a$ for
their means. The relative RMSFE is

$$r = \sqrt{\mu_m/\mu_a}, \qquad g = \left(\tfrac{r}{2\mu_m},\ -\tfrac{r}{2\mu_a}\right),$$

and its delta-method standard error is

$$\mathrm{se}(r) = \sqrt{g^\top S g / n}.$$

$S$ is the $2\times2$ long-run covariance of the centred $(u_m, u_a)$, with Bartlett
weights:

$$S = \Gamma_0 + \sum_{k=1}^{\min(b-1,\,n-1)} \left(1 - \tfrac{k}{b}\right)(\Gamma_k + \Gamma_k^\top),
\qquad b = h \text{ (monthly targets)}, \quad b = 3h \text{ (quarterly targets)}.$$

For monthly targets this is `dm_hln`'s kernel ($h-1$ lags): consecutive monthly origins share
$h-1$ periods of an $h$-step error. For quarterly targets, origins one month apart can target
the same quarter, so an $h$-quarter error overlaps for up to $3h-1$ consecutive origins. The
result is reported as `se_rel_rmsfe` on every relative RMSFE.

Plugged in with $\mu_m = 1.44$ and $\mu_a = 1$, so $r = 1.2$ and $g = (0.417, -0.6)$, for
independent normal errors ($b = 1$): $g^\top S g = 1.44$, giving $\mathrm{se} \approx 0.35$ at
$n = 12$ and $0.25$ at $n = 24$. Positively autocorrelated squared errors add positive
$\Gamma_k$ terms, which raises the standard error.

### Q5 comparison (§9)

The comparison uses stationary variants and first-release outturns, with relative RMSFE to the
AR of the same mode.

- **`q5_per_target`** puts `live` and `realtime` side by side: `rel_rmsfe_*`,
  `se_rel_rmsfe_*`, `n_*` and `n_target_periods_*`. It also gives
  `info_set_diff = rel_rmsfe_live - rel_rmsfe_realtime`. When backtest scores are passed in, it
  adds `backtest_rel_rmsfe` (realtime mode, `full` sample, `primary` window, `all` split),
  `live_minus_backtest` and `realtime_minus_backtest` (and the `ex_covid` equivalents when
  present).
- **`q5_pooled`** pools across targets after standardising each target by its AR RMSFE:

  $$\mathrm{rel}_t^2 = \frac{\sum_o e_{m,o,t}^2}{\sum_o e_{a,o,t}^2}, \qquad
  \text{pooled} = \sqrt{\tfrac{1}{K}\textstyle\sum_t \mathrm{rel}_t^2}.$$

  Each of the $K$ targets has equal weight. The pools are `M_h1`, `M_h3`, `M_h6`, `M_h12`,
  `Q_h1`, `Q_h2`, `Q_h4` and `all_h1`. When backtest scores are passed in, it also adds
  `backtest_pooled_rel_rmsfe` and `pooled_minus_backtest` (plus `ex_covid` equivalents when
  present) over the same target set. Each row also reports `min_n_origins` and
  `max_n_origins`, and the distinct target periods across its targets
  (`min_n_target_periods`, `max_n_target_periods`; item 2.4.4).

  `se_pooled_rel_rmsfe` is an overlapping delete-$b$ block jackknife over the pool's
  $n$ sorted origins. The block length is $b = h$ for monthly pools and $b = 3h$ for pools
  containing quarterly targets (`Q_h*` and `all_h1`). There are $K_b = n - b + 1$ replicates;
  replicate $j$ deletes origins $j, \dots, j+b-1$ from every target and recomputes the pooled
  statistic $\hat\theta_{(j)}$. Then

  $$\mathrm{se} = \sqrt{\frac{n-b}{b\,K_b} \sum_{j=1}^{K_b} \left(\hat\theta_{(j)} - \bar\theta\right)^2}.$$

  Deleting whole origins keeps the correlation between targets within an origin. Deleting
  blocks keeps the overlap of multi-step errors across neighbouring origins. At $b = 1$ the
  formula is exactly the delete-one jackknife, $\frac{n-1}{n}\sum(\cdot)^2$. With fewer than
  two blocks ($n < 2b$, for example $n = 5$ at quarterly $h = 1$) it is NaN. It uses no random
  numbers.

## Not built

- Upgrading pending time-stamp proofs to complete Bitcoin attestations and verifying those
  (possible at any later date with public tools; the pending proofs are what must be kept).
- (Backup: built and tested on 2026-11-19, see below.)
- Registering the scheduled task: the owner's step after HUMAN GATE 5.
