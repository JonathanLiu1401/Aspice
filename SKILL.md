---
name: aspice
description: "Use when solving, simulating, or checking analog CMOS circuits - MOSFET biasing and saturation, gm/ID sizing, CS/cascode/source-follower/diff-pair/current-mirror analysis, op-amp gain, phase margin, frequency response, noise, Razavi exercises - when reading, debugging, tuning or re-exporting a Cadence ADE / Spectre netlist (.scs), when simulating remotely on a lab Linux host over ssh (including from Windows), and when operating Cadence: Virtuoso (headless or a live session via virtuoso-bridge / CIW / SKILL), schematic, symbol or layout editing and readback, netlisting, Spectre with a real PDK (gpdk045, FreePDK45, sky130), ADE Maestro setup and PSF results, GDS stream, DRC/LVS with Calibre or PVS."
---

# aspice - analog design, Spectre netlists, and Cadence Virtuoso

## Overview

One skill for analog work from hand analysis to a live Virtuoso session.

- **Never trust a number that exists only one way.** Every design answer is
  produced by hand from the small-signal model *and* by simulation, then
  reconciled in a printed table. Most errors are a device silently in triode.
- **Never read a netlist raw.** Parse it and read a digest (Part 2).
- **Never write the user's library or `~/simulation` unless asked.** Work on
  scratch copies. A request naming a library ("draw X in my lib Y") is
  permission to add that cell there, never to overwrite or delete an existing one.

## Any schematic you create must read like a hand drawing (hard rule)

A person has to be able to review every schematic you save. This rule beats speed and beats any example that
uses net labels, including the ones in `references/virtuoso/`.

- **Fails:** devices set out in a grid or a row, each terminal ending in a short stub with a net-name label, so
  connections exist only as matching label text. That is a netlist drawn as a picture. Every earlier benchmark
  agent shipped exactly this, and it is not acceptable as a deliverable.
- **Passes:** each sheet is drawn like a textbook figure. Series devices are stacked in columns from VDD down to
  VSS, with the shared drain or source joined by one straight wire. Differential halves mirror each other.
  Devices that share a gate sit side by side, mirrored so the gates face each other and one short wire joins them
  (rotate or mirror a part rather than label two terminals; fewest labels and fewest crossings together).
  Signals flow left to right. Labels appear only on supplies, clock or
  bias nets used in many places, on a net that would otherwise cross other wires, and on pins.
- **Hierarchy keeps hand drawing cheap.** Before drawing, split the design into small cells, each with a symbol
  and at most about 12 devices on its sheet: inverter, NAND/NOR, transmission gate, latch, cap driver, unit DAC
  bit. Draw each small cell once. Then draw the larger sheets from those symbols, again joined by wires. Keep
  sheets roughly 2:1 or squarer (wrap long chains into rows). Test benches follow the same rule: each source sits
  next to the DUT pin it drives, wired to it.
- **You place and wire every sheet yourself.** Write the code for each sheet by hand: chosen coordinates and one
  explicit wire per connection, using `lib/schdraw.il` (`aspPlace` puts a part so a chosen terminal lands on a
  point, `aspWire` joins two terminals) or the bridge's `schematic_create_wire_between_instance_terms`. A loop
  is fine for a regular array, such as 8 identical DAC bits in a row, each wired to its neighbour. What is not
  fine is a generic function that takes a device list or a `{terminal: net}` map and emits a sheet. If you
  catch yourself writing one, stop: that function is the failure described above. `CD.build_schematic` is that
  kind of function; it is only for throwaway netlist tests and never for a cell anyone will read.
- **Done means looked at.** After each sheet: `schCheck` is clean; `lib/schlint.py` prints PASS; and you render
  the sheet to a PNG and look at it. If it resembles the "Fails" picture (a grid of devices with a label on
  every pin), redraw it before you go on. Simulating an unreadable schematic does not count as progress.
  Details and a worked pattern: `references/schematic-drawing.md`.

## A finished schematic must sit at a Razavi operating point (hard rule)

