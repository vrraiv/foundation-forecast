# Amendments to the pre-registration

`PREREGISTRATION.md` (ledger line 0, SHA-256
`68479cfc1edd7792bf341e21428ba64b85a122c6c6e37755147c9cf677066075`) is never edited. Each
amendment below is dated and justified. It applies from the first run whose manifest carries the
hash of this file, unless it says otherwise. Forecasts already made are never recomputed or
replaced.

## Amendment 1 (2026-11-26): live forecasts are disclosed; the project computes no live score early

**Applies from:** the 2026-12-25 run. Item 1.4 also covers the run already sealed for 2026-11-25.

**Reason.** The owner's position on disclosure changed after the freeze: direct model outputs
may now be public, ahead of the outturns. The change has nothing to do with any forecast value,
score or outturn. No live forecast has been scored. On the date of this amendment no horizon-1
outturn exists for the one sealed origin, so none could have been. Disclosing forecasts before
their outturns also makes the record stronger: anyone can see the forecast before the outcome is
known, as well as check it against a hash that was public first.

**1.1 Replaces the last two sentences of the "Publicly" paragraph of §7.** Old text: "No forecast
value, score or data value is public, and the salt prevents confirming a guessed forecast file
from its hash." New text:

> After each run's ledger line has been appended and time-stamped, the following are published
> as soon as practicable, as assets of a GitHub release of the public repository tagged
> `registry-<origin>`, byte-identical to the sealed files: `manifest.json`, `salt.hex`,
> `forecasts.parquet`, `status.parquet`, and the time-stamp proof (the time-stamped file and its
> OpenTimestamps proof). They are published with a plain-text export of the forecasts (CSV)
> derived from `forecasts.parquet`; the parquet file is the record and the CSV is a convenience
> copy. With these files anyone can recompute the manifest hash, check it against the ledger line,
> and check the salted commitments against the published forecast and status files. Data
> snapshots stay private; a data value appears in public only where it is a field of a published
> file (see 1.3). Scores are public only under §9 as amended.

**1.2 Replaces the first bullet of §9.** Old text: "...Until then no score, error or ranking is
computed from the live forecasts, by anyone, for any purpose; the forecast files are opened only
by `registry-verify`." New text:

