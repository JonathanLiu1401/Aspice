"""Python API: evaluate many design points on a pool of lab hosts.

    from fasteval import FastEval
    fe = FastEval('/path/to/template', hosts=['host1', 'host2'])
    rows = fe.eval([{'ahuja_win': '30u', 'VDD': 1.0}, ...])   # -> list of dicts (flat metrics)

Each row: every Maestro output at the nominal corner under its own name (FoM_dB, PM_deg, ...), corner values as
NAME@CORNER (A0_dB@T_m30), plus '_ok' (FoM_dB is a number), '_errors' and '_point'.

Per call: the points are cut into chunks; each host gets its chunks in one manifest and one detached worker
(ssh, setsid nohup); the worker runs ~conc Spectre processes from /var/tmp and writes chunk_<id>.json into the run
dir on NFS. The run dir is removed after the results are read (keep=True keeps it).
"""
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import time
import uuid

from . import template as TP

HERE = os.path.dirname(os.path.abspath(__file__))


def _site(key, default=''):
    """Env var first, then the aspice site file (lib/site_env.py), else default."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        sys.path.insert(0, os.path.expanduser('~/.claude/skills/aspice/lib'))
        import site_env
        return site_env.get(key, default)
    except Exception:
        return default


# Shared (NFS) dir every host can read and write; one small JSON per chunk lands here.
RUNROOT = os.path.expanduser(_site('FASTEVAL_RUNROOT', '~/fasteval/runs'))
DOMAIN = _site('ASPICE_LAB_DOMAIN', '')


def fqdn(h):
    return h if '.' in h else h + DOMAIN


def ssh(host, cmd, timeout=60):
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', fqdn(host), cmd],
                          capture_output=True, text=True, timeout=timeout)


def flatten(values, errors, point):
    row = {}
    for corner, vals in values.items():
        for k, v in vals.items():
            row[k if corner == TP.NOMINAL else '%s@%s' % (k, corner)] = v
    fom = row.get('FoM_dB')
    row['_ok'] = isinstance(fom, float) and math.isfinite(fom)
    row['_errors'] = errors
    row['_point'] = point
    return row


class FastEval:
    def __init__(self, template, hosts, conc=96, chunk_max=640, timeout=14400, runroot=RUNROOT, keep=False,
                 verbose=True, fresh='auto'):
        self.template = os.path.abspath(template)
        self.tpl = TP.load(self.template)
        self.hosts = list(hosts)
        self.conc = conc
        self.chunk_max = chunk_max
        self.timeout = timeout
        self.runroot = runroot
        self.keep = keep
        self.verbose = verbose
        self.fresh = fresh   # 'auto': decks with nodesets run one point per Spectre (exact); 'none'; 'all'
        self.last_stats = {}
        known = set()
        for d in self.tpl['decks']:
            known.update(k for k, _ in d['params'])
        self.known = known

    def log(self, *a):
        if self.verbose:
            print('[fasteval]', *a, flush=True)

    def _plan(self, n):
        ndeck = len(self.tpl['decks'])
        per_host = max(1, self.conc // ndeck)          # chunks a host can run at once
        slots = len(self.hosts) * per_host                 # chunks running at once over all hosts
        nchunks = max(1, min(n, slots * math.ceil(n / (slots * self.chunk_max))))
        size = math.ceil(n / nchunks)
        return [list(range(i, min(n, i + size))) for i in range(0, n, size)]

    def eval(self, points):
        """points: list of {var: value} (numbers or SI strings like '0.5u'). Returns list of flat dict rows."""
        if not points:
            return []
        for p in points:
            bad = [k for k in p if k not in self.known]
            if bad:
                raise KeyError('unknown design variables %s (template has %s)' % (bad, sorted(self.known)))
        runid = time.strftime('%m%d%H%M%S') + '_' + uuid.uuid4().hex[:6]
        rundir = os.path.join(self.runroot, runid)
        os.makedirs(rundir)
        chunks = self._plan(len(points))
        assign = {h: [] for h in self.hosts}
        for i, idx in enumerate(chunks):
            assign[self.hosts[i % len(self.hosts)]].append({'id': i, 'points': [points[j] for j in idx]})
        t0 = time.time()
        launched = {}
        for h, chs in assign.items():
            if not chs:
                continue
            man = {'runid': runid, 'rundir': rundir, 'template': self.template, 'chunks': chs,
                   'conc': self.conc, 'timeout': min(self.timeout, 2400),  # per-Spectre limit; batch deadline is self.timeout
                   'keep_local': self.keep, 'fresh': self.fresh}
            mp = os.path.join(rundir, 'manifest_%s.json' % h.split('.')[0])
            with open(mp, 'w') as f:
                json.dump(man, f)
            logp = os.path.join(rundir, 'worker_%s.log' % h.split('.')[0])
            cmd = 'setsid nohup python3 %s %s > %s 2>&1 < /dev/null &' % (
                shlex.quote(os.path.join(HERE, 'worker.py')), shlex.quote(mp), shlex.quote(logp))
            r = ssh(h, cmd)
            if r.returncode != 0:
                raise RuntimeError('ssh %s failed: %s' % (h, r.stderr[-300:]))
            launched[h] = [c['id'] for c in chs]
        self.log('run %s: %d points, %d chunks of <=%d, hosts %s' % (
            runid, len(points), len(chunks), max(len(c) for c in chunks), ','.join(launched)))
        got = {}
        deadline = t0 + self.timeout + 300
        last_alive = time.time()
        gone_since = {}     # host -> first time its pid file was seen missing with chunks still unread
        while len(got) < len(chunks):
            for i in range(len(chunks)):
                if i in got:
                    continue
                p = os.path.join(rundir, 'chunk_%d.json' % i)
                if os.path.exists(p):
                    try:
                        with open(p) as f:
                            got[i] = json.load(f)
                    except (ValueError, OSError):
                        continue
            if len(got) == len(chunks):
                break
            if time.time() > deadline:
                raise TimeoutError('fasteval run %s timed out (%d/%d chunks)' % (runid, len(got), len(chunks)))
            if time.time() - last_alive > 60:     # a worker that died without writing its chunks
                last_alive = time.time()
                for h, ids in launched.items():
                    if all(i in got for i in ids):
                        continue
                    pid = os.path.join(rundir, 'worker_%s.pid' % h.split('.')[0])
                    if os.path.exists(pid) or time.time() - t0 <= 900:
                        gone_since.pop(h, None)
                        continue
                    # The worker is gone. Its last chunk files may still be in flight on NFS, or may have been
                    # read half-written above. Keep re-reading for 5 minutes before declaring them lost.
                    first = gone_since.setdefault(h, time.time())
                    if time.time() - first > 300:
                        logp = os.path.join(rundir, 'worker_%s.log' % h.split('.')[0])
                        tail = open(logp).read()[-1500:] if os.path.exists(logp) else ''
                        raise RuntimeError('worker on %s ended without results:\n%s' % (h, tail))
            time.sleep(1.0)
        wall = time.time() - t0
        rows = [None] * len(points)
        stats = {}
        failed = {}
        for i, idx in enumerate(chunks):
            ch = got[i]
            for j, r in zip(idx, ch['results']):
                rows[j] = flatten(r['values'], r['errors'], r['point'])
            stats[i] = {'host': ch['host'], 'decks': ch['deck_stats']}
            if ch.get('failed_decks'):
                failed[i] = ch['failed_decks']
        self.last_stats = {'runid': runid, 'wall': wall, 'n': len(points), 'chunks': stats, 'failed': failed,
                           'points_per_hour': len(points) / wall * 3600}
        nok = sum(r['_ok'] for r in rows)
        self.log('run %s done: %d points in %.1f s (%.0f pts/h), %d with FoM_dB%s' % (
            runid, len(points), wall, len(points) / wall * 3600, nok,
            ', failed decks: %s' % {k: list(v) for k, v in failed.items()} if failed else ''))
        if not self.keep:
            shutil.rmtree(rundir, ignore_errors=True)
        return rows

    __call__ = eval


def cleanup(hosts, user=None, all_runs=False):
    """Remove fasteval leftovers on each host: local dirs whose worker is gone (or every one of this user's
    with all_runs=True, which also kills those workers and their Spectre children by PID)."""
    user = user or os.environ.get('USER', '')
    script = r'''
root=/var/tmp/%s/fasteval
[ -d $root ] || { echo "nothing"; exit 0; }
for d in $root/*/; do
  [ -d "$d" ] || continue
  pid=$(awk '{print $1}' "$d/owner" 2>/dev/null)
  alive=0
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && grep -q fasteval/worker.py /proc/$pid/cmdline 2>/dev/null; then alive=1; fi
  if [ $alive = 1 ] && [ "%s" = 1 ]; then
     pkill -TERM -P "$pid" 2>/dev/null; kill -TERM "$pid"; sleep 2; alive=0
  fi
  if [ $alive = 0 ]; then rm -rf "$d"; echo "removed $d"; else echo "kept $d (worker $pid running)"; fi
done
rmdir $root 2>/dev/null; true
''' % (user, '1' if all_runs else '0')
    out = {}
    for h in hosts:
        r = ssh(h, script, timeout=120)
        out[h] = (r.stdout + r.stderr).strip()
    return out