Meeting the specs in one testbench is not enough. Before layout, and after any resize, run
`python <aspice>/scripts/opcheck.py tb.scs` (any Spectre deck or ADE `input.scs`; `--at
t1,t2` for clocked circuits, `--sections tt,ss,ff --temps -40,27,125` at the end). It reads
Spectre's own oppoint and FAILS any analog device in triode/off; it warns on headroom
|Vds|-|Vdsat| < 100 mV, gm/Id outside 5-25, gm*ro < 10, a differential pair built from
unequal devices or unbalanced at the balanced input, and a mirror whose ratio, L or unit
finger width is off. Fix the design until PASS with no headroom warning at every corner,
and put the device table in your result. Earlier benchmark OTAs that met their specs had a
tail device 4-5 mV from triode and an input pair of two different devices. Details:
`references/opcheck.md`.

## Any layout you create must perform like its schematic (hard rule)

DRC clean + LVS MATCH is not done. A layout is done when its **extracted (PEX) netlist meets the same specs as the
schematic**: each key measure within 10 % of the schematic value at the typical RC corner, and the spec still met
at the worst corner. A StrongARM comparator laid out as one 66 um row was LVS clean and 5.9x slower after
extraction (189 ps schematic, 1.11 ns PEX). Check every block before it is instantiated anywhere else.

- **Run it with** `python <aspice>/scripts/verify.py LIB CELL --steps drc,lvs,pex,post --corners typical,rcworst
  --testbench tb_CELL.sp` (the bridge-lite Python; settings `VB_PV_*` / `VB_QRC_CORNERS` in the bridge `.env`;
  testbench format and settings in `references/verify.md`). It exports GDS/CDL in batch, runs PVS DRC/LVS,
  Quantus, and the testbench on the schematic and on each extracted corner, and names the nets with the most
  parasitic C/R. Save the cellviews first.
- **Close the loop on the generator, not the schematic.** If post-layout misses, change the floorplan or the wire budget in `layout_<cell>.py` and regenerate. Do not nudge shapes, and do not resize devices to hide a layout gap unless the schematic checks are re-run too. Report the final pre/post table and how many times the generator was re-run.
- **Floorplan the generator must encode:** every block close to square (1:1), never past 2:1, rails on the long edges, never one long row; devices that share a fast or high-impedance node sit together (minimum-width wire is roughly 0.1-0.2 fF/um); matched devices interdigitated or common-centroid with dummies; differential halves mirror-symmetric and routed identically; one direction per metal; clocks kept off sensitive analog nodes; taps along every row; guard rings around sensitive blocks; pins on block edges with the schematic's names. Checklist: `references/layout-guidelines.md`.
- **Effort follows speed.** Generate and extract the fast blocks first (comparator, sampler, clock); their wire cap budget is ~10 % of the node cap. Slow blocks are about matching and area.
- **Area and matching are checked.** State an area budget per block before drawing. `python <aspice>/scripts/layout_audit.py LIB CELL --area-budget A --pairs-from tb.scs`.

## Layout is a generator, not a search (hard rule)

