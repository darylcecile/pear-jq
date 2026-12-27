"""Compare upstream jq and optimized Pear jq. Run from the project root."""

import json
import os
from pathlib import Path
import platform
import signal
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter_ns

from cli import FILTER, SCRATCH, reference, sha, workload


CANDIDATE = SCRATCH / 'pear-jq-bench'
EVIDENCE = Path(os.environ.get('GROUNDWORK_EVIDENCE_DIR', SCRATCH / 'bench'))
TRIALS = 6
TIMEOUT = 60
RSS_PER_MIB = 1024 ** 2 if sys.platform == 'darwin' else 1024


def workloads():
    data, expected = workload()
    sample = b''.join(data.splitlines(keepends=True)[:1000])
    return [
        ('startup', ['-n', 'null'], b'', None),
        ('compact', ['-c', '.'], data, None),
        ('field', ['-r', '.request.service'], data, None),
        ('filter', ['-c', FILTER], data, expected),
        ('reduce', ['-n', 'reduce inputs as $r (0; . + $r.duration_ms)'], data, None),
        ('sort', ['-sc', 'sort_by(.duration_ms) | .[-10:] | map(.id)'], data, None),
        ('group', ['-sc', 'group_by(.request.service) | map({service: .[0].request.service, count: length})'], data, None),
        ('regex', ['-r', '.request.path | capture("^/api/items/(?<id>[0-9]+)$") | .id'], sample, None),
        ('range', ['-n', 'reduce range(10000) as $i (0; . + $i)'], b'', None),
    ]


def fingerprint(data):
    return {'bytes': len(data), 'sha256': sha(data)}


def build():
    jq = reference()
    if CANDIDATE.exists() and jq.samefile(CANDIDATE):
        raise ValueError('The build target is the reference executable')
    subprocess.run(['pear', 'compile', 'main.pr', '-O', '3', '-o', CANDIDATE], check=True)
    paths = {'jq': jq, 'pear': CANDIDATE}
    binaries = {key: {'path': str(path), **fingerprint(path.read_bytes())}
                for key, path in paths.items()}
    if binaries['jq']['sha256'] == binaries['pear']['sha256']:
        raise ValueError('The jq and Pear executables are identical')
    return paths, binaries


def deadline(signum, frame):
    raise TimeoutError(f'Process exceeded {TIMEOUT} seconds')


def run(exe, args, fixture, env):
    argv = [str(exe), *args]
    with fixture.open('rb') as stdin, TemporaryFile(dir=SCRATCH) as out, TemporaryFile(dir=SCRATCH) as err:
        actions = [(os.POSIX_SPAWN_DUP2, stream.fileno(), fd)
                   for fd, stream in enumerate((stdin, out, err))]
        start = perf_counter_ns()
        pid = os.posix_spawn(argv[0], argv, env, file_actions=actions)
        try:
            signal.alarm(TIMEOUT)
            _, status, usage = os.wait4(pid, 0)
            ms = (perf_counter_ns() - start) / 1e6
        except (TimeoutError, KeyboardInterrupt):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            raise
        finally:
            signal.alarm(0)
        out.seek(0)
        err.seek(0)
        stdout = out.read()
        result = {'ms': ms, 'rss_mib': usage.ru_maxrss / RSS_PER_MIB,
                  'status': os.waitstatus_to_exitcode(status), 'stdout': fingerprint(stdout),
                  'stderr': err.read(1024).decode(errors='replace')}
        return result, stdout


def compare(case, paths, fixture, env, expected):
    order = ['jq', 'pear']
    for trial in range(TRIALS + 1):
        for key in order:
            row = {'trial': trial, 'warmup': trial == 0, 'binary': key}
            case['runs'].append(row)
            try:
                result, stdout = run(paths[key], case['args'], fixture, env)
            except TimeoutError as error:
                row['error'] = str(error)
                return row['error']
            row.update(result)
            if row['status'] or row['stderr']:
                return f"exit {row['status']}, stderr: {row['stderr']!r}"
            if expected is None:
                expected = stdout  # Upstream warm-up; filter already has an independent oracle.
            if stdout != expected:
                return f"stdout mismatch: expected {fingerprint(expected)}, got {row['stdout']}"
        order.reverse()

    for metric in ('ms', 'rss_mib'):
        values = {key: median(row[metric] for row in case['runs']
                              if row['binary'] == key and not row['warmup']) for key in paths}
        case[f'median_{metric}'] = values
        case[f'pear_over_jq_{metric}'] = values['pear'] / values['jq']


