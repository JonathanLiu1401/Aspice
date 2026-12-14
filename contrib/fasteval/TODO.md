# TODO: fasteval → aspice (not integrated yet)

Status: **TODO**. Working prototype, copied from a course project workspace on 2026-12-11. It is not wired into
aspice. Nothing in `lib/`, `scripts/` or SKILL.md uses it yet.

## What it is
A batched Spectre evaluator for Maestro optimization. It re-runs the per-test decks Maestro already netlisted and
evaluates many design points per Spectre process with `paramset`. It re-evaluates Maestro's own output expressions
(exprOutputs.json) with a small calculator interpreter, so FoM and penalties come out identical to Maestro.

- **Why:** on a shared university lab, a small analog Maestro job is ~0.3 s of CPU but 40–65 s of wall time. Spectre license
  checkout takes 0.5–13 s per job and NDB parsing over NFS up to 25 s, so 32-core hosts sit at 1–3 % CPU.
- **Measured:**
  - ~19k points/h/host batched, against 60–440 design points/h per Maestro session.
  - Validated on 47 points of a real Maestro Local run: FoM within 3e-9 dB, every output within 0.0006 %.

## To do before it becomes an aspice default
- [x] Site values (Spectre path, license server, run root, domain, cds roots) come from env vars or the site file.
- [ ] Move to `lib/fasteval/` + `scripts/fasteval.py`. Add a host test to `docs/host-tests.md` and pass `codelint.py`.
- [ ] Validate on 2–3 more setups (only opt_ahuja_L3 is validated; tpl_lv1c3_V is captured, not validated).
- [ ] Run the `search` driver and the CLI `eval` end to end (only `FastEval.eval` itself has been exercised).
- [ ] Fix multi-state DC benches. Batched DC solves start from the previous point, so nodeset benches (op amp OL/BUF)
      can land in a different state. Today: `fresh='auto'` or `verify_top` re-checks with fresh solves.
- [ ] Extend the calculator subset. Unsupported functions return None with a reason in `_errors`, never a wrong value.
- [ ] Measure single-host throughput, and tune concurrency (CPU was still idle at 28 Spectre per host).
- [ ] SKILL.md / AGENTS.md: use it for searches and keep Maestro for the final numbers and every plot (ViVA).
- [ ] Write an ADR on when to use it: latency-bound small circuits, not long transients or large PEX.

## Fixes from the first unattended run (2026-12-11/12, ~40 hosts, ~20 searches, ~15 h)
Already in this copy:
- **Default sizes.** `chunk_max` default is 640 (was 64), and `search.py` no longer overrides it with 64. `conc` default is
  96. `search` `batch` default is 1024.
  - Small chunks paid a 10-40 s license checkout for ~12 s of compute.
- **Start-up grace.** A worker whose pid file is not yet written is tolerated for 900 s, not 90 s. Under load, ssh and
  worker start-up take more than 90 s.
- **Finish race.** After a worker exits, the driver keeps re-reading for 5 min before declaring its chunks lost. A
  worker deletes its pid right after writing its last chunk, and a half-read chunk plus a missing pid caused false
  "worker ended without results" aborts.
- **Timeouts.** The batch deadline is 4 h. The per-Spectre limit is now separate: `min(batch timeout, 2400 s)`.
  Before, one hung Spectre held the whole batch until the batch deadline.

Still to do (add to the list above):
- [ ] **Partial batches.** Salvage them into the log on a batch timeout instead of raising. They were salvaged by hand
      twice.
- [ ] **Unreachable hosts.** Skip or swap a host that is down (ssh connect timeout), instead of failing the search.
- [ ] **Batch size.** Size batches from the measured per-point rate, so a batch stays well under the deadline. A
      51k-point batch on 3 hosts needed ~8 h.
- [ ] **Objective check.** Fail fast when the objective output (e.g. FoM_dB) is missing from the template. One search
      logged 5,120 points with obj = -10000 because its template had only FoM_raw.
- [ ] **CMA step size.** Many searches pinned sigma at 0.5. Look at the sigma clipping and restarts.
- [ ] **Run-management tools.** Generalize and move the project tools here:
      - `tick.py`: auto-restart dead drivers, seats, bests;
      - `restart_search.py`;
      - `run_checker.py`: BROKEN/STALLED/DEGRADED alerts on logs and live batches;
      - `launch_extra.py`.
- [ ] **License cap.** Make the per-user seat cap a first-class setting. The run used a 450-seat cap on a shared
      900-seat pool.
- [ ] **Scoped cleanup.** `cleanup --all` stops every worker the user owns. Limit it to named run ids, so a cleanup cannot kill live searches (one interrupted cleanup killed four).
- [ ] **Superseded specs.** The auto-restarter must skip a spec that a newer version replaced (it restarted 5 superseded searches). Mark replaced specs, e.g. `*.superseded`.