Drawing shapes and resimulating is a failed run even if the last iteration meets the spec above. Follow laygo2 (https://laygo2.github.io/overview.html): load the tech grid, generate PDK templates, place, route on tracks, pin, export. Here that is `lib/laygrid.py`. `AGENTS.md` is mandatory. Before inventing a structure, `python <aspice>/scripts/layout_search.py "..."`. Papers: Han et al., LAYGO, IEEE TCAS-I, March 2021 (DOI 10.1109/TCSI.2020.3046524); Guo et al., BAG3++, IEEE OJCAS 2025 (DOI 10.1109/OJCAS.2024.3502641).

1. **Search, then one floorplan.** Placement and matching: Hastings, *The Art of Analog Layout*, 2nd ed. (2006). Metal grid: Saint & Saint, *IC Mask Design* (2002), and LAYGO. Do not invent a style.
2. **PDK pcells only.** `laygrid.Template` of the kit's MOSFET, capacitor, and resistor. Never draw a device as rectangles.
3. **One Python generator per cell** (`layout_<cell>.py`): rows, dummies, centroid, then `tracks` and `connect`. Fix the script and re-run it. Do not patch the database.
4. **Metal is a grid.** One direction per layer, adjacent layers orthogonal, centerlines and pins on the measured pitch, Manhattan only, via arrays on supplies and tails. If the techfile has multi-pattern colors, a wire stays on one color.
5. **This ADC is a block, not a chip.** No bond pads, probe pads, pad ring, seal ring, or I/O ESD. Diffusion contacts and vias stay.
6. **Hand edits are final touches only**, after the generator is DRC-clean. A differential edit applies to both halves.
7. **Simulate to confirm the generator**, not to pick the next rectangle. One DRC, fast-leaf extract, one short top-level check, one long check. Never open an extracted netlist or a CDL: `python <aspice>/scripts/netbrief.py pex FILE`.

Ship bar: a designer who has laid out analog for decades would accept the block, and the extracted netlist meets the rule above.

## Search with fasteval, confirm in Maestro (rule)

A Maestro optimizer or sweep on a small analog setup spends seconds of CPU and about a minute of wall time per job:
Spectre license checkout takes 0.5-40 s and an NFS netlist parse up to 25 s. Any search past a few hundred points
uses **fasteval** instead. It re-runs Maestro's own netlisted decks through Spectre `paramset` batches and
re-evaluates Maestro's exprOutputs, so every output and penalty is Maestro's own. Code and setup:
`contrib/fasteval/` (read its README; site values come from env vars or the site file).

Measured on seven op amp candidates: each fasteval best re-run in a fresh Maestro run matched to all printed digits
at the same tolerances (worst case 0.009 dB of FoM); tight tolerances (reltol 1e-6) moved only an offset-dominated
FoM, by -0.9 to +0.33 dB. Throughput was about 19k points/h per host against 60-440 per Maestro session.

1. **Capture the template** from a Maestro interactive or local run whose point dirs still hold their netlists.
   Capture again after any schematic, testbench or output-expression change. A template freezes its corner values,
   so one template covers one supply/corner set.
2. **Check the objective before launching.** The objective output must exist in the template and a probe batch must
   give finite values. A template without it scores every point as a constant (one unattended search ran 174k
   points blind that way).
3. **Prove the run within 15 min:** finite objective values on real points. Zero scored means broken. Watch it on
   a timer.
4. **Re-solve every top point fresh** (`verify_top` / `fresh='auto'`) before trusting it. A batched DC solve starts
   from the previous point and can land in another DC state (a batch top of 248.11 dB re-solved to 214.6).
5. **A non-finite output in a constrained measure is a failure, not a skip.** A buffer that solved to its
   zero-current state gave PM = nan, the PM penalty dropped out, and the search climbed to a 30 degree buffer. Give
   self-biased benches a nodeset or start-up, and check every constraint output is finite at the start point.
6. **Respect the shared license pool.** Know your site's per-user Spectre seat cap, keep each parallel search
   well under it, never run `fasteval cleanup --all` while other searches are live, and clean host `/var/tmp`
   when runs end.
7. **Confirm in Maestro.** Every reported number and plot comes from a fresh Maestro run of the chosen point at
   sign-off tolerances. fasteval numbers are search results, never final.

Optima that cancel an offset to sub-uV are usually a knife-edge trim (one resistor grid step can cost 18 dB of
FoM). Report the sensitivity with the point and plan a post-extraction re-trim.

## Spend tokens and wall time on design, not on waiting (rule)

Block-level testbenches before the top level; one corner while iterating; short top-level checks (an ADC: <= 16 conversions) and one long run at the end; independent sims in parallel in the background; `scripts/netbrief.py` instead of raw netlists; one generator per cell, not one call per shape; screenshots only to judge a finished drawing. Order: schematic, opcheck, block tests, generator, fast-block verify, assemble, short top test, long test. `references/efficiency.md`.

## Pick the backend

| Situation | Use | Where |
|---|---|---|
| Hand formula check, textbook exercise, exploratory sweep, no Cadence | ngspice + PTM via `analog_spice` | Part 1 |
| An ADE / Spectre `.scs` netlist to read, edit, tune, re-export | `spectre_netlist`, `netlist_digest`, `spectre_to_ngspice` | Part 2 |
| Cadence on this machine, **no GUI needed** (read/check/netlist/simulate a cell, PSF, DRC/LVS) | `cadence as CD` - batch `virtuoso -nograph`, OCEAN, Spectre, Calibre | Part 3 |
| A **running Virtuoso** the user is looking at: draw/edit schematics, symbols, layout, set up ADE Maestro, CIW | `virtuoso-bridge` (SKILL daemon in that CIW) | Part 4 |
| **From another computer (Windows, laptop)**: simulate a netlist on a lab host with the real PDKs | `scripts/lab_run.py` (needs only Python + OpenSSH on the client) | `references/remote-lab-spectre.md` |
| Standalone Spectre netlist runs through the bridge, parallel sim jobs | the `spectre` skill | - |
| PDK scan, gm/ID charts, exporting a design to another Cadence machine | `pdk`, `plots`, `netlist_export` | `references/pdk-charts-export.md` |

**Which simulator answers which question.** If `CD.environment().has('spectre')`,
any number presented as a prediction for a real design comes from **Spectre +
the real PDK**. ngspice + PTM verifies hand formulas and runs on machines
without Cadence. Never present a PTM number as a gpdk045 prediction: at the same
W/L/bias PTM-45nm-HP passes 3-60x the gpdk045 current at L=45n and 0.7-1.5x at
L=180n-1u. The simulators agree with each other (same BSIM4 card: within 0.05%);
the models do not. A generic or textbook question with no PDK named stays on
ngspice + PTM, labelled as such.

## Setup

| Thing | Where |
|---|---|
| Python for aspice | any Python 3 with PySpice and ngspice. `lib/` is the directory next to this file |
| Virtuoso bridge | `virtuoso-bridge` on `PATH`. The package is vendored at `third_party/virtuoso-bridge-lite` (MIT) and used only if it is not already installed. Live-session notes: `references/virtuoso/` |
| Libraries | `<skill>/lib/`; models in `<skill>/models/` (empty -> `scripts/fetch_models.py`) |
| Cadence | `print(CD.doctor())`. Point it at a project with `$ASPICE_PROJECT`, `CD.use_project(name)`, or `cds_lib=` per call. Do not guess someone's home directory. Tool roots: `$ASPICE_EDA_ROOTS`, or a site file (`references/sites/`, `$ASPICE_SITE`) |
| Broken? | `scripts/analog_selftest.py` checks 13 groups against closed-form answers |

```python
import sys; sys.path.insert(0, 'lib')   # run from the aspice checkout; lib/ sits next to this file
from analog_spice import *              # analog design (import instead of PySpice: it patches two bugs)
import spectre_netlist as SN            # ADE netlist parse / edit / write
import netlist_digest as ND             # compact views of a big netlist
import spectre_to_ngspice as TR         # translate, simulate, tune, re-export
import netlist_export as NX, pdk, plots # export, PDK reading, design charts
import cadence as CD                    # headless Spectre, Virtuoso, OCEAN, Calibre
```

## Running Cadence on a shared lab

Heavy Cadence I/O on NFS stalls Virtuoso (starts of 15-60 min, processes stuck
in D state). Host names and kit paths are not in this file. They live in a site
file: copy `references/sites/example.env` to `~/.config/aspice/site.env` (used
automatically) or anywhere else and point `ASPICE_SITE` at it. Keep the site file
out of the repo.

1. Pick a fast idle host from `ASPICE_LAB_HOSTS`: time 20x `touch`+`stat`.
   Healthy is ~0.1 s total. A sick host must not run Cadence.
2. ssh shells often lack the Cadence PATH. Source the site's environment script
   before `virtuoso`, `spectre`, or `pvs`.
3. Simulate and run DRC/LVS on **local copies** (`/var/tmp/...`), not on
   NFS-hosted libraries; copy results back once.
4. Launch anything long fully detached: `(setsid nohup CMD > log 2>&1 < /dev/null &)`.
   Children of the agent shell die when the session moves hosts.
5. Many sims (corners, sweeps): one detached Python script per host that loops
   `CD.run_spectre` / `CD.simulate_cell` serially over `section=` values on the
   local copy. Do not fan out dozens of parallel Spectre jobs onto NFS.
6. From a machine without Cadence (Windows laptop), or for one accurate run:
   `python scripts/lab_run.py run deck.scs --accuracy high --verify` does steps
   1-4 for you and checks the answer against 10x tighter tolerances.
   Setup, PDK include lines, accuracy levels: `references/remote-lab-spectre.md`.
7. Never `kill -9` a Cadence process in D state, and never `pkill -f PATTERN`
   from a command line that contains PATTERN (it kills its own shell). Kill by PID.

---

# Part 1: analog design (ngspice)

## Workflow

1. **Bias it and prove the region.** `operating_point()`, then
   `op.check_saturation()`. Before computing anything else.
2. **Read small-signal parameters from the simulator** (`op.table()`), not from
   a square-law formula the model does not obey.
3. **Hand analysis** using those extracted gm / ro / gmb values.
4. **Simulate the same quantity** (AC gain, bandwidth, noise).
5. **Reconcile** with `Reconcile` and print the table. Investigate any
   disagreement - it is usually a missing gmb term, a device out of saturation,
   or a body effect that was forgotten.

## Quick reference

| Task | Call |
|---|---|
| Bias point + device regions | `op = operating_point(circuit)`; `op.check_saturation()` |
| gm, gmb, ro, gm/ID, gm*ro table | `op.table()` |
| One device | `d = op.devices['m1']`; `d.gm`, `d.ro`, `d.vdsat`, `d.region`, `d.gm_id` |
| Node voltage / source current | `op.v('out')`, `op.i('vdd')` |
| Input bias for a target output | `solve_bias(build_fn, 'out', 0.9, low, high)` |
| AC transfer function | `freq, data = ac(circuit)`; `data['out']` is complex |
| Gain, f_3dB, UGB, phase margin | `bode_summary(freq, data['out'])` |
| Noise + who causes it | `nz = noise(...)`; `noise_table(nz)` |
| DC sweep (I-V curves) | `dc_sweep(circuit, Vd=slice(0, 1.8, 0.01))` |
| Gain / Rin / Rout at once | `transfer_function(circuit, 'v(out)', 'vin')` |
| Transit frequency | `f_t(circuit, 'vg', 'vdd')` |
| Hand-vs-SPICE table | `r = Reconcile(); r.add('Av', sim, hand); r.report()` |
| Switch technology node | `circuit.include(tech('65nm'))` - models are always `nch`/`pch` |

## Choosing a device model

- **`tech('180nm')`** - BSIM3, fits most Razavi examples. Reports
  gm/gds/vth/vdsat but **no capacitances**.
- **`tech('65nm')`, `tech('45nm_hp')` and below** - BSIM4. Adds capacitances;
  use for short-channel and nanometer chapters.
- **A square-law `level=1` model** when the point is to verify a hand formula:
  it reproduces textbook equations to 10 significant figures, so any mismatch
  is the algebra, not the device physics.

PTM cards are academic and predictive, not a foundry PDK, and each is extracted
at its node's nominal length. Using L = 0.5 um on the 180 nm card (as Razavi
often does) is an extrapolation - fine for coursework, worth stating.

