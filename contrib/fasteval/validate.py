"""Re-run design points of an existing Maestro run with fasteval and compare every output with Maestro's.

    python3 -m fasteval.validate TEMPLATE --resdir <.../results/maestro/RUN> [--dp 21 42 39 | --top 3]
                                 --hosts host1 [--keep]

Points come from the run's .rdb (nominal design-variable values); Maestro's values from the same .rdb.
Pass criterion (task spec): |dFoM_dB| <= 0.05 dB and every FoM term within 1 %.
"""
import argparse
import math
import os
import shutil
import sqlite3
import sys
import tempfile

from . import template as TP
from .pool import FastEval

TERMS = ['FoM_dB', 'FoM_raw', 'PM_deg', 'P_total', 'dVOUT', 'Vn_int', 'Area_um2', 'VOUT_T0', 'VOUT_final',
         'A0_dB', 'bad_regions']


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def read_rdb(resdir):
    rdb = TP.rdb_for(resdir)
    tmp = tempfile.mktemp(suffix='.rdb')
    shutil.copy(rdb, tmp)
    c = sqlite3.connect(tmp)
    vals = c.execute('select p.designPointNumber, ifnull(co.name, ""), r.name, cast(rv.value as text) '
                     'from resultValue rv join result r on r.resultID = rv.resultID join point p on '
                     'p.pointID = rv.pointID left join corner co on co.cornerID = p.cornerID').fetchall()
    pars = c.execute('select p.designPointNumber, pa.name, cast(pv.value as text) from parameterValue pv join '
                     'parameter pa on pa.parameterID = pv.parameterID join point p on p.pointID = pv.pointID '
                     'left join corner co on co.cornerID = p.cornerID where ifnull(co.name, "") = ""').fetchall()
    c.close()
    os.remove(tmp)
    out, par = {}, {}
    for dp, cn, name, v in vals:
        out.setdefault(dp, {})[name if not cn else '%s@%s' % (name, cn)] = num(v)
    for dp, name, v in pars:
        par.setdefault(dp, {})[name] = v
    return out, par


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('template')
    ap.add_argument('--resdir', required=True)
    ap.add_argument('--dp', type=int, nargs='*')
    ap.add_argument('--top', type=int, default=3)
    ap.add_argument('--hosts', nargs='+', required=True)
    ap.add_argument('--conc', type=int, default=28)
    ap.add_argument('--repeat', type=int, default=1, help='evaluate each point N times in the batch')
    ap.add_argument('--keep', action='store_true')
    ap.add_argument('--fresh', default='auto', choices=['auto', 'none', 'all'])
    ap.add_argument('--chunk-max', type=int, default=64)
    a = ap.parse_args(argv)
    mae, par = read_rdb(a.resdir)
    dps = a.dp or [dp for _, dp in sorted(((v.get('FoM_dB'), dp) for dp, v in mae.items()
                                           if v.get('FoM_dB') is not None), reverse=True)[:a.top]]
    fe = FastEval(a.template, a.hosts, conc=a.conc, keep=a.keep, fresh=a.fresh, chunk_max=a.chunk_max)
    pts = []
    for dp in dps:
        p = {k: v for k, v in par[dp].items() if k in fe.known and k != 'temperature'}
        pts += [p] * a.repeat
    rows = fe.eval(pts)
    worst = {'dFoM': 0.0, 'rel': 0.0}
    names = sorted({k for dp in dps for k in mae[dp]}, key=lambda k: (k.split('@')[0] not in TERMS,
                                                                       TERMS.index(k.split('@')[0])
                                                                       if k.split('@')[0] in TERMS else 0, k))
    for n, dp in enumerate(dps):
        print('\n=== design point %d' % dp)
        print('%-22s %16s %16s %12s %9s' % ('output', 'Maestro', 'fasteval', 'diff', 'rel %'))
        for r in range(a.repeat):
            row = rows[n * a.repeat + r]
            for k in names:
                m, f = mae[dp].get(k), row.get(k)
                if m is None and f is None:
                    continue
                d = (f - m) if (m is not None and f is not None) else None
                rel = abs(d) / abs(m) * 100 if d is not None and m else (0.0 if d == 0 else None)
                if r == 0 or (d is not None and abs(d) > 0):
                    print('%-22s %16.8g %16.8g %12.3g %9s' % (k, m if m is not None else math.nan,
                          f if f is not None else math.nan, d if d is not None else math.nan,
                          '%.4f' % rel if rel is not None else '-'))
                base = k.split('@')[0]
                if d is not None:
                    if base == 'FoM_dB':
                        worst['dFoM'] = max(worst['dFoM'], abs(d))
                    if base in ('PM_deg', 'P_total', 'dVOUT', 'Vn_int', 'Area_um2') and rel is not None:
                        worst['rel'] = max(worst['rel'], rel)
            if row.get('_errors'):
                print('  errors:', row['_errors'])
    print('\nworst |dFoM_dB| = %.4f dB, worst FoM-term rel diff = %.4f %%  -> %s' % (
        worst['dFoM'], worst['rel'], 'PASS' if worst['dFoM'] <= 0.05 and worst['rel'] <= 1.0 else 'FAIL'))
    st = fe.last_stats
    print('throughput: %d points in %.1f s wall (%.0f points/h on %d host(s))' % (
        st['n'], st['wall'], st['points_per_hour'], len(a.hosts)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
