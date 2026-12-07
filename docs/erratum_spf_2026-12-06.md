# Erratum to backtest section 7 (2026-12-06): ECB SPF fixed-event regressions (`RGDP` and `UNEM`)

Applies to section 7 (`## 7. Q4: ECB SPF respondents and matched model runs`) of
`docs/results_backtest_2026-11-18.md` and `docs/results_backtest_2026-11-19.md`. Those two
files and `data/backtest/tables/SUMMARY.md` (SHA-256
`51f62eb0ab6909d271ae62e92c7077e4b6949ee49a930465ef3e1380a5e166a5`) are kept unchanged as the historical
Gate 4 and 19 November records; the corrected table was written separately to
`data/backtest/tables/bias_spf_fixed_event_2026-12-06.csv` from the existing stored SPF
forecasts and outturns (`data/backtest/spf/{spf_microdata,model_points,outturns_spf}.parquet`),
with no model or benchmark rerun.

## Cause and fix (`docs/backtest.md`, Deviation 8c)

1. **Duplicate join across primary and fallback vintage sources.** `spf_outturns` emits one
   row per `(variable, target, series_id)`. Where the primary ECB real-time database series
   exceeded the staleness limit at a survey cutoff, the run switched to the OECD fallback
   series (`2022Q3` for `RGDP`, `2024Q3`–`2025Q3` for `UNEM`; primary ECB RTD in the
   remaining 44 and 40 rounds),
   producing two outturn rows for 7 `(variable, target)` calendar-year
   pairs (`RGDP` 2022, 2023, 2024, `UNEM` 2024, 2025, 2026, 2027, of which `RGDP` 2022–2024 and `UNEM` 2024–2025 have realised outturns). `spf_regressions`
   merged both the survey microdata and the model forecasts on `(variable, target)` without
   `series_id`, duplicating every round for those target years, inflating `n` (and `n_ids`
   by 1 on `RGDP` and `UNEM` where a single-round respondent gained a duplicate copy), and
   inserting zero-revision transitions between duplicate copies of the same round.
2. **Per-row outturn lookup.** `fixed_event_rows` previously read `g[outturn_col].iloc[0]` for
   every round of a target year (the `spf.py` counterpart of `docs/backtest.md` Deviation 6b).
3. **Rule applied in the fix (committed in `452ccd5` before computing this table).** Each model
   row matches the outturn of its own `(variable, target, series_id)`, `fixed_event_rows` uses
   each round's own outturn on deduplicated rounds, and survey rows (`spf_individual_fe`,
   `spf_consensus`) use a single outturn per `(variable, target)` taken from the primary ECB
   RTD vintage source where finite and the OECD fallback otherwise.
   For every scored calendar-year target of `RGDP` and `UNEM`, the primary ECB RTD source had finite `first_release` and `revised_12m` outturns, so no survey target needed the fallback or mixed sources between outturn definitions.
4. **Control check and scope.** `CORE` and `HICP` never switched vintage sources; every
   `CORE` and `HICP` row below equals the published 18 and 19 November tables identically
   (`max |diff| < 1e-12` across `beta`, `se_hac` and `t`, and identical `n` and `n_ids`).
   Following `docs/backtest.md` Deviation 7, only the five active foundation models, the
   benchmarks, the two combinations and the two survey rows are included here; the retired
   `model:timesfm3` rows for `RGDP` and `UNEM` in `docs/results_backtest_2026-11-19.md` carry
   the same duplicate-join inflation (`n = 140` and `130`) and are not republished here. As
   noted in
   `docs/backtest.md` Deviation 8b, the one-dimensional Bartlett HAC standard errors (`lag = 3`)
   do not cluster by survey round across respondents or target years.

## Corrected `RGDP` and `UNEM` rows (with published values alongside)