## Common mistakes

| Mistake | What happens | Fix |
|---|---|---|
| Assuming saturation | Gain off by 2-10x, silently | `op.check_saturation()` every time |
| `Vov = Vgs - Vth` as the saturation test | Wrong for short-channel devices | Compare `|Vds|` with the model's `d.vdsat` |
| fT from reported Cgs/Cgd | Overestimates >2x at 45 nm; ngspice reports intrinsic caps only | `f_t()`, which measures `|h21| = 1` |
| Current source as `100e-6 @ u_A` | Emits `0.0001A`; ngspice reads `A` as **atto**, giving 1e-22 A | Plain float, or `@u_uA`. `lint_netlist` catches it |
| Missing `ac_magnitude` on the input | AC analysis returns zeros | `SinusoidalVoltageSource(..., ac_magnitude=1@u_V)` |
| Comparing AC gain to a hand formula from the same gm | Circular; proves only topology | Add a DC finite difference - it never touches gm |
| Ignoring gmb | Tens of percent error when the source is off the bulk | Check `d.gmb`; zero only when Vbs = 0 |
| Single-frequency `.noise` | ngspice omits the per-device breakdown entirely | Sweep at least a decade |

---

# Part 2: Cadence ADE / Spectre netlists

## Never read a netlist raw

