"""Run upstream .test filters through a compiled CLI, independently of --run-tests."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal, InvalidOperation
from functools import partial
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic

from cli import reference, sha


TESTS = Path('.groundwork/tmp/jq/tests')
SUITES = {'base64', 'jq', 'man', 'manonig', 'onig', 'optional', 'uri'}
ENV = {'LC_ALL': 'C', 'TZ': 'UTC', 'PAGER': 'less'}
TIMEOUT = 3
MEMORY_MIB = 512
MAX_OUTPUT = 1024 * 1024
STRESS = re.compile(r'range\((?:9999|10000|10001)\)|\d{9,}')


def fixtures(path):
    # jq_test.c: each block contains a filter, one input and zero or more outputs.
    # A %%FAIL block has no input. Its remaining lines describe a compile error.
    lines = path.read_text(encoding='utf-8', errors='surrogateescape').split('\n')
    block = []
    for line_no, line in enumerate(lines + [''], 1):
        if line.strip() and not line.lstrip().startswith('#'):
            block.append(line)
            continue
        if not block:
            continue
        marker = block.pop(0) if block[0].startswith('%%FAIL') else None
        case = {'suite': path.stem, 'line': line_no - len(block), 'marker': marker}
        if len(block) < (1 if marker else 2):
            case.update(status='skipped', reason='incomplete fixture')
        else:
            case['filter'] = block.pop(0)
            case['input'] = 'null' if marker else block.pop(0)
            case['expected'] = block
        yield case
        block = []


def limit_worker():
    # Only workers and their children inherit these limits. Output goes to files.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT, MAX_OUTPUT))
    if sys.platform == 'linux':
        memory = MEMORY_MIB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))


def wait_for_exit(process, stress):
    # macOS does not enforce RLIMIT_AS. Sample RSS on longer runs there.
    deadline = monotonic() + TIMEOUT
    while process.poll() is None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            process.kill()
            return 'timeout'
        try:
            process.wait(timeout=min(remaining, 0.01 if stress else 0.05))
        except subprocess.TimeoutExpired:
            if sys.platform == 'darwin':
                try:
                    rss = subprocess.run(['/bin/ps', '-o', 'rss=', '-p', str(process.pid)],
                                         capture_output=True, timeout=1).stdout.strip()
                except subprocess.TimeoutExpired:
                    return 'memory monitor unavailable'
                if not rss.isdigit() and process.poll() is None:
                    return 'memory monitor unavailable'
                if rss.isdigit() and int(rss) > MEMORY_MIB * 1024:
                    return 'memory limit'
    return None


def number(text):
    # A tuple keeps JSON numbers distinct from booleans (True == 1 in Python).
    value = Decimal(text)
    if not value.is_finite():
        raise ValueError('not a JSON number')
    return (value,)


def values(lines):
    return [json.loads(line, parse_float=number, parse_int=number, parse_constant=number)
            for line in lines if line.strip()]


def compare(case, status, stdout, stderr):
    if status != case['expected_exit']:
        return 'unexpected exit status'
    if case['marker']:
        if status != 3 or stdout:
            return 'expected compile error'
        message = '\n'.join(case['expected']).encode()
        if case['marker'] == '%%FAIL' and message not in stderr:
            return 'diagnostic mismatch'
        return None
    try:
        expected = values(case['expected'])
    except (ValueError, InvalidOperation, RecursionError):
        case['status'] = 'skipped'
        return 'unsupported expected JSON'
    try:
        actual = values(stdout.decode('utf-8').split('\n'))
        if actual != expected:
            return 'output mismatch'
    except (ValueError, InvalidOperation, RecursionError):
        return 'invalid JSON output'
    return None


def run_filter(case, binary):
    args = [binary, '-c', '-L', TESTS / 'modules', '--', case['filter']]
    with TemporaryFile() as source, TemporaryFile() as out, TemporaryFile() as err:
        source.write((case['input'] + '\n').encode('utf-8', errors='surrogateescape'))
        source.seek(0)
        with subprocess.Popen(args, stdin=source, stdout=out, stderr=err, env=ENV) as process:
            try:
                reason = wait_for_exit(process, case['stress'])
            finally:
                if process.poll() is None:
                    process.kill()
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    if not reason and (max(len(stdout), len(stderr)) >= MAX_OUTPUT or process.returncode == -signal.SIGXFSZ):
        reason = 'output limit'
    return process.returncode, stdout, stderr, reason


def exercise(case, binary, jq):
    if 'status' in case:
        return case
    # Fixtures specify values, including partial results, but omit CLI exit codes.
    expected, _, diagnostic, reason = run_filter(case, jq)
    if reason or expected < 0:
        case.update(status='skipped', source='reference', reason=reason or 'reference signal',
                    reference_exit=expected, stderr=diagnostic[:1024].decode(errors='replace'))
        return case
    case['expected_exit'] = expected
    status, stdout, stderr, reason = run_filter(case, binary)
    case['exit'] = status
    reason = reason or compare(case, status, stdout, stderr)
    if reason:
        case.setdefault('status', 'failed')
        case.update(reason=reason, stdout=stdout[:1024].decode(errors='replace'),
                    stderr=stderr[:1024].decode(errors='replace'))
    else:
        case['status'] = 'passed'
    return case


def counts(cases):
    counter = Counter()
    for case in cases:
        counter[case['status']] += 1
        if case.get('reason') == 'timeout':
            counter['timeouts'] += 1
        if case.get('reason') in ('memory limit', 'output limit'):
            counter['limits'] += 1
    return {name: counter[name] for name in ('passed', 'failed', 'skipped', 'timeouts', 'limits')}


def survey(cases, binary, jq, workers):
    for case in cases:
        case['stress'] = bool(STRESS.search(case.get('filter', '')))
    with ProcessPoolExecutor(workers, initializer=limit_worker) as pool:
        check = partial(exercise, binary=binary, jq=jq)
        normal = (case for case in cases if not case['stress'])
        results = list(pool.map(check, normal))
        # Only one depth or very large allocation probe may run at a time.
        for case in cases:
            if case['stress']:
                results.append(pool.submit(check, case).result())
    return sorted(results, key=lambda case: (case['suite'], case['line']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=min(4, os.cpu_count() or 1))
    evidence = Path(os.environ.get('GROUNDWORK_EVIDENCE_DIR', '.groundwork/tmp'))
    parser.add_argument('--output', type=Path, default=evidence / 'jq-survey.json')
    args = parser.parse_args()
    binary = args.binary.resolve()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        parser.error(f'Expected a compiled executable: {binary}')
    try:
        jq = reference().resolve()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.error(f'Cannot verify the jq reference: {error}')
    paths = sorted(TESTS.glob('*.test'))
    missing = SUITES - {path.stem for path in paths}
    if missing or not (TESTS / 'modules').is_dir():
        parser.error(f'Expected the complete jq 1.8.2 tests and modules in {TESTS}')
    cases = [case for path in paths for case in fixtures(path)]
    if {case['suite'] for case in cases} != {path.stem for path in paths}:
        parser.error('At least one upstream fixture file is empty')
    report = {'binary': str(binary), 'sha256': sha(binary.read_bytes()),
              'reference': str(jq), 'reference_sha256': sha(jq.read_bytes()),
              'workers': args.workers, 'timeout_s': TIMEOUT, 'memory_mib': MEMORY_MIB,
              'output_limit_bytes': MAX_OUTPUT, 'environment': ENV,
              'fixtures': {path.name: sha(path.read_bytes()) for path in paths}}
    results = survey(cases, binary, jq, args.workers)
    summary = {path.stem: counts(c for c in results if c['suite'] == path.stem) for path in paths}
    summary['total'] = counts(results)
    report.update(summary=summary, cases=results)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    for suite, count in summary.items():
        print(f"{suite:10} {count['passed']:4} passed   {count['failed']:4} failed   "
              f"{count['skipped']:4} skipped   ({count['timeouts']} timeouts, "
              f"{count['limits']} resource limits)")
    print(f'Survey evidence: {args.output}')
    if summary['total']['failed']:
        return 1
    return 2 if summary['total']['skipped'] else 0


if __name__ == '__main__':
    sys.exit(main())