| who | variable | outturn | n | n (pub.) | n_ids | n_ids (pub.) | beta | beta (pub.) | se_hac | se_hac (pub.) | t | t (pub.) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| model:ar | RGDP | first_release | 106 | 140 | 1 | 1 | -0.538 | -0.537 | 0.230 | 0.229 | -2.338 | -2.345 |
| model:bvar | RGDP | first_release | 103 | 136 | 1 | 1 | -0.228 | -0.227 | 0.164 | 0.165 | -1.389 | -1.374 |
| model:chronos2 | RGDP | first_release | 106 | 140 | 1 | 1 | -0.506 | -0.506 | 0.148 | 0.153 | -3.423 | -3.297 |
| model:combo_bench | RGDP | first_release | 103 | 136 | 1 | 1 | -0.044 | -0.044 | 0.158 | 0.159 | -0.281 | -0.280 |
| model:combo_fm | RGDP | first_release | 106 | 140 | 1 | 1 | -0.489 | -0.490 | 0.107 | 0.109 | -4.556 | -4.505 |
| model:dfm | RGDP | first_release | 106 | 140 | 1 | 1 | -0.350 | -0.346 | 0.107 | 0.108 | -3.280 | -3.190 |
| model:moirai2 | RGDP | first_release | 106 | 140 | 1 | 1 | -0.489 | -0.489 | 0.131 | 0.132 | -3.737 | -3.706 |
| model:naive | RGDP | first_release | 106 | 140 | 1 | 1 | -0.341 | -0.336 | 0.144 | 0.144 | -2.362 | -2.335 |
| model:timesfm25 | RGDP | first_release | 106 | 140 | 1 | 1 | -0.436 | -0.438 | 0.077 | 0.081 | -5.649 | -5.408 |
| model:tirex | RGDP | first_release | 106 | 140 | 1 | 1 | -0.508 | -0.508 | 0.112 | 0.112 | -4.538 | -4.525 |
| model:tirex2 | RGDP | first_release | 106 | 140 | 1 | 1 | -0.450 | -0.449 | 0.130 | 0.131 | -3.466 | -3.436 |
| spf_consensus | RGDP | first_release | 109 | 145 | 1 | 1 | 0.098 | 0.100 | 0.096 | 0.094 | 1.021 | 1.066 |
| spf_individual_fe | RGDP | first_release | 5518 | 7474 | 86 | 87 | -0.134 | -0.132 | 0.021 | 0.021 | -6.463 | -6.229 |
| model:ar | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.542 | -0.542 | 0.231 | 0.230 | -2.345 | -2.351 |
| model:bvar | RGDP | revised_12m | 103 | 136 | 1 | 1 | -0.240 | -0.239 | 0.162 | 0.163 | -1.482 | -1.469 |
| model:chronos2 | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.507 | -0.507 | 0.148 | 0.153 | -3.425 | -3.301 |
| model:combo_bench | RGDP | revised_12m | 103 | 136 | 1 | 1 | -0.062 | -0.063 | 0.157 | 0.158 | -0.398 | -0.397 |
| model:combo_fm | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.492 | -0.492 | 0.108 | 0.109 | -4.547 | -4.494 |
| model:dfm | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.363 | -0.359 | 0.107 | 0.108 | -3.398 | -3.330 |
| model:moirai2 | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.492 | -0.493 | 0.132 | 0.133 | -3.733 | -3.700 |
| model:naive | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.359 | -0.355 | 0.145 | 0.144 | -2.486 | -2.466 |
| model:timesfm25 | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.437 | -0.438 | 0.077 | 0.081 | -5.637 | -5.390 |
| model:tirex | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.510 | -0.510 | 0.113 | 0.113 | -4.519 | -4.504 |
| model:tirex2 | RGDP | revised_12m | 106 | 140 | 1 | 1 | -0.459 | -0.458 | 0.132 | 0.132 | -3.488 | -3.462 |
| spf_consensus | RGDP | revised_12m | 109 | 145 | 1 | 1 | 0.074 | 0.076 | 0.101 | 0.100 | 0.737 | 0.765 |
| spf_individual_fe | RGDP | revised_12m | 5518 | 7474 | 86 | 87 | -0.149 | -0.148 | 0.020 | 0.021 | -7.388 | -7.143 |
| model:ar | UNEM | first_release | 106 | 130 | 1 | 1 | -0.097 | -0.051 | 0.196 | 0.208 | -0.496 | -0.244 |
| model:bvar | UNEM | first_release | 106 | 130 | 1 | 1 | -0.249 | -0.230 | 0.112 | 0.116 | -2.231 | -1.985 |
| model:chronos2 | UNEM | first_release | 106 | 130 | 1 | 1 | -0.299 | -0.294 | 0.150 | 0.162 | -1.989 | -1.816 |
| model:combo_bench | UNEM | first_release | 106 | 130 | 1 | 1 | 0.030 | 0.087 | 0.177 | 0.184 | 0.171 | 0.472 |
| model:combo_fm | UNEM | first_release | 106 | 130 | 1 | 1 | -0.251 | -0.249 | 0.148 | 0.160 | -1.690 | -1.558 |
| model:dfm | UNEM | first_release | 106 | 130 | 1 | 1 | 0.316 | 0.421 | 0.192 | 0.201 | 1.651 | 2.092 |
| model:moirai2 | UNEM | first_release | 106 | 130 | 1 | 1 | -0.177 | -0.175 | 0.141 | 0.143 | -1.258 | -1.223 |
| model:naive | UNEM | first_release | 106 | 130 | 1 | 1 | 0.697 | 0.841 | 0.440 | 0.474 | 1.583 | 1.773 |
| model:timesfm25 | UNEM | first_release | 106 | 130 | 1 | 1 | -0.284 | -0.286 | 0.157 | 0.174 | -1.806 | -1.646 |
| model:tirex | UNEM | first_release | 106 | 130 | 1 | 1 | -0.285 | -0.279 | 0.139 | 0.150 | -2.046 | -1.867 |
| model:tirex2 | UNEM | first_release | 106 | 130 | 1 | 1 | -0.240 | -0.232 | 0.134 | 0.151 | -1.786 | -1.537 |
| spf_consensus | UNEM | first_release | 109 | 133 | 1 | 1 | -0.383 | -0.364 | 0.133 | 0.143 | -2.877 | -2.544 |
| spf_individual_fe | UNEM | first_release | 4930 | 6075 | 81 | 82 | -0.430 | -0.422 | 0.019 | 0.020 | -22.466 | -20.840 |
| model:ar | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.096 | -0.054 | 0.195 | 0.206 | -0.494 | -0.263 |
| model:bvar | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.247 | -0.232 | 0.111 | 0.114 | -2.234 | -2.029 |
| model:chronos2 | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.299 | -0.294 | 0.149 | 0.160 | -2.014 | -1.835 |
| model:combo_bench | UNEM | revised_12m | 106 | 130 | 1 | 1 | 0.032 | 0.082 | 0.175 | 0.181 | 0.184 | 0.454 |
| model:combo_fm | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.252 | -0.250 | 0.147 | 0.158 | -1.717 | -1.583 |
| model:dfm | UNEM | revised_12m | 106 | 130 | 1 | 1 | 0.318 | 0.413 | 0.189 | 0.198 | 1.683 | 2.090 |
| model:moirai2 | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.178 | -0.176 | 0.139 | 0.142 | -1.281 | -1.239 |
| model:naive | UNEM | revised_12m | 106 | 130 | 1 | 1 | 0.699 | 0.829 | 0.436 | 0.466 | 1.605 | 1.779 |
| model:timesfm25 | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.286 | -0.287 | 0.155 | 0.172 | -1.842 | -1.665 |
| model:tirex | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.285 | -0.280 | 0.138 | 0.148 | -2.072 | -1.894 |
| model:tirex2 | UNEM | revised_12m | 106 | 130 | 1 | 1 | -0.241 | -0.233 | 0.133 | 0.150 | -1.813 | -1.554 |
| spf_consensus | UNEM | revised_12m | 109 | 133 | 1 | 1 | -0.378 | -0.361 | 0.131 | 0.139 | -2.898 | -2.591 |
| spf_individual_fe | UNEM | revised_12m | 4930 | 6075 | 81 | 82 | -0.429 | -0.421 | 0.019 | 0.020 | -22.564 | -21.096 |

