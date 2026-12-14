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
