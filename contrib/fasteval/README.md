> **TODO:** prototype, not integrated into aspice yet. See [TODO.md](TODO.md).

# fasteval: batched Spectre evaluation of Maestro design points

fasteval re-runs the decks that Maestro already netlisted for your setup and evaluates the outputs Maestro
stores, so FoM_dB and every penalty come out the same as in Maestro. The decks keep every include, model
section, option, corner and analysis. The outputs are the exprOutputs.json expressions, evaluated by a small
calculator interpreter. One Spectre process runs a whole batch of points through a `paramset` sweep, so the
10-40 s license checkout and the netlist parse are paid once per batch, not once per point. Use it for
searching only. Confirm every final number with a Maestro V run.

## 1. Capture a template (once per setup, and again after any schematic or opt-script change)

Use a Maestro run whose point dirs still hold their netlists: a V run (`Interactive.N`) or a Local run. Global
runs delete most of their netlists.

    cd <dir that holds the fasteval package>
    python3 -m fasteval capture ../sim/opt/<cand>_fe_tpl \
        --resdir <projectDir>/<LIB>/<tb_cell>/<view>/results/maestro/Interactive.0

- `<projectDir>` is your Maestro simulation dir, or your host-local `/var/tmp/...` dir if your run put its
  results there. In that case run the capture on that host.
- The capture finds the run's `.rdb` and takes corner names from it. It skips tests that were disabled at a
  corner.
- Pick a design point with `--dp N`. Without it, the capture takes the point that has the most netlists.
- Without an `.rdb`, name the point dirs yourself: `--dirs Nominal=<dir> T_m30=<dir> T_120=<dir>`.

The template is small. It is the decks plus copies of `netlist` and `ade_e.scs`. The PDK model files stay
where they are, included by absolute path as in Maestro's decks. Design variables stay parameters: any
variable on a deck's `parameters` line can be set per point. Corner variables (temperature, VCM, VPG, ...)
keep their corner values.

## 2. Evaluate points

```python
import sys; sys.path.insert(0, '/path/to/dir/with/fasteval')
from fasteval import FastEval
fe = FastEval('/path/to/<cand>_fe_tpl',
              hosts=['host1', 'host2'])     # your own hosts
rows = fe.eval([{'VDD': 1.0, 'lv1c_cw': '200u'}, ...])     # numbers or SI strings
rows[0]['FoM_dB'], rows[0]['PM_deg'], rows[0]['A0_dB@T_m30'], rows[0]['_ok'], rows[0]['_errors']
```

- Each row holds every Maestro output at the nominal corner under its own name. Corner values are
  `NAME@CORNER`. `_ok` means FoM_dB is a finite number. `_errors` gives the reason for each missing output.
- A variable missing from a point keeps its template value. An unknown variable name raises an error.
- CLI form: `python3 -m fasteval eval TPL points.json --hosts H1 H2 --out rows.jsonl`.
- Send big batches: 200 to 2000 points per call. A call costs about 60-90 s whatever its size.

### Exact DC mode: `fresh=`

In a sweep, Spectre starts each point's DC solve from the previous point's solution. A deck with more than
one DC solution in reach can therefore land in a different state than Maestro, whose every run starts from
scratch. In practice these are benches that carry a nodeset (open-loop or buffer benches).

| `fresh=` | What it does | Speed |
|---|---|---|
| `'none'` | Every deck is batched. | Fastest. |
| `'auto'` (API default) | Decks with nodesets run one point per Spectre process; the rest are batched. Matches Maestro exactly. | Slower: those decks pay the license wait per point. |
| `'all'` | Every deck runs one point per process. | Slowest. |

Recommended: search with `fresh='none'`, then re-check the best points with `'auto'` or `'all'`. The search
driver does this for you (`verify_top`).

## 3. Search driver (CMA-ES, or random + local)

    python3 -m fasteval search spec.json

See the docstring of `search.py` for the full spec. The minimum is `template`, `hosts`, `vars` (`[lo, hi,
step]`) and `log`. Useful extras are `start`, `fixed`, `batch` (128-512), `budget` and `sigma0`.

- Every point goes to the JSONL log.
- At the end, the best `verify_top` points are re-run with fresh DC solves.
- The verified best is printed as an `OPT_START` list. Paste it into your Maestro V run to confirm.

For TuRBO or scipy (the `optimizer` skill), wrap `fe.eval` as the black-box function. Hand it whole batches,
not single points.

## 4. Validate (do this once per template)

    python3 -m fasteval validate TPL --resdir <...>/results/maestro/<RUN> --top 3 --hosts H1

This re-runs the best points of a Maestro run and prints Maestro's value next to fasteval's for every output
and corner. PASS means |dFoM_dB| <= 0.05 dB and each FoM term is within 1 %.

## 5. Hosts, processes and cleanup