Start with the cheapest view and escalate only as needed. On a 5,000-line
netlist this is a 270x token reduction (83,825 tokens raw, 309 for a summary):

```python
nl = SN.parse_file('design.scs')
print(ND.outline(nl))       # hierarchy + counts, ~10 lines
print(ND.summary(nl))       # + parameters, analyses, devices, nets, ~50 lines
print(ND.device_rollup(nl)) # 500 identical fingers collapse to one row
```

Only then reach for detail: `ND.show_subckt(nl, 'amp')`,
`ND.net_report(nl, 'vout')`, `ND.grep(nl, 'pattern')`,
`ND.show_lines(nl, 400, 460)`.

## Quick reference

| Task | Call |
|---|---|
| Parse | `nl = SN.parse_file(path)` / `SN.parse_netlist(text)` |
| Cheapest overview | `ND.outline(nl)` |
| Full digest | `ND.summary(nl)` |
| Collapse repeated devices | `ND.device_rollup(nl)` |
| Everything on one net | `ND.net_report(nl, 'vout')` |
| Find floating nodes | `ND.find_dangling(nl)` |
| Raw fragment | `ND.show_subckt(nl, name)`, `ND.show_lines(nl, a, b)` |
| Search | `ND.grep(nl, pattern)` |
| Edit a parameter | `SN.set_param(nl, 'Wn', '4u')` |
| Edit an instance | `SN.set_instance_param(nl, 'M0', 'w', '4u')` |
| Find devices | `SN.find_instances(nl, master='nch')` |
| Re-export | `SN.write_netlist(nl)` |
| Confirm an edit did only what was intended | `ND.diff_digest(before, after)` |