> **No scoring by the project before the record is long enough.** The live record is first scored
> when at least 12 monthly origins have first-release outturns at horizon 1 for every monthly
> target. Until then the project (the owner, the code in this repository, and anyone working on
> it at the owner's request) computes, reports and displays no score, error or ranking from the
> live forecasts, and the public site shows forecasts and outturns but no error, score or
> ranking. The forecast files may be read in order to publish and display them. Once forecasts
> are public, third parties can compute errors themselves; the project neither prevents this nor
> cites, reports or reacts to such computations before its own first scoring.

**1.3 Fields of the status file.** `status.parquet` contains, per series, `last_period`,
`last_level` and `n_history`: the date and value of the last observation in the information set.
These are values from public national sources, already public at the origin, and they are
published with the status file.

**1.4 Origins sealed before this amendment.** The 2026-11-25 run was sealed with
`amendments_sha256: null`. Disclosure changes no sealed file and no forecast, so it does not
affect that run's design. Its files are published under 1.1 once this amendment is committed to
the public repository.

**1.5 Unchanged.** Every other section, including the scoring statistics, the outturn
definitions, the 12-origin threshold, its repetition rule and the no-exclusion rule, stands as
written.

## Amendment 2 (2026-12-06): operational sealing rules and live scoring clarifications

**Applies from:** the 2026-12-25 run for items 2.1 and 2.2; the whole live record, including the
run already sealed for 2026-11-25, for items 2.3 and 2.4.

**Reason.** A code and governance review on 2026-12-06 (while only the 2026-11-25 origin is in the
ledger) identified operational edge cases in unattended origin-day runs and ambiguities between
sections 5, 8 and 9 of `PREREGISTRATION.md` and the backtest scoring code. Neither `data/` nor
`registry/` was opened during the review. The project has computed no error, score or ranking, has
not compared any live forecast with an outturn, and has not downloaded data for that purpose.
Statistical offices have published data since 2026-11-25; none of it has been used. Recording
these rules now settles the operational behaviour ahead of the 2026-12-25 run and fixes the
outturn and scoring definitions before any second registry snapshot is taken.

**2.1 Qualifies the first sentence of, and supplements, the last paragraph of §4 (required versus
diagnostic downloads, unparseable responses and end-of-day sealing).**

1. **Required versus diagnostic downloads.** A *required download* is a distinct raw file
   requested for a configured vintage source (primary or fallback), pseudo-vintage base, national
   series or conditioning series, counted once however many series are built from it. It has
   succeeded when it is stored with HTTP 200 and parses to at least one finite observation (and a
   non-empty normalised table where normalised directly). Auxiliary fetches whose bytes enter no
   target or conditioning series—the Statistics Canada `36-10-0431` full-table zip probe (and its
   link lookup), the static ECB `RTD_BULK` archive zips, and entries in `cross_check_oecd` or
   `cross_check_rtd_keys` that are not also a source of a target or conditioning series—are
   *diagnostic downloads*; their failure is recorded in the snapshot's `problems` list and does
   not mark the snapshot incomplete or block sealing.
2. **Unparseable or empty responses.** An HTTP 200 response whose body fails source parsing or
   yields zero observations is quarantined (renamed and kept on disk, not deleted and not reused
   on same-day retries) and treated as a failed download of its class: a quarantined required
   download marks the snapshot incomplete until a retry succeeds, whereas a quarantined diagnostic
   download stays diagnostic and is recorded in `problems` only.
3. **Calendar day, intra-day retries and end-of-day sealing.** Origin eligibility, raw-store
   folder dating and same-day file reuse all use the `America/Toronto` calendar day (`run_date`).
   On the origin day the scheduled job may retry a failed run across the evening, reusing valid
   files already fetched on that `America/Toronto` date. When an attempt's snapshot stage
   completes at or after the end-of-day cut-off time recorded in `docs/registry.md` (including an
   attempt started earlier that evening that finishes after the cut-off), §4's incomplete-snapshot
   rule (`--accept-incomplete`) is applied automatically only if at least half of the snapshot's
   required downloads have succeeded on that `America/Toronto` date. If fewer
   than half succeeded (for example during a host network outage), nothing is sealed that night
   and the job retries on subsequent `America/Toronto` days as a late run under §2, applying the
   same >=50% rule at the final scheduled attempt of each subsequent day before the origin is
   overtaken. The owner may also invoke `--accept-incomplete` manually, with the failed required
   downloads listed in `manifest.json` as in §4.

**2.2 Supplements §2, §4 and §5 (foundation-model worker failures versus single-task errors).**
In each information set (`realtime`, `live`), if an active foundation-model worker process fails
to complete (`status != "ok"`, for example on host memory preflight refusal, crash or timeout), or
returns an execution error (distinct from §5's numerical-validity guard) for every task sent to it
in that information set, nothing is sealed and the run fails so that it can be retried. A model
with no tasks in an information set because every target was skipped starts no worker and is not a
failure; forecasts rejected by §5's numerical-validity guard are stored as `error` rows as in §5
and do not count as worker-level failures even if every forecast trips the guard. Unlike an
unavailable external source under §4, a worker-level failure is never sealed automatically at the
end of a day: if retries carry the run past the origin day (`America/Toronto`), the run becomes
late under §2—preserving all five foundation models and `combo_fm` in the main `realtime` tables,
while excluding that origin's `live` forecasts (for every model and benchmark) from the main
`live` tables as §2 specifies. If a persistent environment failure blocks a worker across retries,
the owner may seal the run manually with an explicit worker-override flag recorded in
`manifest.json` rather than losing the whole origin when the next origin overtakes it.

**2.3 Clarifies §5 and §9 (point forecast for accuracy statistics).** Section 5 states that "the
median is the point forecast where a model reports no mean", while §9 specifies "the backtest's
set and code". Where §5 can be read otherwise, this item governs: as in `src/ffcast/eval/scoring.py`
and every published backtest accuracy table, all point-forecast statistics of §9 (RMSFE, MAE, bias
defined as the mean of outturn minus `q0.5`, relative RMSFE and MAE to the AR, Diebold-Mariano,
the 90% model confidence set on squared errors, and the cumulative `h`-step point errors of the
secondary `levels` variant) use the median (`q0.5`) for every foundation model, benchmark and
combination (where a combination's `q0.5` is the equal-weight mean of its members' `q0.5` values),
so that the live statistics are computed by the exact formulas of the backtest accuracy tables.
Reported `mean` values remain stored in `forecasts.parquet`; the backtest's fixed-event
regressions are not among §9's live statistics and are unaffected.

**2.4 Clarifies §8 and §9 (live outturn construction and quarterly horizon reporting).**

1. **Revised `live` outturns ("12 origins later", §8).** Snapshots are indexed by their scheduled
   `origin` (not `run_date`), and scheduled monthly origins (§2) are counted whether or not a run
   was sealed at an intermediate origin. In `live` mode, outturns are computed from the national
   series of §4 as downloaded in each snapshot (not §3's vintage-joined history), with §8's
   one-decimal rounding of unemployment rates applied inside each snapshot before differencing.
   Because step 1 at any origin lies strictly after the last observation in that origin's
   information set (§3), no scored `live` target period can first appear in the `2026-11-25`
   snapshot. For any period that first appears in the national series at a scheduled origin (for
   example `2026-12-25`), "the snapshot taken 12 origins later" is the sealed snapshot for the
   twelfth scheduled monthly origin after it (for `2026-12-25`, `2027-12-27`). If that twelfth
   scheduled origin was missed, or its snapshot lacks that period in the national series under §4
   and 2.1, the revised outturn is read from the first sealed snapshot after it that contains that
   period in the national series (with the contributing snapshot origin recorded alongside), and
   remains missing until such a snapshot exists.
2. **No first-release lateness exclusion in `live` mode (§8, §9).** The first-release lateness
   filter of §8 (`median first-release lag plus the source's staleness limit`) concerns late data
   releases (not late runs under §2) and applies to `realtime` mode only, as stated in §8;
   `live`-mode first releases take no staleness exclusion, consistent with §9's rule that no
   period of the live record is excluded after the fact.
3. **Cumulative levels outturns by input mode (§5, §8).** For the secondary `levels` variant,
   cumulative `h`-step outturns match the base observation (`last_period`, `last_level`) by
   `(origin, economy, target, input_mode)`, since `realtime` and `live` can have different last
   observed periods at the same origin (§3).
4. **Quarterly Diebold-Mariano and MCS reporting (§9).** The pre-registered Diebold-Mariano
   (`h - 1` Bartlett lags with the Harvey-Leybourne-Newbold correction) and 90% MCS (`max(2, h)`
   moving-block length) formulas of `scoring.py` are kept unchanged in both information sets;
   because up to three consecutive monthly origins target the same calendar quarter, tables of the
   live record for quarterly targets report the number of distinct target quarters beside `n`,
   with the note that origins sharing a target quarter are not independent, so the Diebold-Mariano
   p-values and model-confidence-set membership overstate the evidence.
5. **Counting toward §9's threshold.** An origin counts for a monthly target if its run was on
   time (§2), the target was not skipped in `live` mode, the AR benchmark has a horizon-1 `live`
   forecast for it, and that forecast's target period has a `live` first-release outturn. The
   threshold is reached when every monthly target has at least 12 such origins, which need not be
   the same 12 for each target. The 2026-11-25 origin is counted on the same terms.

**2.5 Origins covered and manifest hashes.** Items 2.1 and 2.2 govern snapshot taking, worker
execution and sealing, and apply from the 2026-12-25 run provided the implementing code is
committed before that run, and otherwise from the first run whose `code_commit` contains it.
Items 2.3 and 2.4 clarify outturn construction and scoring once §9's 12-origin threshold is
reached; they alter no sealed file and no forecast, and apply to the whole live record, including
2026-11-25. The 2026-11-25 manifest carries `amendments_sha256: null`; because items 2.3 and 2.4
change no sealed file, that manifest and its ledger line stand unchanged, while the 2026-12-25
manifest will carry the SHA-256 of `PREREGISTRATION_AMENDMENTS.md` containing Amendments 1 and 2
together.

**2.6 Unchanged.** Every other provision of `PREREGISTRATION.md` and Amendment 1—including the
frozen `design_hash`, model weights and pins, target definitions, the 12-origin threshold
(counted as in 2.4.5), and the rule that the project computes, reports and displays no live score,
error or ranking before that threshold—stands as written.
