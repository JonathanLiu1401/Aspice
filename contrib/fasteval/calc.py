"""Small evaluator for the Cadence calculator expressions Maestro stores in exprOutputs.json.

Supported (what the P2 opt_*.il outputs use): numbers with SI suffixes, + - * / **, unary -,
VAR, VS, v, OP, getData, value, ymax, ymin, integ, sqrt, log10, abs, max, min, dB20, real, imag, mag,
clip, cross, length, calcVal.  Anything else raises CalcError, so an unsupported output is reported,
never silently mis-evaluated.

Waveforms are Wave(x, y) (y may be complex). Scalars are float/complex.
"""
import math
import re

import numpy as np

SI = {'T': 1e12, 'G': 1e9, 'M': 1e6, 'K': 1e3, 'k': 1e3, 'm': 1e-3, 'u': 1e-6, 'n': 1e-9,
      'p': 1e-12, 'f': 1e-15, 'a': 1e-18}


class CalcError(Exception):
    pass


def si_float(s):
    """'0.5u' -> 5e-07, '1e+07' -> 1e7, '2' -> 2.0. Raises ValueError otherwise."""
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).strip()
    m = re.fullmatch(r'([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([TGMKkmunpfa]?)', s)
    if not m:
        raise ValueError(s)
    return float(m.group(1)) * SI.get(m.group(2), 1.0)


class Wave:
    __slots__ = ('x', 'y')

    def __init__(self, x, y):
        self.x = np.asarray(x, dtype=float)
        self.y = np.asarray(y)

    def _bin(self, o, f):
        if isinstance(o, Wave):
            if len(o.x) != len(self.x) or not np.allclose(o.x, self.x, rtol=1e-12, atol=0):
                raise CalcError('waveforms on different x grids')
            return Wave(self.x, f(self.y, o.y))
        return Wave(self.x, f(self.y, o))


def _arith(a, b, op):
    f = {'+': lambda p, q: p + q, '-': lambda p, q: p - q, '*': lambda p, q: p * q,
         '/': lambda p, q: p / q, '**': lambda p, q: p ** q}[op]
    if isinstance(a, Wave):
        return a._bin(b, f)
    if isinstance(b, Wave):
        return Wave(b.x, f(a, b.y))
    if a is None or b is None:
        raise CalcError('missing operand')
    if op == '/' and b == 0:
        return math.inf if a > 0 else (-math.inf if a < 0 else math.nan)
    return f(a, b)


_TOK = re.compile(r'\s*(?:(?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[TGMKkmunpfa]?(?![A-Za-z_]))'
                  r'|(?P<str>"(?:[^"\\]|\\.)*")|(?P<kw>\?[A-Za-z_]\w*)|(?P<id>[A-Za-z_]\w*)'
                  r'|(?P<op>\*\*|[-+*/()]))')


def tokenize(s):
    out, i = [], 0
    s = s.rstrip()
    while i < len(s):
        m = _TOK.match(s, i)
        if not m or m.end() == i:
            raise CalcError('cannot tokenize at %r' % s[i:i + 30])
        i = m.end()
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
    return out