**Round-trip is guaranteed.** `write_netlist(parse_netlist(text))` is
byte-identical, and an edit changes only the affected line. That is what makes
re-exporting a configured ADE netlist safe.

## Simulate and tune a netlist

`spectre_to_ngspice` closes the loop: read an ADE netlist, hit a target, export
a configured one.

| Task | Call |
|---|---|
| Spectre IR to an ngspice deck | `tr = translate(nl)`; read `tr.warnings` and `tr.unsupported` |
| Simulate a netlist or deck | `simulate(nl_or_deck)` |
| Hit a target by moving a knob | `tune(nl, knobs, targets)` |
| Write the result back | `apply_tuned(nl, knobs)`, then `SN.write_netlist(nl)` |

Always read `tr.unsupported`. `stb`, `pss`, `xf`, `pz`, `sp` and `montecarlo`
have no ngspice equivalent, so they are listed there rather than silently
replaced with something that looks like an answer. `tune` reports the closest
value it reached and says plainly when a target was not met.

## Spectre gotchas that cause silent wrong answers

- **`simulator lang=spectre` / `lang=spice` switches mid-file.** SPICE dot-cards
  read in spectre mode become garbage. The parser tracks this.
- **`M` means mega in Spectre and milli in SPICE** - a silent 1e9 error.
- **Trailing `A` is atto and `F` is femto in ngspice**, not amp and farad.
- **`include ... section=tt`** picks a corner; a missing section changes results
  without any error. ADE defaults gpdk045 to `section=mc`.
- **`gnd` is not ground in Spectre.** Only node `0` is; a net named `gnd` floats
  (seen in a real ADE run: `gnd` at 0.348 V). ngspice grounds `gnd` silently, so
  the translator renames it `gnd_net` and warns. `gnd!` via `global` is separate.
- **ADE parenthesizes literals:** `w=(245.1u)`, `m=(1)`, `r=(1M)`. The translator
  unwraps them and rewrites suffixes inside expressions (`(1M)` was once emitted
  as `{(1M)}` = 1 milliohm in ngspice).

`references/ade-netlist-errors.md` catalogues these with symptoms, detection
and fixes. `references/spectre-syntax.md` is the syntax lookup table.

---

# Part 3: Cadence on this machine, headless

Every call runs in its own scratch workdir (`ASPICE_WORKDIR`) with a `cds.lib`
that INCLUDEs the user's. Cellviews open read-only; schCheck, edits, builds and
stream-in act on a copy in `aspice_scratch`. OCEAN's project dir is redirected
away from `~/simulation`. `edit_instance_params` refuses a user library unless
`allow_write=True` - pass that only when the user asks to change their design.

