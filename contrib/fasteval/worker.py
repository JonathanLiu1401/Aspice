"""Host-side worker: runs batched Spectre decks for a set of chunks on THIS host's local disk and writes one
small JSON of metrics per chunk back to the (NFS) run dir. Started detached by fasteval.pool over ssh:

    python3 worker.py MANIFEST.json

Local dir /var/tmp/$USER/fasteval/<runid>_<host> is always removed at exit (normal end, error, SIGTERM/SIGINT/
SIGHUP). Each chunk's local subdir is removed as soon as its metrics are written. A crash that skips even the
finally-block (SIGKILL, reboot) is cleaned by `fasteval cleanup`.
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.expanduser('~/.claude/skills/aspice/lib'))

from fasteval import calc, deck as DK, template as TP  # noqa: E402
from cadence import parse_psf_ascii  # noqa: E402  (aspice PSF-ASCII reader)

import shutil  # noqa: E402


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


# Site values come from env vars or the aspice site file, never from this file.
SPECTRE = _site('FASTEVAL_SPECTRE') or shutil.which('spectre') or 'spectre'
LIC = _site('CDS_LIC_FILE')            # license server, e.g. PORT@HOST; unset = inherit
LOCAL_ROOT = '/var/tmp/%s/fasteval' % os.environ.get('USER', 'user')

_procs = set()
_lock = threading.Lock()
_stop = False


def spectre_env():
    env = dict(os.environ)
    if LIC:
        env['CDS_LIC_FILE'] = LIC
    env['PATH'] = os.path.dirname(SPECTRE) + ':' + env.get('PATH', '')
    env.pop('DISPLAY', None)
    return env


def run_spectre(d, timeout):
    if _stop:
        return 'stopped', 0.0
    cmd = [SPECTRE, 'batch.scs', '+escchars', '+log', 'spectre.out', '-format', 'psfascii', '-raw', 'psf',
           '+aps', '+mt=1', '+lqtimeout', '900', '-maxw', '5', '-maxn', '5']
    t0 = time.time()
    with open(os.path.join(d, 'run.log'), 'w') as lf:
        p = subprocess.Popen(cmd, cwd=d, stdout=lf, stderr=subprocess.STDOUT, env=spectre_env(),
                             start_new_session=True)
        with _lock:
            _procs.add(p)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            rc = 'timeout'
        finally:
            with _lock:
                _procs.discard(p)
    return rc, time.time() - t0


class Results(dict):
    """Lazy {analysis key: PsfData} for one point of one deck."""

    def __init__(self, files):
        super().__init__()
        self.files = files

    def __contains__(self, k):
        return k in self.files

    def __getitem__(self, k):
        if not dict.__contains__(self, k):
            with open(self.files[k], errors='replace') as f:
                dict.__setitem__(self, k, parse_psf_ascii(f.read(), self.files[k]))
        return dict.__getitem__(self, k)

    def keys_of(self, typ):
        """Keys whose file extension says analysis type typ ('dc', 'info', ...), oppoint statements first."""
        ks = [k for k, p in self.files.items() if p.rsplit('.', 1)[-1] == typ]
        return sorted(ks, key=lambda k: (k.endswith('_info'), k))

    def keys(self):
        return self.files.keys()

    def __iter__(self):
        return iter(self.files)


def index_psf(psfdir, single=False):
    """{point index: {key: path}} for a swept deck; {key: path} for a single-point deck (single=True)."""
    if single:
        out = index_psf_names(psfdir, r'^()([^.]+)\.(.+)$')
        return out.get(0, {})
    return index_psf_names(psfdir, r'^%s-(\d+)_([^.]+)\.(.+)$' % DK.SWEEP)


def index_psf_names(psfdir, pat):
    out = {}
    if not os.path.isdir(psfdir):
        return out
    names = os.listdir(psfdir)
    plain = {}
    for f in names:
        m = re.match(pat, f)
        if not m or f in ('logFile',):
            continue
        i, name, ext = int(m.group(1) or 0), m.group(2), m.group(3)
        plain.setdefault(i, set()).add((name, ext))
    for f in names:
        m = re.match(pat, f)
        if not m or f in ('logFile',):
            continue
        i, name, ext = int(m.group(1) or 0), m.group(2), m.group(3)
        if ext.startswith('margin'):
            key = name + '_margin'
        elif ext == 'info' and any(n == name and e != 'info' for n, e in plain[i]):
            key = name + '_info'
        else:
            key = name
        out.setdefault(i, {})[key] = os.path.join(psfdir, f)
    return out


def evaluate_point(tpl, decks_out, k, point):
    """decks_out: {(test, corner): psfdir index}. Returns {corner: {name: value}}, {corner: {name: error}}."""
    decks = {(d['test'], d['corner']): d for d in tpl['decks']}
    memo, errs = {}, {}
    ctxs = {}

    def ctx(test, corner):
        key = (test, corner)
        if key not in ctxs:
            d = decks[key]
            var = DK.resolve(d['params'], {kk: v for kk, v in point.items() if kk not in d['cornervars']})
            files = decks_out.get(key, {}).get(k, {})
            ctxs[key] = calc.Context(var, Results(files), lambda n, t, c, _cn=corner: calcval(n, t, c or _cn))
        return ctxs[key]

    def calcval(name, test, corner):
        key = (test, corner, name)
        if key in memo:
            if isinstance(memo[key], Exception):
                raise memo[key]
            return memo[key]
        memo[key] = calc.CalcError('cycle at %s' % (key,))
        d = decks.get((test, corner))
        if d is None:
            memo[key] = calc.CalcError('no test %s at corner %s' % (test, corner))
            raise memo[key]
        out = next((o for o in d['outputs'] if o['name'] == name), None)
        if out is None:
            memo[key] = calc.CalcError('no output %s in %s@%s' % (name, test, corner))
            raise memo[key]
        try:
            v = calc.evaluate(out['expr'], ctx(test, corner))
            if isinstance(v, calc.Wave):
                raise calc.CalcError('output %s is a waveform' % name)
            if isinstance(v, complex):
                v = v.real
            memo[key] = None if v is None else float(v)
        except Exception as e:  # noqa: BLE001
            memo[key] = e if isinstance(e, calc.CalcError) else calc.CalcError('%s: %s' % (type(e).__name__, e))
            raise memo[key]
        return memo[key]

    values, errors = {}, {}
    for d in tpl['decks']:
        for o in d['outputs']:
            try:
                v = calcval(o['name'], d['test'], d['corner'])
                values.setdefault(d['corner'], {})[o['name']] = v
            except calc.CalcError as e:
                values.setdefault(d['corner'], {})[o['name']] = None
                errors.setdefault(d['corner'], {})[o['name']] = str(e)[:200]
    return values, errors


def main(manifest_path):
    global _stop
    man = json.load(open(manifest_path))
    host = socket.gethostname().split('.')[0]
    local = os.path.join(LOCAL_ROOT, '%s_%s' % (man['runid'], host))
    rundir = man['rundir']
    tpl = TP.load(man['template'])
    timeout = man.get('timeout', 3600)

    def on_signal(signum, frame):
        global _stop
        _stop = True
        with _lock:
            for p in list(_procs):
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
        raise SystemExit(128 + signum)

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, on_signal)
    pidfile = os.path.join(rundir, 'worker_%s.pid' % host)
    try:
        os.makedirs(local, exist_ok=True)
        with open(os.path.join(local, 'owner'), 'w') as f:
            f.write('%d %s\n' % (os.getpid(), rundir))
        with open(pidfile, 'w') as f:
            f.write('%s %d %s\n' % (host, os.getpid(), local))
        fdir = os.path.join(local, 'files')
        os.makedirs(fdir, exist_ok=True)
        for d in tpl['decks']:
            for h in (d['netlist'], d['ade']):
                if h and not os.path.exists(os.path.join(fdir, h)):
                    shutil.copy(os.path.join(man['template'], 'files', h), os.path.join(fdir, h))
        mode = man.get('fresh', 'auto')
        fresh = {(d['test'], d['corner']): mode == 'all' or (mode == 'auto' and bool(d.get('nodesets')))
                 for d in tpl['decks']}

        def link(d, dd):
            os.symlink(os.path.join(fdir, d['netlist']), os.path.join(dd, 'netlist'))
            if d['ade']:
                os.symlink(os.path.join(fdir, d['ade']), os.path.join(dd, 'ade_e.scs'))

        tasks, pending = [], {}
        for ch in man['chunks']:
            cdir = os.path.join(local, 'c%s' % ch['id'])
            pending[ch['id']] = 0
            for d in tpl['decks']:
                dd = os.path.join(cdir, '%s__%s' % (d['test'], d['corner']))
                os.makedirs(dd, exist_ok=True)
                if fresh[(d['test'], d['corner'])]:
                    for k, p in enumerate(ch['points']):
                        pd = os.path.join(dd, 'p%d' % k)
                        os.makedirs(pd)
                        with open(os.path.join(pd, 'batch.scs'), 'w') as f:
                            f.write(DK.build_single(d, p))
                        link(d, pd)
                        tasks.append((ch, d, pd))
                        pending[ch['id']] += 1
                else:
                    text, _ = DK.build(d, ch['points'])
                    with open(os.path.join(dd, 'batch.scs'), 'w') as f:
                        f.write(text)
                    link(d, dd)
                    tasks.append((ch, d, dd))
                    pending[ch['id']] += 1
        # interleave decks so the long (tran) ones of every chunk start early
        order = {'StartupTran': 0}
        tasks.sort(key=lambda t: (order.get(t[1]['test'], 1), t[0]['id']))
        stats = {}
        done_lock = threading.Lock()

        def finish_chunk(ch):
            cdir = os.path.join(local, 'c%s' % ch['id'])
            idx = {}
            for d in tpl['decks']:
                dd = os.path.join(cdir, '%s__%s' % (d['test'], d['corner']))
                if fresh[(d['test'], d['corner'])]:
                    idx[(d['test'], d['corner'])] = {k: index_psf(os.path.join(dd, 'p%d' % k, 'psf'), single=True)
                                                     for k in range(len(ch['points']))}
                else:
                    idx[(d['test'], d['corner'])] = index_psf(os.path.join(dd, 'psf'))
            res = []
            for k, p in enumerate(ch['points']):
                try:
                    v, e = evaluate_point(tpl, idx, k, p)
                except Exception as ex:  # noqa: BLE001
                    v, e = {}, {'_': traceback.format_exc()[-500:]}
                res.append({'point': p, 'values': v, 'errors': e})
            logs = {}
            for d in tpl['decks']:
                key = '%s@%s' % (d['test'], d['corner'])
                for st in stats.get((ch['id'], key), []):
                    if st.get('rc') not in (0, None):
                        try:
                            tail = open(os.path.join(st['dir'], 'spectre.out'), errors='replace').read()[-1500:]
                        except OSError:
                            tail = ''
                        logs.setdefault(key, []).append({'rc': st.get('rc'), 'tail': tail})
            if man.get('keep_local'):
                keep = os.path.join(rundir, 'local_c%s' % ch['id'])
                shutil.copytree(cdir, keep, symlinks=False)
            out = {'id': ch['id'], 'host': host, 'results': res, 'deck_stats': {
                kk[1]: vv for kk, vv in stats.items() if kk[0] == ch['id']},
                'failed_decks': logs}
            tmp = os.path.join(rundir, '.chunk_%s.json.tmp' % ch['id'])
            with open(tmp, 'w') as f:
                json.dump(out, f)
            os.rename(tmp, os.path.join(rundir, 'chunk_%s.json' % ch['id']))
            shutil.rmtree(cdir, ignore_errors=True)

        def job(t):
            ch, d, dd = t
            rc, wall = run_spectre(dd, timeout)
            key = '%s@%s' % (d['test'], d['corner'])
            with done_lock:
                stats.setdefault((ch['id'], key), []).append({'rc': rc, 'wall': round(wall, 2), 'dir': dd})
            last = False
            with done_lock:
                pending[ch['id']] -= 1
                last = pending[ch['id']] == 0
            if last:
                finish_chunk(ch)

        with ThreadPoolExecutor(max_workers=int(man.get('conc', 28))) as ex:
            list(ex.map(job, tasks))
    finally:
        _stop = True
        with _lock:
            for p in list(_procs):
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        shutil.rmtree(local, ignore_errors=True)
        _rmdir_empty()
        try:
            os.remove(pidfile)
        except OSError:
            pass


def _rmdir_empty():
    for d in (LOCAL_ROOT, os.path.dirname(LOCAL_ROOT)):
        try:
            os.rmdir(d)
        except OSError:
            break


if __name__ == '__main__':
    main(sys.argv[1])
