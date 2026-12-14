"""Batch search driver on top of FastEval: CMA-ES (default) or random + local search, maximizing a Maestro
output (default FoM_dB, which already carries the opt_*.il penalties).

    python3 -m fasteval.search SPEC.json

SPEC.json:
{
  "template": "/path/to/tpl_<cand>",
  "hosts": ["host1", "host2"],
  "vars": {"ahuja_win": ["10u", "60u", "0.25u"], "VDD": [0.95, 1.2, 0.01]},   # [lo, hi, step or null]
  "start": {"ahuja_win": "30u", "VDD": 1.0},     # optional (default: template values, clipped to the box)
  "fixed": {"su_w4": "2u"},                       # optional, sent with every point
  "objective": "FoM_dB",  "method": "cma",  "batch": 1024,  "budget": 4000,  "sigma0": 0.15,
  "seed": 1,  "log": "/path/to/<cand>_fe_search.jsonl",
  "conc": 96,  "fresh": "none",  "verify_top": 16
}
fresh "none" (fast) runs every deck batched; at the end the best verify_top distinct points are re-run with
fresh "all" (each point its own Spectre run, i.e. exactly Maestro's DC behaviour) and the verified best is
reported. Use fresh "auto" to run the nodeset decks (e.g. open-loop or buffer benches) fresh during the whole search.
Every evaluated point goes to the log (one JSON line: point, objective, the main outputs). The best point is
printed as an OPT_START list ready for a Maestro V run. Ctrl-C / SIGTERM stops after the current batch
(workers clean their /var/tmp dirs themselves).
"""
import json
import math
import signal
import sys
import time

import numpy as np

from .calc import si_float
from .pool import FastEval

BAD = -1e4
KEEP = ['FoM_dB', 'FoM_raw', 'PM_deg', 'P_total', 'dVOUT', 'Vn_int', 'Area_um2', 'VOUT_T0', 'VOUT_final',
        'A0_dB', 'A0_dB@T_m30', 'A0_dB@T_120', 'bad_regions', 'bad_regions@T_m30', 'bad_regions@T_120', 'PM_buf']


class Space:
    def __init__(self, spec, tpl_vars):
        self.names = list(spec['vars'])
        self.lo = np.array([si_float(spec['vars'][n][0]) for n in self.names])
        self.hi = np.array([si_float(spec['vars'][n][1]) for n in self.names])
        self.step = np.array([si_float(spec['vars'][n][2]) if len(spec['vars'][n]) > 2 and
                              spec['vars'][n][2] not in (None, 0, '0') else 0.0 for n in self.names])
        st = dict(spec.get('start') or {})
        x0 = []
        for n, lo, hi in zip(self.names, self.lo, self.hi):
            v = st.get(n, tpl_vars.get(n))
            try:
                v = si_float(v)
            except (TypeError, ValueError):
                v = (lo + hi) / 2
            x0.append(min(hi, max(lo, v)))
        self.x0 = np.array(x0)

    def to_u(self, x):
        return (x - self.lo) / (self.hi - self.lo)

    def to_x(self, u):
        x = self.lo + np.clip(u, 0, 1) * (self.hi - self.lo)
        q = self.step > 0
        x[q] = self.lo[q] + np.round((x[q] - self.lo[q]) / self.step[q]) * self.step[q]
        return np.clip(x, self.lo, self.hi)

    def point(self, x, fixed):
        p = dict(fixed)
        for n, v in zip(self.names, x):
            p[n] = float('%.6g' % v)
        return p


class CMA:
    """Plain (mu/mu_w, lambda) CMA-ES in [0,1]^n."""

    def __init__(self, m0, sigma, lam, seed):
        n = len(m0)
        self.n, self.m, self.sigma, self.lam = n, np.array(m0, float), sigma, lam
        self.rng = np.random.default_rng(seed)
        mu = lam // 2
        w = np.log(mu + 0.5) - np.log(np.arange(1, mu + 1))
        self.w = w / w.sum()
        self.mu, self.mueff = mu, 1 / np.sum(self.w ** 2)
        self.cc = (4 + self.mueff / n) / (n + 4 + 2 * self.mueff / n)
        self.cs = (self.mueff + 2) / (n + self.mueff + 5)
        self.c1 = 2 / ((n + 1.3) ** 2 + self.mueff)
        self.cmu = min(1 - self.c1, 2 * (self.mueff - 2 + 1 / self.mueff) / ((n + 2) ** 2 + self.mueff))
        self.damps = 1 + 2 * max(0, math.sqrt((self.mueff - 1) / (n + 1)) - 1) + self.cs
        self.pc, self.ps = np.zeros(n), np.zeros(n)
        self.C = np.eye(n)
        self.chin = math.sqrt(n) * (1 - 1 / (4 * n) + 1 / (21 * n * n))

    def ask(self):
        d, B = np.linalg.eigh(self.C)
        self.D, self.B = np.sqrt(np.maximum(d, 1e-20)), B
        z = self.rng.standard_normal((self.lam, self.n))
        self.y = z @ (B * self.D).T
        return self.m + self.sigma * self.y

    def tell(self, u, f):
        """u: the asked points (possibly clipped), f: objective (larger is better)."""
        order = np.argsort(-np.asarray(f))[:self.mu]
        y = (np.asarray(u)[order] - self.m) / self.sigma
        yw = self.w @ y
        self.m = self.m + self.sigma * yw
        invsq = self.B @ np.diag(1 / self.D) @ self.B.T
        self.ps = (1 - self.cs) * self.ps + math.sqrt(self.cs * (2 - self.cs) * self.mueff) * invsq @ yw
        hs = np.linalg.norm(self.ps) / math.sqrt(1 - (1 - self.cs) ** 2) / self.chin < 1.4 + 2 / (self.n + 1)
        self.pc = (1 - self.cc) * self.pc + hs * math.sqrt(self.cc * (2 - self.cc) * self.mueff) * yw
        self.C = ((1 - self.c1 - self.cmu) * self.C + self.c1 * np.outer(self.pc, self.pc) +
                  self.cmu * (y.T * self.w) @ y)
        self.sigma *= math.exp((self.cs / self.damps) * (np.linalg.norm(self.ps) / self.chin - 1))
        self.sigma = min(self.sigma, 0.5)