# AST: ('num', v) ('str', s) ('call', name, args, kwargs) ('bin', op, a, b) ('neg', a)
class Parser:
    def __init__(self, text):
        self.t = tokenize(text)
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        e = self.expr()
        if self.i != len(self.t):
            raise CalcError('trailing tokens %r' % (self.t[self.i:],))
        return e

    # precedence: + - < * / < unary - < **
    def expr(self):
        a = self.term()
        while self.peek() in (('op', '+'), ('op', '-')):
            op = self.take()[1]
            a = ('bin', op, a, self.term())
        return a

    def term(self):
        a = self.unary()
        while self.peek() in (('op', '*'), ('op', '/')):
            op = self.take()[1]
            a = ('bin', op, a, self.unary())
        return a

    def unary(self):
        if self.peek() == ('op', '-'):
            self.take()
            return ('neg', self.unary())
        if self.peek() == ('op', '+'):
            self.take()
            return self.unary()
        return self.power()

    def power(self):
        a = self.atom()
        if self.peek() == ('op', '**'):
            self.take()
            return ('bin', '**', a, self.unary())
        return a

    def atom(self):
        kind, val = self.take()
        if kind == 'num':
            return ('num', si_float(val))
        if kind == 'str':
            return ('str', val[1:-1])
        if kind == 'op' and val == '(':
            e = self.expr()
            if self.take() != ('op', ')'):
                raise CalcError('missing )')
            return e
        if kind == 'id':
            if val in ('nil', 't') and self.peek() != ('op', '('):
                return ('num', None) if val == 'nil' else ('num', 1.0)
            if self.take() != ('op', '('):
                raise CalcError('expected ( after %s' % val)
            args, kw = [], {}
            while self.peek() != ('op', ')'):
                if self.peek()[0] is None:
                    raise CalcError('unterminated call %s' % val)
                if self.peek()[0] == 'kw':
                    k = self.take()[1][1:]
                    kw[k] = self.expr()
                else:
                    args.append(self.expr())
            self.take()
            return ('call', val, args, kw)
        raise CalcError('unexpected token %r %r' % (kind, val))


_CACHE = {}


def parse(text):
    ast = _CACHE.get(text)
    if ast is None:
        ast = _CACHE[text] = Parser(text).parse()
    return ast


def _scal(v):
    if isinstance(v, Wave):
        raise CalcError('scalar expected, got waveform')
    return v


def _interp(w, x):
    xs, ys = w.x, w.y
    if len(xs) == 0:
        raise CalcError('empty waveform')
    if xs[0] > xs[-1]:
        xs, ys = xs[::-1], ys[::-1]
    if np.iscomplexobj(ys):
        return complex(np.interp(x, xs, ys.real), np.interp(x, xs, ys.imag))
    return float(np.interp(x, xs, ys))


def _clip(w, a, b):
    xs, ys = w.x, w.y
    keep = (xs > a) & (xs < b)
    nx = np.concatenate(([a], xs[keep], [b]))
    ny = np.concatenate(([_interp(w, a)], ys[keep], [_interp(w, b)]))
    return Wave(nx, ny)


def _cross(w, thr, n=0, edge='either'):
    y = np.real(w.y) - thr
    x = w.x
    out = []
    for k in range(len(y) - 1):
        a, b = y[k], y[k + 1]
        rising = a < 0 <= b
        falling = a > 0 >= b
        if (edge in ('either', 'rising') and rising) or (edge in ('either', 'falling') and falling):
            out.append(x[k] + (x[k + 1] - x[k]) * (-a) / (b - a) if b != a else x[k])
    if n:
        return out[n - 1] if len(out) >= n else None
    return out


def _integ(w, a=None, b=None):
    if a is not None:
        w = _clip(w, a, b)
    return np.trapezoid(w.y, w.x) if hasattr(np, 'trapezoid') else np.trapz(w.y, w.x)


