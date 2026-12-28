# How Far Can a Local Model Push an Autonomous Formal-Verification Fleet?

**Empirical Findings from Self-Hosted DeepSeek V4.1 Flash (GB300) and `nanoclimb` on Hermite-SVP**  
**Ben Buschmann** | December 28, 2026 | **[Read the 6-Page PDF (`nanoclimb_hermite_findings.pdf`)](nanoclimb_hermite_findings.pdf)**

## Abstract

We ran a five-day test to see how far a self-hosted open-weight model (DeepSeek V4.1 Flash running locally on an NVIDIA GB300) can drive an autonomous formal-verification loop (`nanoclimb` + `omp`) on a live competitive math benchmark, and whether it can produce genuine breakthroughs on its own. Five parallel workers targeted the flagship power-of-two tracks (`dim-64`, `dim-128`, `dim-256`, `dim-512`, and `dim-1024`) of Yukon's Hermite-SVP challenge, where every accepted submission requires RV64IM machine code paired with a Lean 4.36.0 proof certifying worst-case cycles `W`, peak memory `S`, and approximation factor `gamma`.

Across 440 completed evolutionary legs (453 leg logs, 137,326 model calls, 586.45M uncached input tokens, and 151.95M output tokens; equivalent to $124.64 at $0.14/$0.28 per million tokens), the local fleet produced 77 accepted live submissions out of 83 sent after enabling live frontier re-baselining (Dec 24 20:34 UTC to Dec 28 18:26 UTC), totaling +48.72% cumulative at-submit 3D hypervolume gain ($1.62 in equivalent API compute per accepted hit). By Dec 28, our account held 69 of 174 active Pareto frontier points (39.7%) across those five flagship tracks and 1,777 active frontier points across all 1,023 dimensions.

The local GB300 model proved strong enough to write, tighten, and port non-trivial Lean 4 + RV64IM fixed-point Dual-BKZ and SlideDual proofs continuously once harness friction was removed, while stopping short of inventing a new asymptotic lattice family (such as a certified sieve) unprompted. We document five concrete operational failures and fixes: removing heuristic scoring cliffs, adding live incumbent re-baselining in Rust, closing an incremental-versus-cold Lean CI timeout mismatch (flipping `dim-128` from 0/4 to 16/16 accepted), breaking pure-LLL seed traps via cross-dimension prompt pollination (moving `dim-256` and `dim-1024` from +0.21% in 24 hours to +15.75% across 19/19 accepted hits), and enforcing host memory containment on macOS arm64 where `ulimit -v` fails with `EINVAL`.

---

## 1. Fleet Summary (Dec 23 to Dec 28, 2026)

| Track | Legs (Logs) | Model Calls | Input / Output | Equiv. Cost ($0.14/$0.28) | Accepted (Post-Rebaseline) | Sum ΔHV | Live Frontier |
|---|---:|---:|---:|---:|---:|---:|---:|
| `dim-64` | 90 (92) | 26,927 | 116.6M / 31.5M | $25.14 | 6 / 7 | +2.54% | 3 / 29 |
| `dim-128` | 81 (84) | 25,983 | 105.3M / 26.6M | $22.19 | 16 / 20 | +8.52% | 10 / 21 |
| `dim-256` | 85 (88) | 26,381 | 115.4M / 29.1M | $24.29 | 16 / 16 | +11.74% | 18 / 36 |
| `dim-512` | 90 (93) | 29,477 | 126.4M / 32.2M | $26.70 | 22 / 22 | +14.13% | 20 / 43 |
| `dim-1024` | 94 (96) | 28,558 | 122.8M / 32.6M | $26.32 | 17 / 18 | +11.79% | 18 / 45 |
| **Total** | **440 (453)** | **137,326** | **586.5M / 152.0M** | **$124.64** | **77 / 83** | **+48.72%** | **69 / 174** |

![Daily Yukon CI Acceptance and Per-Track Yield](figures/fig2_daily_and_efficiency.png)

---

