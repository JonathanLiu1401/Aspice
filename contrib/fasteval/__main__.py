"""fasteval command line.

  python3 -m fasteval capture  OUTDIR --resdir <projectDir>/<LIB>/<tb>/<view>/results/maestro/<RUN> [--dp N]
  python3 -m fasteval eval     TEMPLATE POINTS.json --hosts H1 H2 [--out rows.jsonl] [--fresh auto|none|all]
  python3 -m fasteval validate TEMPLATE --resdir <...>/<RUN> --top 3 --hosts H1
  python3 -m fasteval search   SPEC.json
  python3 -m fasteval cleanup  --hosts H1 H2 [--all]     # remove leftover /var/tmp/$USER/fasteval dirs
  python3 -m fasteval status   --hosts H1 H2             # running fasteval workers / spectre counts, load
"""
import argparse
import json
import sys

from . import pool


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
        print(__doc__)
        return 0
    cmd, rest = sys.argv[1], sys.argv[2:]
    if cmd == 'capture':
        from . import template
        return template.main(rest)
    if cmd == 'validate':
        from . import validate
        return validate.main(rest)
    if cmd == 'search':
        from . import search
        return search.main(rest)
    if cmd == 'eval':
        ap = argparse.ArgumentParser(prog='fasteval eval')
        ap.add_argument('template')
        ap.add_argument('points', help='JSON file: a list of {var: value} dicts')
        ap.add_argument('--hosts', nargs='+', required=True)
        ap.add_argument('--out', help='write one JSON line per point (default: stdout)')
        ap.add_argument('--conc', type=int, default=28)
        ap.add_argument('--fresh', default='auto', choices=['auto', 'none', 'all'])
        a = ap.parse_args(rest)
        rows = pool.FastEval(a.template, a.hosts, conc=a.conc, fresh=a.fresh).eval(json.load(open(a.points)))
        f = open(a.out, 'w') if a.out else sys.stdout
        for r in rows:
            f.write(json.dumps(r) + '\n')
        return 0
    if cmd in ('cleanup', 'status'):
        ap = argparse.ArgumentParser(prog='fasteval ' + cmd)
        ap.add_argument('--hosts', nargs='+', required=True)
        ap.add_argument('--all', action='store_true', help='cleanup: also stop running workers (by PID)')
        a = ap.parse_args(rest)
        if cmd == 'cleanup':
            for h, out in pool.cleanup(a.hosts, all_runs=a.all).items():
                print('%s: %s' % (h, out or 'clean'))
        else:
            for h in a.hosts:
                r = pool.ssh(h, 'uptime; echo "workers: $(pgrep -u $USER -f fasteval/worker.py | tr "\\n" " ")"; '
                                'echo "spectre: $(pgrep -u $USER -c spectre)"; ls /var/tmp/$USER/fasteval 2>/dev/null')
                print('== %s\n%s' % (h, r.stdout.strip()))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main())
