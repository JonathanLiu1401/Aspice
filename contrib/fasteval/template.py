"""Capture a Maestro setup's per-test, per-corner Spectre decks into a fasteval template directory.

A template is what Maestro itself netlisted for one design point: for every (test, corner) the input.scs
(includes, model sections, options, analyses, saves), the design netlist, ade_e.scs, and the outputs
(exprOutputs.json, the expressions Maestro evaluates). Design variables stay parameters, so any point can be
re-run by overriding them.

    python3 -m fasteval.template OUTDIR --resdir <projectDir>/<LIB>/<tb>/<view>/results/maestro/<RUN> [--dp N]
    python3 -m fasteval.template OUTDIR --dirs Nominal=<pointdir> T_m30=<pointdir> T_120=<pointdir>
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

NOMINAL = 'Nominal'
ANALYSES = {'dc', 'ac', 'noise', 'stb', 'tran', 'xf', 'sp', 'pz', 'pss', 'pnoise', 'pac', 'pstb', 'hb'}


def statements(text):
    """Split a Spectre deck into statements, joining backslash continuations. Comments stay statements."""
    out, cur = [], []
    for line in text.split('\n'):
        s = line.rstrip()
        if s.endswith('\\'):
            cur.append(s[:-1].rstrip())
            continue
        cur.append(s)
        out.append(' '.join(x.strip() if k else x for k, x in enumerate(cur)))
        cur = []
    if cur:
        out.append(' '.join(cur))
    return out


def split_assign(s):
    """'a=1 b=(x - 2) c="q r"' -> [('a','1'), ('b','(x - 2)'), ('c','"q r"')]"""
    toks, cur, depth, q = [], '', 0, False
    for ch in s:
        if ch == '"':
            q = not q
        if not q:
            if ch in '([':
                depth += 1
            elif ch in ')]':
                depth -= 1
            elif ch.isspace() and depth == 0:
                if cur:
                    toks.append(cur)
                cur = ''
                continue
        cur += ch
    if cur:
        toks.append(cur)
    out = []
    for t in toks:
        if '=' not in t:
            raise ValueError('not an assignment: %r' % t)
        k, v = t.split('=', 1)
        out.append((k, v))
    return out


def parse_deck(text):
    """input.scs -> dict(head=[stmts before params], params=[(k,v)], mid=[stmts after params up to and incl.
    simulatorOptions], analyses=[stmts], saves=[stmts])"""
    st = statements(text)
    d = {'head': [], 'params': [], 'mid': [], 'analyses': [], 'saves': []}
    phase = 'head'
    for s in st:
        w = s.split()
        if phase == 'head':
            if w and w[0] == 'parameters':
                d['params'] += split_assign(s[len('parameters'):].strip())
                phase = 'mid'
            else:
                d['head'].append(s)
            continue
        if phase == 'mid':
            if w and w[0] == 'parameters':
                d['params'] += split_assign(s[len('parameters'):].strip())
                continue
            if w and w[0] == 'simulatorOptions':
                s = re.sub(r'\s*sensfile="[^"]*"', '', s)
                d['mid'].append(s)
                phase = 'body'
                continue
            d['mid'].append(s)
            continue
        if not w or s.lstrip().startswith('//'):
            continue
        w = re.sub(r'\([^)]*\)', ' ', s).split()  # drop a terminal list: noise ( VOUT 0 ) noise ...
        if w[0] == 'save':
            d['saves'].append(s)
        elif w[0] == 'saveOptions':
            continue
        elif len(w) > 1 and w[1] in ANALYSES:
            s = re.sub(r'\s+(write|writefinal)="[^"]*"', '', s)
            d['analyses'].append(s)
        elif len(w) > 1 and w[1] == 'info' and 'what=oppoint' in s:
            d['analyses'].append(s)
        elif len(w) > 1 and w[1] in ('info', 'options'):
            if w[1] == 'options':
                d['mid'].append(s)
            continue
        else:
            raise ValueError('unhandled statement after simulatorOptions: %r' % s[:120])
    for s in d['head'] + d['mid']:
        m = re.match(r'\s*include\s+"([^"]+)"', s)
        if m and not m.group(1).startswith('/') and m.group(1) not in ('ade_e.scs', 'netlist'):
            raise ValueError('relative include %s not supported' % m.group(1))
    return d


def read_outputs(path):
    outs = []
    if not os.path.exists(path):
        return outs
    for line in open(path):
        line = line.strip()
        if line:
            j = json.loads(line)
            outs.append({'name': j['name'], 'expr': j['convertedExpression'], 'index': j.get('index', 0)})
    outs.sort(key=lambda o: o['index'])
    return outs


def _hash_copy(src, filesdir):
    h = hashlib.sha1(open(src, 'rb').read()).hexdigest()[:16]
    dst = os.path.join(filesdir, h)
    if not os.path.exists(dst):
        shutil.copy(src, dst)
    return h


def rdb_for(resdir):
    """<projectDir>/<LIB>/<cell>/<view>/results/maestro/<RUN> -> the RUN.rdb in the library (via cds.lib)."""
    resdir = os.path.abspath(resdir)
    parts = resdir.split('/')
    run, view, cell, lib = parts[-1], parts[-4], parts[-5], parts[-6]
    cands = [os.path.join(os.path.dirname(resdir), run + '.rdb')]
    roots = [r for r in os.environ.get('FASTEVAL_CDS_ROOTS', '').split(':') if r]
    for root in roots:
        cands.append(os.path.join(root, lib, cell, view, 'results', 'maestro', run + '.rdb'))
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def dirs_from_rdb(resdir, dp=None):
    """{corner: pointdir} for design point dp (default: the best-merit point whose dirs exist)."""
    rdb = rdb_for(resdir)
    if not rdb:
        raise SystemExit('no .rdb found for %s; pass --dirs' % resdir)
    tmp = tempfile.mktemp(suffix='.rdb')
    shutil.copy(rdb, tmp)
    try:
        c = sqlite3.connect(tmp)
        rows = c.execute('select p.pointID, p.designPointNumber, ifnull(co.name, ""), p.merit from point p '
                         'left join corner co on co.cornerID = p.cornerID').fetchall()
        # statusCode 10 = test disabled at that corner (not simulated)
        status = c.execute('select ts.pointID, t.name, ts.statusCode from testStatus ts join test t '
                           'on t.testID = ts.testID').fetchall()
        c.close()
    finally:
        os.remove(tmp)
    by_dp = {}
    for pid, d, cn, merit in rows:
        if os.path.isdir(os.path.join(resdir, str(pid))):
            by_dp.setdefault(d, {})[cn or NOMINAL] = os.path.join(resdir, str(pid))
    if dp is None:   # the point with the most test netlists on disk (latest on a tie)
        full = [d for d, m in by_dp.items() if NOMINAL in m]
        if not full:
            raise SystemExit('no design point with a nominal dir in %s' % resdir)
        ntests = lambda d: sum(len(glob.glob(os.path.join(pd, '*', 'netlist', 'input.scs')))
                               for pd in by_dp[d].values())
        dp = max(full, key=lambda d: (ntests(d), d))
    if dp not in by_dp:
        raise SystemExit('design point %s has no point dirs on disk (have %s)' % (dp, sorted(by_dp)))
    pid_corner = {os.path.join(resdir, str(pid)): (cn or NOMINAL) for pid, d, cn, _ in rows if d == dp}
    skip = set()
    for pid, test, code in status:
        pd = os.path.join(resdir, str(pid))
        if pd in pid_corner and code == 10:
            skip.add((test, pid_corner[pd]))
    return by_dp[dp], dp, skip


def capture(outdir, dirs, source='', skip=()):
    """dirs: {corner: pointdir}. Writes outdir/template.json and outdir/files/."""
    if NOMINAL not in dirs:
        raise SystemExit('need a Nominal point dir')
    shutil.rmtree(os.path.join(outdir, 'files'), ignore_errors=True)
    os.makedirs(os.path.join(outdir, 'files'))
    tpl = {'source': source, 'corners': list(dirs), 'decks': []}
    nominal_params = {}
    decks = []
    for corner, pdir in dirs.items():
        for tdir in sorted(glob.glob(os.path.join(pdir, '*', 'netlist', 'input.scs'))):
            test = tdir.split('/')[-3]
            if (test, corner) in skip:
                continue
            nd = os.path.dirname(tdir)
            d = parse_deck(open(tdir).read())
            d.update(test=test, corner=corner,
                     netlist=_hash_copy(os.path.join(nd, 'netlist'), os.path.join(outdir, 'files')),
                     ade=_hash_copy(os.path.join(nd, 'ade_e.scs'), os.path.join(outdir, 'files'))
                     if os.path.exists(os.path.join(nd, 'ade_e.scs')) else None,
                     outputs=read_outputs(os.path.join(nd, 'exprOutputs.json')))
            if corner == NOMINAL:
                nominal_params[test] = dict(d['params'])
            decks.append(d)
    for d in decks:
        # decks with nodesets have more than one DC solution in reach: run them one point per Spectre process
        d['nodesets'] = nodesets(d, outdir)
        nom = nominal_params.get(d['test'], {})
        d['cornervars'] = sorted(k for k, v in d['params'] if d['corner'] != NOMINAL and
                                 (k == 'temperature' or nom.get(k) != v))
        tpl['decks'].append(d)
    tpl['variables'] = {}
    for d in decks:
        if d['corner'] == NOMINAL:
            for k, v in d['params']:
                tpl['variables'].setdefault(k, v)
    with open(os.path.join(outdir, 'template.json'), 'w') as f:
        json.dump(tpl, f, indent=1)
    return tpl


def nodesets(deck, tdir=None):
    """{node: value or None (expression)} from nodeset statements in the deck and its non-PDK includes."""
    texts = list(deck['head']) + list(deck['mid'])
    for s in deck['head'] + deck['mid']:
        m = re.match(r'\s*include\s+"(/[^"]+)"', s)
        if m and not m.group(1).startswith(tuple(r for r in os.environ.get('ASPICE_EDA_ROOTS', '/opt/cadence').split(':') if r)) and os.path.exists(m.group(1)):
            texts += statements(open(m.group(1)).read())
    if tdir:
        texts += [s for s in statements(open(os.path.join(tdir, 'files', deck['netlist'])).read())
                  if s.lstrip().startswith('nodeset')]
    out = {}
    for s in texts:
        if s.lstrip().startswith('nodeset'):
            for k, v in split_assign(s.split(None, 1)[1] if len(s.split(None, 1)) > 1 else ''):
                try:
                    out[k] = float(v)
                except ValueError:
                    out[k] = None
    return out


def load(tdir):
    with open(os.path.join(tdir, 'template.json')) as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('outdir')
    ap.add_argument('--resdir', help='Maestro results run dir (.../results/maestro/<RUN>)')
    ap.add_argument('--dp', type=int, help='design point number (default: the last one with dirs on disk)')
    ap.add_argument('--dirs', nargs='*', help='CORNER=POINTDIR ... (Nominal required)')
    ap.add_argument('--skip', nargs='*', help='TEST@CORNER decks to leave out (tests disabled at a corner are '
                                              'skipped automatically when the .rdb is found)')
    a = ap.parse_args(argv)
    skip = set(tuple(s.split('@', 1)) for s in (a.skip or []))
    if a.dirs:
        dirs = dict(x.split('=', 1) for x in a.dirs)
        src = ' '.join(a.dirs)
    else:
        dirs, dp, off = dirs_from_rdb(a.resdir, a.dp)
        skip |= off
        src = '%s dp=%s' % (a.resdir, dp)
    tpl = capture(a.outdir, dirs, src, skip)
    print('captured %d decks (%s) from %s' % (len(tpl['decks']),
          ', '.join('%s@%s' % (d['test'], d['corner']) for d in tpl['decks']), src))
    print('variables: ' + ' '.join('%s=%s' % kv for kv in tpl['variables'].items()))
    for d in tpl['decks']:
        if d['corner'] != NOMINAL:
            print('  corner vars %s@%s: %s' % (d['test'], d['corner'], ','.join(d['cornervars'])))


if __name__ == '__main__':
    main()
