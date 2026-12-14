"""Build one batched Spectre deck: a template (test, corner) deck plus a paramset sweep over N design points."""
import math
import re

from .calc import si_float

SWEEP = 'fe_sw'


def resolve(params, override):
    """Numeric value of every parameter: overrides first, then template values; expressions such as
    VPG=(VDD - 0.435) are evaluated after their dependencies. Returns {name: float} (unresolvable -> absent)."""
    raw = dict(params)
    raw.update({k: v for k, v in override.items() if k in raw})
    out = {}
    for _ in range(len(raw) + 1):
        progress = False
        for k, v in raw.items():
            if k in out:
                continue
            try:
                out[k] = si_float(v)
                progress = True
                continue
            except ValueError:
                pass
            expr = str(v)
            bare = re.sub(r'(?<![\w.])(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[TGMKkmunpfa]?(?!\w)', ' ', expr)
            names = set(re.findall(r'[A-Za-z_]\w*', bare)) - {'sqrt', 'exp', 'log', 'abs', 'min', 'max'}
            if all(n in out for n in names):
                py = re.sub(r'(?<![\w.])((?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([TGMKkmunpfa])(?![\w])',
                            lambda m: '(%s*%r)' % (m.group(1), {'T': 1e12, 'G': 1e9, 'M': 1e6, 'K': 1e3,
                                                                 'k': 1e3, 'm': 1e-3, 'u': 1e-6, 'n': 1e-9,
                                                                 'p': 1e-12, 'f': 1e-15, 'a': 1e-18}[m.group(2)]),
                            expr)
                try:
                    out[k] = float(eval(py, {'__builtins__': {}, 'sqrt': math.sqrt, 'exp': math.exp,
                                             'log': math.log, 'abs': abs, 'min': min, 'max': max}, dict(out)))
                    progress = True
                except Exception:
                    out[k] = math.nan
        if not progress:
            break
    return out


def build(deck, points):
    """deck: a template deck dict. points: list of {var: value}. Returns (deck text, swept columns)."""
    names = [k for k, _ in deck['params']]
    cv = set(deck['cornervars'])
    cols = sorted({k for p in points for k in p if k in names and k not in cv})
    lines = list(deck['head'])
    pl = ' '.join('%s=%s' % tuple(kv) for kv in deck['params'])
    lines.append('parameters ' + pl)
    lines += deck['mid']
    if cols:
        rows = []
        for p in points:
            full = resolve(deck['params'], {k: p[k] for k in cols if k in p})
            rows.append(' '.join(repr(float(full[k])) for k in cols))
        lines.append('%s_ps paramset {' % SWEEP)
        lines.append(' '.join(cols))
        lines += rows
        lines.append('}')
        lines.append('%s sweep paramset=%s_ps {' % (SWEEP, SWEEP))
    else:
        lines.append('%s sweep param=fe_dummy values=[%s] {' % (SWEEP, ' '.join(str(i) for i in range(len(points)))))
        lines.insert(len(deck['head']), 'parameters fe_dummy=0')
    lines += deck['analyses']
    lines.append('}')
    lines += deck['saves']
    lines.append('saveOptions options save=selected')
    return '\n'.join(lines) + '\n', cols


def build_single(deck, point):
    """One point, no sweep: the template deck with the point's values in its parameters statement, i.e. the
    deck Maestro itself would run. Used for 'fresh' decks (DC solved from scratch, exactly like Maestro)."""
    cv = set(deck['cornervars'])
    pars = []
    for k, v in deck['params']:
        if k in point and k not in cv:
            x = point[k]
            v = repr(float(x)) if isinstance(x, (int, float)) else str(x)
        pars.append('%s=%s' % (k, v))
    lines = list(deck['head']) + ['parameters ' + ' '.join(pars)] + list(deck['mid'])
    lines += deck['analyses'] + deck['saves'] + ['saveOptions options save=selected']
    return '\n'.join(lines) + '\n'