def report(data):
    failure = data.get('failure')
    summary = failure or f"All {len(data['cases'])} workloads matched jq 1.8.2 byte for byte."
    lines = ['# jq 1.8.2 vs Pear jq (-O 3)', '', summary, '']
    metrics = []
    if not failure:
        lines.extend([
            f'Medians of {TRIALS} alternating pairs after one warm-up pair. Wall time includes startup and file I/O.',
            'Ratios divide Pear by jq. A ratio above 1 means more time or peak memory for Pear.', '',
            '| Workload | jq ms | Pear ms | Time ratio | jq peak RSS MiB | Pear peak RSS MiB | RSS ratio |',
            '|:---------|------:|--------:|-----------:|----------------:|------------------:|----------:|',
        ])
        for case in data['cases']:
            name = case['id']
            ms, rss = case['median_ms'], case['median_rss_mib']
            lines.append(f"| {name} | {ms['jq']:.2f} | {ms['pear']:.2f} | {case['pear_over_jq_ms']:.2f}x "
                         f"| {rss['jq']:.2f} | {rss['pear']:.2f} | {case['pear_over_jq_rss_mib']:.2f}x |")
            for key in ('jq', 'pear'):
                metrics.append({'name': f'{name}-{key}-ms', 'unit': 'ms', 'value': ms[key]})
                metrics.append({'name': f'{name}-{key}-rss', 'unit': 'MiB', 'value': rss[key]})

    status = 'failed' if failure else 'passed'
    result = {
        'context': data['context'],
        'observations': [{'status': status, 'observed': summary, 'evidence': ['benchmark.json', 'benchmark.md']}],
        'measurements': metrics,
        'facts': {'conditions': [{'metric': m['name'], 'checks': ['jq-bench']} for m in metrics]},
    }
    for name, content in [('benchmark.json', data), ('result.json', result)]:
        (EVIDENCE / name).write_text(json.dumps(content, indent=2) + '\n')
    markdown = '\n'.join(lines) + '\n'
    (EVIDENCE / 'benchmark.md').write_text(markdown)
    print(markdown, f'Evidence: {EVIDENCE}', sep='\n')
    return 1 if failure else 0


def main():
    if sys.platform not in ('darwin', 'linux'):
        raise ValueError('Peak RSS measurement requires macOS or Linux')
    SCRATCH.mkdir(exist_ok=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    paths, binaries = build()
    cpu = platform.processor() or platform.machine()
    if sys.platform == 'darwin':
        cpu = subprocess.check_output(['/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string'], text=True).strip()
    context = {'system': platform.platform(), 'cpu': cpu, 'trials': TRIALS, 'warmups': 1,
               'reference': 'jq-1.8.2', 'optimization': '-O 3',
               'pearVersion': subprocess.check_output(['pear', '--version'], text=True).strip()}
    data = {'context': context, 'binaries': binaries, 'cases': []}
    signal.signal(signal.SIGALRM, deadline)
    with TemporaryDirectory(dir=SCRATCH) as tmp:
        home = Path(tmp).resolve() / 'home'
        home.mkdir()
        env = {'HOME': str(home), 'LC_ALL': 'C', 'TZ': 'UTC'}
        fixture = Path(tmp) / 'stdin'
        for name, args, stdin, expected in workloads():
            fixture.write_bytes(stdin)
            case = {'id': name, 'args': args, 'stdin': fingerprint(stdin), 'rows': stdin.count(b'\n'), 'runs': []}
            data['cases'].append(case)
            failure = compare(case, paths, fixture, env, expected)
            if failure:
                last = case['runs'][-1]
                data['failure'] = f"{name}, {last['binary']} trial {last['trial']}: {failure}"
                break
    return report(data)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Cannot run benchmark: {error}', file=sys.stderr)
        sys.exit(2)