## 2. Five Empirical Findings

1. **Removing heuristic scoring cliffs:** Replacing flat bonuses (+25 new single-axis record, +10 rival eviction) with pure unrounded 3D hypervolume gain (`100 * dHV_at_submit%`, copy-column rejected at `0`) stopped the local model from farming +0.02% axis-extreme tweaks over +0.98% real improvements.
2. **Live incumbent re-baselining on a moving frontier:** Evolutionary harnesses assume a static objective, so a newly accepted submission drops the incumbent's live gain to `0` and traps subsequent legs in false stalls. Patching `nanoclimb` (`refresh_live_incumbent()` in `src/runner.rs`) to run a 2-second non-building check (`NC_SKIP_BUILD=1 python3 eval.py`) before every leg and promotion cleared all stalls; post-patch acceptance hit 77/83 (92.8%), 55/56 (98.2%) after the `dim-128` size guard, and 30/30 (100%) over the final 42 hours.
3. **Closing the incremental-vs-cold verification gap (`0/4` -> `16/16`):** Four consecutive `dim-128` builds passed on Colab (cached `.olean`s) and timed out at 1,800s on Yukon CI. Accepted `dim-128` trees were 14.7 to 14.9 MB (every certificate file under 450 KB); every timeout had grown to 18.0 to 53.1 MB because generated `FPSlideDualCerts64*.lean` files reached 2.4 to 10.3 MB each. Adding a pre-build size cap (`<= 17.5 MB` total, `<= 1.5 MB`/file) returning `0.0` forced live re-baselining to drop the bloated 53.2 MB incumbent automatically. Post-guard acceptance went from 0/4 to 16/16 (+8.52% cumulative ΔHV).
4. **Cross-dimension pollination to escape seed traps (`+0.21%` -> `+15.75%`):** While `dim-512` moved into compact 4.4 MB Dual-BKZ (`DBKZ-16..31`) for 9 straight wins (+3.76%) in one day, `dim-256` burned 12 zero-win legs on pure LLL and `dim-1024` scraped two +0.10% LLL tweaks. A single `TASK.md` edit pointing both workers at our verified `dim-512` Dual-BKZ trees produced 8/8 accepted (+6.00%) on `dim-256` and 11/11 accepted (+9.75%) on `dim-1024` over the next 48 hours.
5. **Host memory containment on macOS arm64:** An inline Python script hit 129.2 GB in 101s on a 128 GB Mac Studio. Direct testing confirmed `ulimit -v`, `ulimit -d`, and `resource.setrlimit` fail with `EINVAL` on macOS arm64, XNU ignores `RLIMIT_RSS`, and `sandbox-exec` has no memory cap. A 2-second LaunchAgent RSS watchdog ([`scripts/mem_guard.py`](scripts/mem_guard.py), 4 GB per child, 8 GB per track) caught 7 runaway processes between 4.24 and 6.83 GB: five inline `python3 -` scripts and two compiled C++ DP binaries (`./aeps_dp`) spawned by `dim-64`.

![Cross-Dimension Pollination and dim-128 Source Size Cliff](figures/fig1_interventions.png)

---

## 3. Repository Contents & Reproducibility

- [`nanoclimb_hermite_findings.pdf`](nanoclimb_hermite_findings.pdf): Full 6-page findings report (LaTeX source in [`nanoclimb_hermite_findings.tex`](nanoclimb_hermite_findings.tex)).
- [`telemetry.json`](telemetry.json): Raw extracted telemetry from local logs and the public Yukon API snapshot (`2026-12-28 18:26 UTC`).
- [`make_figures.py`](make_figures.py): Reproduces `figures/fig1_interventions.{png,pdf}` and `figures/fig2_daily_and_efficiency.{png,pdf}` directly from `telemetry.json`:
  ```bash
  uv run --with matplotlib python3 make_figures.py
  ```
- [`scripts/mem_guard.py`](scripts/mem_guard.py): Standalone 2-second macOS RSS watchdog for unattended coding agents.