## Complete corrected section 7 table (`CORE`, `HICP`, `RGDP`, `UNEM`)

| who | variable | outturn | n | n_ids | beta | se_hac | t |
|---|---|---|---|---|---|---|---|
| model:ar | CORE | first_release | 84 | 1 | -0.097 | 0.244 | -0.399 |
| model:bvar | CORE | first_release | 84 | 1 | -0.064 | 0.214 | -0.298 |
| model:chronos2 | CORE | first_release | 84 | 1 | -0.128 | 0.281 | -0.454 |
| model:combo_bench | CORE | first_release | 81 | 1 | 0.044 | 0.215 | 0.206 |
| model:combo_fm | CORE | first_release | 84 | 1 | -0.087 | 0.228 | -0.382 |
| model:dfm | CORE | first_release | 81 | 1 | -0.315 | 0.080 | -3.920 |
| model:moirai2 | CORE | first_release | 84 | 1 | -0.247 | 0.183 | -1.355 |
| model:naive | CORE | first_release | 84 | 1 | -0.259 | 0.099 | -2.614 |
| model:timesfm25 | CORE | first_release | 84 | 1 | 0.062 | 0.288 | 0.215 |
| model:tirex | CORE | first_release | 84 | 1 | -0.026 | 0.247 | -0.104 |
| model:tirex2 | CORE | first_release | 84 | 1 | -0.258 | 0.128 | -2.022 |
| spf_consensus | CORE | first_release | 89 | 1 | 1.197 | 0.523 | 2.289 |
| spf_individual_fe | CORE | first_release | 3122 | 75 | 0.125 | 0.050 | 2.484 |
| model:ar | CORE | revised_12m | 84 | 1 | -0.097 | 0.244 | -0.399 |
| model:bvar | CORE | revised_12m | 84 | 1 | -0.064 | 0.214 | -0.298 |
| model:chronos2 | CORE | revised_12m | 84 | 1 | -0.128 | 0.281 | -0.454 |
| model:combo_bench | CORE | revised_12m | 81 | 1 | 0.044 | 0.215 | 0.206 |
| model:combo_fm | CORE | revised_12m | 84 | 1 | -0.087 | 0.228 | -0.382 |
| model:dfm | CORE | revised_12m | 81 | 1 | -0.315 | 0.080 | -3.920 |
| model:moirai2 | CORE | revised_12m | 84 | 1 | -0.247 | 0.183 | -1.355 |
| model:naive | CORE | revised_12m | 84 | 1 | -0.259 | 0.099 | -2.614 |
| model:timesfm25 | CORE | revised_12m | 84 | 1 | 0.062 | 0.288 | 0.215 |
| model:tirex | CORE | revised_12m | 84 | 1 | -0.026 | 0.247 | -0.104 |
| model:tirex2 | CORE | revised_12m | 84 | 1 | -0.258 | 0.128 | -2.022 |
| spf_consensus | CORE | revised_12m | 89 | 1 | 1.197 | 0.523 | 2.289 |
| spf_individual_fe | CORE | revised_12m | 3122 | 75 | 0.125 | 0.050 | 2.484 |
| model:ar | HICP | first_release | 87 | 1 | -0.046 | 0.298 | -0.155 |
| model:bvar | HICP | first_release | 87 | 1 | 0.250 | 0.285 | 0.878 |
| model:chronos2 | HICP | first_release | 87 | 1 | 0.183 | 0.389 | 0.471 |
| model:combo_bench | HICP | first_release | 85 | 1 | 0.330 | 0.329 | 1.002 |
| model:combo_fm | HICP | first_release | 87 | 1 | 0.192 | 0.318 | 0.606 |
| model:dfm | HICP | first_release | 85 | 1 | 0.195 | 0.270 | 0.722 |
| model:moirai2 | HICP | first_release | 87 | 1 | -0.084 | 0.195 | -0.429 |
| model:naive | HICP | first_release | 87 | 1 | 0.366 | 0.280 | 1.304 |
| model:timesfm25 | HICP | first_release | 87 | 1 | 0.131 | 0.324 | 0.403 |
| model:tirex | HICP | first_release | 87 | 1 | 0.064 | 0.281 | 0.228 |
| model:tirex2 | HICP | first_release | 87 | 1 | -0.078 | 0.235 | -0.331 |
| spf_consensus | HICP | first_release | 87 | 1 | 0.665 | 0.399 | 1.667 |
| spf_individual_fe | HICP | first_release | 4348 | 85 | 0.163 | 0.049 | 3.315 |
| model:ar | HICP | revised_12m | 87 | 1 | -0.047 | 0.298 | -0.157 |
| model:bvar | HICP | revised_12m | 87 | 1 | 0.250 | 0.285 | 0.876 |
| model:chronos2 | HICP | revised_12m | 87 | 1 | 0.184 | 0.390 | 0.471 |
| model:combo_bench | HICP | revised_12m | 85 | 1 | 0.329 | 0.329 | 1.000 |
| model:combo_fm | HICP | revised_12m | 87 | 1 | 0.192 | 0.318 | 0.606 |
| model:dfm | HICP | revised_12m | 85 | 1 | 0.194 | 0.270 | 0.720 |
| model:moirai2 | HICP | revised_12m | 87 | 1 | -0.084 | 0.195 | -0.429 |
| model:naive | HICP | revised_12m | 87 | 1 | 0.365 | 0.280 | 1.303 |
| model:timesfm25 | HICP | revised_12m | 87 | 1 | 0.131 | 0.324 | 0.404 |
| model:tirex | HICP | revised_12m | 87 | 1 | 0.064 | 0.281 | 0.228 |
| model:tirex2 | HICP | revised_12m | 87 | 1 | -0.078 | 0.235 | -0.332 |
| spf_consensus | HICP | revised_12m | 87 | 1 | 0.664 | 0.399 | 1.664 |
| spf_individual_fe | HICP | revised_12m | 4348 | 85 | 0.163 | 0.049 | 3.306 |
| model:ar | RGDP | first_release | 106 | 1 | -0.538 | 0.230 | -2.338 |
| model:bvar | RGDP | first_release | 103 | 1 | -0.228 | 0.164 | -1.389 |
| model:chronos2 | RGDP | first_release | 106 | 1 | -0.506 | 0.148 | -3.423 |
| model:combo_bench | RGDP | first_release | 103 | 1 | -0.044 | 0.158 | -0.281 |
| model:combo_fm | RGDP | first_release | 106 | 1 | -0.489 | 0.107 | -4.556 |
| model:dfm | RGDP | first_release | 106 | 1 | -0.350 | 0.107 | -3.280 |
| model:moirai2 | RGDP | first_release | 106 | 1 | -0.489 | 0.131 | -3.737 |
| model:naive | RGDP | first_release | 106 | 1 | -0.341 | 0.144 | -2.362 |
| model:timesfm25 | RGDP | first_release | 106 | 1 | -0.436 | 0.077 | -5.649 |
| model:tirex | RGDP | first_release | 106 | 1 | -0.508 | 0.112 | -4.538 |
| model:tirex2 | RGDP | first_release | 106 | 1 | -0.450 | 0.130 | -3.466 |
| spf_consensus | RGDP | first_release | 109 | 1 | 0.098 | 0.096 | 1.021 |
| spf_individual_fe | RGDP | first_release | 5518 | 86 | -0.134 | 0.021 | -6.463 |
| model:ar | RGDP | revised_12m | 106 | 1 | -0.542 | 0.231 | -2.345 |
| model:bvar | RGDP | revised_12m | 103 | 1 | -0.240 | 0.162 | -1.482 |
| model:chronos2 | RGDP | revised_12m | 106 | 1 | -0.507 | 0.148 | -3.425 |
| model:combo_bench | RGDP | revised_12m | 103 | 1 | -0.062 | 0.157 | -0.398 |
| model:combo_fm | RGDP | revised_12m | 106 | 1 | -0.492 | 0.108 | -4.547 |
| model:dfm | RGDP | revised_12m | 106 | 1 | -0.363 | 0.107 | -3.398 |
| model:moirai2 | RGDP | revised_12m | 106 | 1 | -0.492 | 0.132 | -3.733 |
| model:naive | RGDP | revised_12m | 106 | 1 | -0.359 | 0.145 | -2.486 |
| model:timesfm25 | RGDP | revised_12m | 106 | 1 | -0.437 | 0.077 | -5.637 |
| model:tirex | RGDP | revised_12m | 106 | 1 | -0.510 | 0.113 | -4.519 |
| model:tirex2 | RGDP | revised_12m | 106 | 1 | -0.459 | 0.132 | -3.488 |
| spf_consensus | RGDP | revised_12m | 109 | 1 | 0.074 | 0.101 | 0.737 |
| spf_individual_fe | RGDP | revised_12m | 5518 | 86 | -0.149 | 0.020 | -7.388 |
| model:ar | UNEM | first_release | 106 | 1 | -0.097 | 0.196 | -0.496 |
| model:bvar | UNEM | first_release | 106 | 1 | -0.249 | 0.112 | -2.231 |
| model:chronos2 | UNEM | first_release | 106 | 1 | -0.299 | 0.150 | -1.989 |
| model:combo_bench | UNEM | first_release | 106 | 1 | 0.030 | 0.177 | 0.171 |
| model:combo_fm | UNEM | first_release | 106 | 1 | -0.251 | 0.148 | -1.690 |
| model:dfm | UNEM | first_release | 106 | 1 | 0.316 | 0.192 | 1.651 |
| model:moirai2 | UNEM | first_release | 106 | 1 | -0.177 | 0.141 | -1.258 |
| model:naive | UNEM | first_release | 106 | 1 | 0.697 | 0.440 | 1.583 |
| model:timesfm25 | UNEM | first_release | 106 | 1 | -0.284 | 0.157 | -1.806 |
| model:tirex | UNEM | first_release | 106 | 1 | -0.285 | 0.139 | -2.046 |
| model:tirex2 | UNEM | first_release | 106 | 1 | -0.240 | 0.134 | -1.786 |
| spf_consensus | UNEM | first_release | 109 | 1 | -0.383 | 0.133 | -2.877 |
| spf_individual_fe | UNEM | first_release | 4930 | 81 | -0.430 | 0.019 | -22.466 |
| model:ar | UNEM | revised_12m | 106 | 1 | -0.096 | 0.195 | -0.494 |
| model:bvar | UNEM | revised_12m | 106 | 1 | -0.247 | 0.111 | -2.234 |
| model:chronos2 | UNEM | revised_12m | 106 | 1 | -0.299 | 0.149 | -2.014 |
| model:combo_bench | UNEM | revised_12m | 106 | 1 | 0.032 | 0.175 | 0.184 |
| model:combo_fm | UNEM | revised_12m | 106 | 1 | -0.252 | 0.147 | -1.717 |
| model:dfm | UNEM | revised_12m | 106 | 1 | 0.318 | 0.189 | 1.683 |
| model:moirai2 | UNEM | revised_12m | 106 | 1 | -0.178 | 0.139 | -1.281 |
| model:naive | UNEM | revised_12m | 106 | 1 | 0.699 | 0.436 | 1.605 |
| model:timesfm25 | UNEM | revised_12m | 106 | 1 | -0.286 | 0.155 | -1.842 |
| model:tirex | UNEM | revised_12m | 106 | 1 | -0.285 | 0.138 | -2.072 |
| model:tirex2 | UNEM | revised_12m | 106 | 1 | -0.241 | 0.133 | -1.813 |
| spf_consensus | UNEM | revised_12m | 109 | 1 | -0.378 | 0.131 | -2.898 |
| spf_individual_fe | UNEM | revised_12m | 4930 | 81 | -0.429 | 0.019 | -22.564 |