def run(spec):
    fe = FastEval(spec['template'], spec['hosts'], conc=spec.get('conc', 96), fresh=spec.get('fresh', 'none'),
                  chunk_max=spec.get('chunk_max', 640))
    sp = Space(spec, fe.tpl['variables'])
    fixed = spec.get('fixed', {})
    obj = spec.get('objective', 'FoM_dB')
    lam = int(spec.get('batch', 1024))
    budget = int(spec.get('budget', 4000))
    method = spec.get('method', 'cma')
    rng = np.random.default_rng(spec.get('seed', 1))
    logf = open(spec['log'], 'a') if spec.get('log') else None
    stop = {'flag': False}

    def on_sig(*_):
        stop['flag'] = True
        print('[search] stop requested; finishing the current batch', flush=True)
    signal.signal(signal.SIGTERM, on_sig)
    signal.signal(signal.SIGINT, on_sig)

    best = (-math.inf, None, None)
    n_done, t0 = 0, time.time()
    cma = CMA(sp.to_u(sp.x0), spec.get('sigma0', 0.15), lam, spec.get('seed', 1)) if method == 'cma' else None
    first = True
    hist = []
    while n_done < budget and not stop['flag']:
        if cma:
            U = np.clip(cma.ask(), 0, 1)
            if first:
                U[0] = sp.to_u(sp.x0)
        else:   # random + local: half around the best, half uniform
            k = lam // 2
            c = sp.to_u(best[2]) if best[2] is not None else sp.to_u(sp.x0)
            U = np.vstack([np.clip(c + rng.normal(0, spec.get('sigma0', 0.15) * 0.5, (k, len(sp.names))), 0, 1),
                           rng.random((lam - k, len(sp.names)))])
            if first:
                U[0] = sp.to_u(sp.x0)
        first = False
        X = [sp.to_x(u) for u in U]
        rows = fe.eval([sp.point(x, fixed) for x in X])
        f = []
        for x, r in zip(X, rows):
            v = r.get(obj)
            v = v if isinstance(v, float) and math.isfinite(v) else BAD
            f.append(v)
            hist.append((v, x))
            if v > best[0]:
                best = (v, r, x)
            if logf:
                logf.write(json.dumps({'t': round(time.time() - t0, 1), 'obj': v, 'point': r['_point'],
                                       'out': {k: r.get(k) for k in KEEP if k in r}}) + '\n')
        if logf:
            logf.flush()
        if cma:
            cma.tell(U, f)
        n_done += len(X)
        el = time.time() - t0
        print('[search] %d/%d points, %.0f s, %.0f pts/h, batch best %.3f, overall best %s = %.4f%s' % (
            n_done, budget, el, n_done / el * 3600, max(f), obj, best[0],
            ', sigma %.3g' % cma.sigma if cma else ''), flush=True)
        if cma and cma.sigma < 1e-4:
            print('[search] converged (sigma < 1e-4)')
            break
    nver = int(spec.get('verify_top', 16))
    if nver and fe.fresh != 'all' and hist:
        # re-check the best distinct points with every nodeset deck solved fresh (exact Maestro DC behaviour)
        seen, top = set(), []
        for v, x in sorted(hist, key=lambda t: -t[0]):
            key = tuple(np.round(x, 15))
            if key not in seen:
                seen.add(key)
                top.append(x)
            if len(top) >= nver:
                break
        fe2 = FastEval(spec['template'], spec['hosts'], conc=spec.get('conc', 96), fresh='all')
        rows = fe2.eval([sp.point(x, fixed) for x in top])
        print('\n[search] verification of the top %d with fresh DC solves (fresh=all):' % len(top))
        best = (-math.inf, None, None)
        for x, r in zip(top, rows):
            v = r.get(obj)
            v = v if isinstance(v, float) and math.isfinite(v) else BAD
            print('   %s = %.4f' % (obj, v))
            if logf:
                logf.write(json.dumps({'verified': True, 'obj': v, 'point': r['_point'],
                                       'out': {k: r.get(k) for k in KEEP if k in r}}) + '\n')
            if v > best[0]:
                best = (v, r, x)
    if best[1] is not None:
        r = best[1]
        print('\nbest %s = %.4f' % (obj, best[0]))
        print('  ' + ' '.join('%s=%.5g' % (k, r[k]) for k in KEEP if isinstance(r.get(k), float)))
        print('OPT_START = \'(%s)' % ' '.join('("%s" "%s")' % (k, _fmt(v)) for k, v in r['_point'].items()))
    return best


def _fmt(v):
    if isinstance(v, str):
        return v
    for s, m in (('u', 1e-6), ('n', 1e-9), ('p', 1e-12), ('f', 1e-15)):
        if abs(v) < 1e-3 and abs(v) >= m:
            return '%.6gu' % (v / 1e-6) if s == 'u' else '%.6g%s' % (v / m, s)
    return '%.6g' % v


def main(argv=None):
    argv = argv or sys.argv[1:]
    run(json.load(open(argv[0])))


if __name__ == '__main__':
    main()