| Task | Call |
|---|---|
| What is installed / licensed / which cds.lib | `print(CD.doctor())` |
| Libraries, cells, views (no Virtuoso needed) | `CD.read_cds_lib()`, `CD.library_cells(path)` |
| Read a schematic: pins, instances, CDF params, nets | `s = CD.schematic(lib, cell)`; `s.summary()`, `s.floating_nets()` |
| schCheck (on a copy) | `CD.check_schematic(lib, cell)` |
| Read a layout: bbox, lpp shape counts, labels, pins | `CD.layout(lib, cell)` |
| Schematic -> Spectre netlist (OCEAN) | `CD.netlist_cell(lib, cell, section='tt', analyses='dcOp dc\n')` |
| Schematic -> netlist -> Spectre -> results | `r = CD.simulate_cell(lib, cell, analyses=..., design_vars={...})` |
| Run any Spectre netlist (path, text, IR) | `r = CD.run_spectre(nl)`; `r.summary()` |
| Results | `r.op()['vout']`, `r.wave('ac', 'vout')`, `r.devices()['NM0']['gm']`, `r.device_table()` |
| Saturation check from Spectre | `print(r.device_table())` - region, gm/Id, gm*ro, Vds-Vdsat |
| Edit a design and re-verify | `cl = CD.copy_cell(lib, cell)`; `CD.edit_instance_params(CD.SCRATCH_LIB, cell, {'M0': {'w': '2u'}}, cds_lib=cl)`; `CD.simulate_cell(CD.SCRATCH_LIB, cell, ..., cds_lib=cl)` |
| Throwaway netlist test only (labels on every pin; never a cell anyone will read) | `cl = CD.build_schematic(cell, [(name, lib, cell, params, {term: net}), ...], pins=[...])` |
| ADE/Maestro history | `CD.ade_runs()`; `CD.read_psf_dir(psf)`; transients in PSF XL: `CD.read_ade_waveform(psf, 'tran', ['VOUT'])` |
| Real-PDK device data | `CD.spectre_probe(model_file, 'g45n1svt', w=, l=, vgs=, vds=, sweep_vgs=(0, 1, .01))`; `pdk.probe` routes here for Spectre-dialect kits |
| Spectre vs ngspice on one deck | `CD.format_cross_check(CD.cross_check(text))` |
| GDS out / in | `CD.stream_out(lib, cell)`; `CD.stream_in(gds, tech_lib=...)` (layer map found or generated) |
| DRC / LVS (on copies) | `CD.calibre_drc(gds, top, deck)`; `CD.calibre_lvs(gds, top, src_netlist, deck)`; existing reports: `CD.parse_drc_summary`, `CD.parse_lvs_report` |
| Raw SKILL | `CD.run_skill('printf("ASPICE|K|%s\\n" ...)')` - results come back as `records` |

Workflow for a design question on this machine: `doctor` once -> `schematic`
(+ `check_schematic`) -> `simulate_cell` with the real PDK -> `device_table` to
prove regions -> hand analysis from Spectre's gm/gds -> `Reconcile`. To change
the design: copy, edit, re-simulate, compare; touch the user's library only on
explicit request. `references/cadence-headless.md` has the tool behaviours this
depends on (OCEAN, PSF XL, `$PDK_DIR`, layer maps, SKILL pitfalls).

---

# Part 4: a live Virtuoso session (virtuoso-bridge)

Use when the user has Virtuoso open and wants to see the result there, or the
operation needs the GUI (Maestro setup, drawn schematics, window captures).
Python runs on the client; SKILL runs inside the selected Virtuoso process.

**Connect.** `virtuoso-bridge status`; then a harmless `virtuoso-bridge eval '1+2'`.
If the daemon is not loaded, give the user the exact `load("...")` line to paste
into the CIW. First connection or a changed target: `references/virtuoso/connection.md`.

**Smallest interface first.** One-off SKILL: `virtuoso-bridge eval 'EXPR'`,
`eval --stdin`, `load FILE.il`. Structured: `client.schematic`, `.symbol`,
`.layout`, `.library`, `.maestro`. Anything else: `client.execute_skill(...)`.
Raw SKILL is a supported escape hatch, not a failure.

**Rules that have cost hours when skipped:**

- **Modal dialogs freeze the SKILL socket.** Stream-out completion, "Save
  Changes?", license prompts: every later call hangs (in our agent benchmark, until
  the 1800 s MCP timeout, 60-150 min lost per trial). Prefer non-interactive
  forms of the call, and before popup-prone operations or any timeout recovery
  read `references/virtuoso/shared-ciw-dialogs.md`. Leave unknown dialogs to the
  user; never press Enter/Cancel blindly, never resubmit or restart the daemon
  to unblock a wait. To see what is blocking, capture the screen over
  SSH/X11 (`troubleshooting.md`) and show the user.
- **A library added to `cds.lib` is invisible until `ddUpdateLibList()` succeeds.** The refresh aborts
  ("Update Lib List ... aborted", then "Unable to find the master file for LIB/CELL/schematic") while any
  cellview from a library that was removed from `cds.lib` is still open. Close those windows and purge the
  cellviews, then refresh:
  `foreach(w hiGetWindowList() when(w~>cellView && w~>cellView~>libName == "OLD" hiCloseWindow(w)))
  foreach(cv dbGetOpenCellViews() when(cv~>libName == "OLD" dbPurge(cv))) ddUpdateLibList()`
- **Verify before calling.** Check SKILL signatures against the installed
  Cadence docs (`references/virtuoso/local-docs.md`) and read real cell pins and
  CDF parameters before placing. `nf` vs `fingers` vs `w` are PDK-specific.