class Context:
    """What one expression sees: the point's design variables, the test's PSF results at this corner,
    and a calcVal callback.

    results: dict analysis-name -> PsfData (aspice cadence.PsfData), keys like 'dc', 'dcOp', 'dcOpInfo',
             'stb', 'stb_margin', 'tran', 'noise', 'ac'.
    """

    def __init__(self, var, results, calcval):
        self.var = var
        self.res = results
        self.calcval = calcval

    # -- result lookup
    def _result(self, name, want=None):
        if name is not None:
            if name not in self.res:
                raise CalcError('no result %r (have %s)' % (name, sorted(self.res)))
            return self.res[name]
        # default: the (only) dc result of this test
        for k in self.res.keys_of('dc'):
            return self.res[k]
        raise CalcError('no default dc result (have %s)' % sorted(self.res))

    def signal(self, net, result=None):
        d = self._result(result)
        n = net.lstrip('/').replace('/', '.')
        if n not in d.traces:
            raise CalcError('signal %s not in %s' % (n, result or 'dc'))
        tr = d.traces[n]
        if d.sweep is not None and d.x is not None and np.ndim(tr) == 1 and len(d.x) == len(tr):
            return Wave(d.x, tr)
        return tr

    def getdata(self, name, result):
        d = self._result(result)
        if name in d.traces:
            tr = d.traces[name]
            if d.sweep is not None and np.ndim(tr) == 1:
                return Wave(d.x, tr)
            return tr
        return self.signal(name, result)

    def op(self, inst, param):
        n = inst.lstrip('/').replace('/', '.')
        for k in self.res.keys_of('info'):
            d = self.res[k]
            if n in d.structs:
                rec = d.structs[n]
                if param not in rec:
                    raise CalcError('OP %s has no %s' % (n, param))
                return rec[param]
        raise CalcError('OP: instance %s not in oppoint results' % n)

    def eval(self, ast):
        t = ast[0]
        if t == 'num':
            return ast[1]
        if t == 'str':
            return ast[1]
        if t == 'neg':
            v = self.eval(ast[1])
            return Wave(v.x, -v.y) if isinstance(v, Wave) else -v
        if t == 'bin':
            return _arith(self.eval(ast[2]), self.eval(ast[3]), ast[1])
        name, args, kw = ast[1], ast[2], ast[3]
        if name == 'calcVal':
            a = [self.eval(x) for x in args]
            cn = self.eval(kw['cornerName']) if 'cornerName' in kw else None
            return self.calcval(a[0], a[1], cn)
        a = [self.eval(x) for x in args]
        k = {kk: self.eval(vv) for kk, vv in kw.items()}
        f = getattr(self, 'f_' + name, None)
        if f is None:
            raise CalcError('unsupported function %s' % name)
        return f(*a, **k)

    # -- functions
    def f_VAR(self, n):
        if n not in self.var:
            raise CalcError('VAR %s unknown' % n)
        return self.var[n]

    def f_VS(self, net, result=None):
        return self.signal(net, result)

    def f_v(self, net, result=None, **_):
        return self.signal(net, result)

    def f_OP(self, inst, param):
        return self.op(inst, param)

    def f_getData(self, name, result=None, **_):
        return self.getdata(name, result)

    def f_value(self, w, x):
        return _interp(w, x) if isinstance(w, Wave) else w

    def f_ymax(self, w):
        return float(np.max(np.real(w.y)))

    def f_ymin(self, w):
        return float(np.min(np.real(w.y)))

    def f_integ(self, w, a=None, b=None, *_):
        return float(np.real(_integ(w, a, b)))

    def f_clip(self, w, a, b):
        return _clip(w, a, b)

    def f_cross(self, w, thr, n=0, edge='either', *_):
        return _cross(w, thr, int(n or 0), edge or 'either')

    def f_length(self, x):
        return float(len(x))

    def f_sqrt(self, x):
        if isinstance(x, Wave):
            return Wave(x.x, np.sqrt(x.y))
        return math.sqrt(x) if x >= 0 else math.nan

    def f_log10(self, x):
        x = _scal(x)
        return math.log10(x) if x > 0 else math.nan

    def f_abs(self, x):
        return Wave(x.x, np.abs(x.y)) if isinstance(x, Wave) else abs(x)

    def f_mag(self, x):
        return self.f_abs(x)

    def f_real(self, x):
        return Wave(x.x, np.real(x.y)) if isinstance(x, Wave) else float(np.real(x))

    def f_imag(self, x):
        return Wave(x.x, np.imag(x.y)) if isinstance(x, Wave) else float(np.imag(x))

    def f_dB20(self, x):
        if isinstance(x, Wave):
            return Wave(x.x, 20 * np.log10(np.abs(x.y)))
        return 20 * math.log10(abs(x))

    def f_max(self, *a):
        return max(_scal(v) for v in a)

    def f_min(self, *a):
        return min(_scal(v) for v in a)


def evaluate(text, ctx):
    return ctx.eval(parse(text))