- A worker is started per host and call with `ssh host setsid nohup python3 worker.py MANIFEST`.
- It runs up to `conc` Spectre processes (default 28) from `/var/tmp/$USER/fasteval/<run>_<host>/`.
- It writes one small JSON per chunk to `sim/fasteval/runs/<run>/` on NFS, and nothing else goes to NFS.
- The worker takes `FASTEVAL_SPECTRE`, `CDS_LIC_FILE`, `FASTEVAL_RUNROOT` and `ASPICE_LAB_DOMAIN` from the
  environment or the aspice site file (`references/sites/example.env`) and runs Spectre with (`+aps +mt=1`, as in
  Maestro).
- Use only your own hosts. Check the load first with `python3 -m fasteval status --hosts H1 H2`.

Cleanup is automatic:

- Each chunk's local dir is deleted as soon as its results are written.
- The run's local dir is deleted when the worker exits, including on error and on SIGTERM, SIGINT or SIGHUP.
- The NFS run dir is deleted once its results are read (keep it with `keep=True`).

After a crash (kill -9, reboot):

    python3 -m fasteval cleanup --hosts H1 H2          # removes dirs whose worker is gone
    python3 -m fasteval cleanup --hosts H1 H2 --all    # also stops your running workers (by PID)

To stop a run, kill its worker by PID (it is listed in `sim/fasteval/runs/<run>/worker_<host>.pid`). The worker
stops its own Spectre children and removes its local dir.

## Limits

- Supported calculator functions: VAR, VS, v, OP, getData, value, ymax, ymin, integ, clip, cross, length,
  sqrt, log10, abs, max, min, dB20, real, imag, mag and calcVal (with ?cornerName). Any other function makes
  that output None, with the reason in `_errors`. It is never silently wrong.
- An output whose expression changes in Maestro (you edited `opt_<cand>.il`) needs a new capture.
- Schematic changes need a new capture too: the design netlist is frozen in the template.
- Final numbers come from Maestro, not from fasteval.

## 6. Running unattended: lessons from the first weekend run

The first unattended run (2026-12-11 to 12-14, about 40 hosts, about 20 searches) found these. The code fixes are
listed in `TODO.md`; the rules below are how to operate it.

**Before launch**
- **Check the objective exists.** The spec's `objective` (default `FoM_dB`) must be an output of the template. One
  template had only `FoM_raw`: every point logged obj = -10000 and CMA-ES walked blind for 5,120 points (another
  weekend search, 174k points). Run one probe batch and confirm the objective is finite before you leave it.
- **Check every constraint output is finite at the start point.** A non-finite constraint is a failure, not a skip.
  A standalone buffer solved to its zero-current state gave PM = nan, the PM >= 65 deg penalty dropped out, and the
  search climbed to a 30 deg buffer. Give self-biased benches a nodeset or a start-up.
- **Check the spec's ranges.** One spec had two variable ranges swapped and searched the wrong space all night.
- **Size batches from the measured rate.** A batch must finish well under the 4 h batch deadline. A 51k-point batch
  on 3 hosts needed about 8 h and timed out; a 15k-point batch at 4.4k points/h sat at 3.5 h. Cut the batch, not the
  deadline.
- **Get speed from chunk size, not process count.** Each Spectre process pays a 10-40 s license checkout, so
  64-point chunks left hosts at about 30 % duty. Use 500+ points per chunk (`chunk_max` 640) and send at least
  `hosts x conc x chunk` points per call so every process gets a full chunk.

**While it runs**
- **Prove it within 15 minutes:** finite objective values on real points. 0 scored after 20 minutes, or a scored
  fraction that collapses, means BROKEN: stop it by PID, find the cause, fix it, relaunch. Never log "0 scored"
  and move on.
- **Watch it on a timer** with a checker (BROKEN / STALLED / DEGRADED / EMPTY), not by eye.
- **An auto-restarter must know what was superseded.** One restarter brought back 5 searches that had already been
  replaced by newer versions. Rename a replaced spec and its log (e.g. `*.superseded`) so nothing restarts it.
- **A host can go down mid-run** (ssh connect timeout). Swap it in the spec and restart; the search does not skip it
  yet.
- **Salvage a timed-out batch:** its finished chunks are still in the run dir. Copy them into the log before you
  restart with a smaller batch.

**Shared resources**
- **Stay under your Spectre seat cap** (the site's per-user share of the license pool) and keep each search to a
  modest slice of it (60 seats was the per-search limit on that run).
- **Never run `fasteval cleanup --all` while any search is live.** It stops every worker you own: one interrupted
  cleanup killed four running searches, which then died with "worker ended without results".
- **Kill only your own PIDs**, and clean host `/var/tmp` when the runs end. Copy anything worth keeping to NFS first.

**Trusting the results**
- **Re-solve every top point fresh** (`verify_top`, `fresh='auto'`). A batched DC solve starts from the previous
  point and can land in another DC state: one batch best of 248.11 dB re-solved to 214.6, another of 119.8 to -164.
- **Confirm in Maestro** at sign-off tolerances. Same tolerances matched to every printed digit (worst 0.009 dB of
  FoM); tight tolerances (reltol 1e-6) moved an offset-dominated FoM by -0.9 to +0.33 dB.
- **Sub-uV offset optima are knife-edge trims.** One resistor grid step cost 18 dB. Report the sensitivity with the
  point and plan a post-extraction re-trim.