- **`create()` only for a new cell; `modify()` for an existing one.** Creation is
  not permission to delete a cell first. Read back connectivity and parameters,
  check and save, then netlist. For PDK devices run the CDF callbacks.
- **Simulate the saved schematic,** never a hand-written netlist standing in for
  it. For GUI-equivalent results keep the netlist, models, corner and options.
- **Drawn schematics: see the hard rule at the top of this file.** Load `lib/schdraw.il` in the CIW
  (`virtuoso-bridge load <aspice>/lib/schdraw.il`), read `references/schematic-drawing.md`, and draw each sheet
  with `aspPlace` / `aspWire` (or `schematic_create_wire_between_instance_terms`, `"draw"`), never the autorouter.
  This overrides the label-only examples in `references/virtuoso/` (`add_net_label_to_transistor`,
  `schematic_label_instance_term`, `schematic_create_net_stub`, "No wires" in `schematic-recreation.md`).

| Operation | Reference (`references/virtuoso/`) |
|---|---|
| CLI/Python calls, file transfer, CIW output | `client-basics.md` |
| **Drawing a schematic (read first)** | `references/schematic-drawing.md` (not in `virtuoso/`), then `lib/schlint.py` to check |
| Schematic edit, readback, CDF callbacks | `schematic-python-api.md`, `schematic-skill-api.md` |
| Recreate / import a schematic | `schematic-recreation.md`, `schematic-manifest-import.md` |
| Symbols | `symbol-python-api.md` |
| Layout, vias, GDS | `layout-python-api.md`, `layout-skill-api.md` |
| Libraries, tech binding | `library-python-api.md` |
| Maestro setup, runs, results | `maestro-python-api.md`, `maestro-skill-api.md`, `simulation-flow.md` |
| Netlisting without Maestro | `netlist.md`, `batch-netlist-si.md` |
| Cellview files, locks | `cellview-on-disk-layout.md` |
| SOS, SKILL Finder | `sos-python-api.md`, `skill-finder-python-api.md` |
| Errors, stalls, connection | `troubleshooting.md` |

Read only the branch you need. Examples are in the bridge repo, `examples/01_virtuoso`, not a path on one machine.

---

## Verification

Offline (no Cadence): `python scripts/offline_loop.py` plus the eight suites
(`analog_selftest test_parser test_digest test_integration test_translate
test_export test_pdk_plots offline_loop`). Parsing, digesting and editing are
exact and round-trip byte-identically; numbers are checked against closed-form
hand analysis, not golden files.

On a Cadence machine: `python scripts/test_cadence.py` (31 live checks: Spectre
vs closed form, `gnd`/`(1M)` semantics, Spectre-vs-ngspice on one BSIM4 card,
gpdk045 probe, build/read/schCheck/edit/netlist/simulate a schematic, draw a
layout and catch DRC width/spacing) and `python scripts/cadence_loop.py` (your
own data: re-runs recent ADE points and compares with the stored PSF, schChecks
those cells, DRC/LVS with `--gds`). Measured on a university lab install (IC23.1,
Spectre 23.1, Calibre 2021.1, gpdk045 v6.0): 381 unique ADE netlists parse,
round-trip and translate; ADE re-runs match stored results to 3e-16 V.

Still not covered: `spiceIn` (use `build_schematic` instead), Monte Carlo /
`stb` / `pss` result post-processing beyond raw PSF, PEX, and PVS (gpdk045's
own DRC/LVS decks are PVS, not Calibre). `export_package` still records
`verified_locally: False`: on this machine verify the export by building it
with `build_schematic` and simulating it in Spectre.

## References

- `references/pdk-charts-export.md` - PDK scan/probe, gm/ID and other design charts, netlist export package
- `references/remote-lab-spectre.md` - simulating on a lab host from Windows or any other computer; PDK include lines; accuracy levels
- `references/cadence-headless.md` - how the headless backend works, and the tool behaviours it works around
- `references/virtuoso/` - virtuoso-bridge API notes, copied into this repo (MIT). The installed package wins if it disagrees.
- `references/ade-netlist-errors.md` - Spectre failure catalogue; `references/spectre-syntax.md` - syntax table
- `references/pyspice-cookbook.md` - PySpice recipes and patched bugs; `references/razavi-map.md` - chapter map
- `examples/` - runnable verified scripts; `corpus/` - 19 ADE netlists with ground truth
