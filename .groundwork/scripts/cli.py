"""Compare the native Pear CLI with jq 1.8.2. Run from the project root."""

import hashlib
import json
import os
from pathlib import Path
import platform
from select import select
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns


SCRATCH = Path('.groundwork/tmp')
CANDIDATE = SCRATCH / 'pear-jq-smoke'
EVIDENCE = Path(os.environ.get('GROUNDWORK_EVIDENCE_DIR', SCRATCH / 'jq-smoke'))
MAC_SHA256 = '2d75340ba57a4b4b4c8708a21c2dc8e958a48aaa8bba13b27f77f6e4c0eca07e'
ROWS = 10_000
TRIALS = 5
FILTER = 'select(.status >= 400) | {id, service: .request.service, status}'
SUM_DURATION = 'reduce inputs as $r (0; . + $r.duration_ms)'
SAMPLES = [
    ('query', ['-c', '.items[] | select(.open) | {id, title}'],
     '{"items":[{"id":1,"open":false},{"id":2,"open":true,"title":"été"}]}', 0),
    ('pretty', ['-S', '.'], '{"b": [true, null], "a": "猫"}', 0),
    ('records', ['-r', '.name'], '{"name":"Ada"}\n{"name":"Lin"}\n', 0),
    ('stream', ['--stream', '-c', '.'], '{"a":[1,2],"b":[]}', 0),
    ('slurp', ['-sc', 'map(.count) | add'], '{"count":4}\n{"count":7}', 0),
    ('bindings', ['-nc', '--arg', 'key', 'items', '--argjson', 'n', '4',
                  '{($key): [range($n)]}'], '', 0),
    ('environment', ['-nc', '[$ENV.JQ_SAMPLE, env.JQ_SAMPLE, $ENV.MISSING, env.MISSING]'], '', 0),
    ('unicode', ['-c', 'explode | [., implode]'], r'"\u0000\u00e9\ud83c\udf50"', 0),
    ('colors', ['-Cc', '.'], '"pear"', 0),
    ('fallback-key', ['-c', '{(.name // "default"): .value}'], '{"name":"bob","value":42}', 0),
    ('interpolated-key', ['-c', r'{"\(.[])"}'], '{"a":"a","b":"b"}', 0),
    ('first-assignment', ['-c', 'first(.x = inputs), input'], '{}\n1\n2\n', 0),
    ('first-path', ['-c', 'first(path(.a,error("bad")))'], '{}', 0),
    ('update', ['-c', '.items[].qty |= . + 1'], '{"items":[{"qty":2},{"qty":5}]}', 0),
    ('generator', ['-nc', 'range(2;5) | ., . * .'], '', 0),
    ('reduce', ['-n', 'reduce inputs as $n (0; . + $n)'], '2\n5\n8\n', 0),
    ('false', ['-e', '.ok'], '{"ok":false}', 1),
    ('empty', ['-e', 'select(. > 10)'], '2', 4),
    ('syntax-error', ['.foo |'], 'null', 3),
    ('input-error', ['.'], '{"x":]', 5),
    ('runtime-error', ['-n', 'error("bad")'], '', 5),
    ('deep-json', ['-c', '.'], '[' * 140 + '1' + ']' * 140 + '\n2\n', 0),
    ('duplicate-key', ['-c', '.'], '{"id":1,"status":200,"id":2}', 0),
    ('number-literals', ['-c', '.'], '9007199254740993\n1.2300\n-0\n', 0),
    ('mixed-records', ['-r', '.request.service'],
     '{"request":{"service":"search"}} null\n{}\n{\n  "request":{"service":"billing"}\n}\n', 0),
    ('cursor-values', ['-r', '.request.service'],
     '{"request":{"service":"search"}}\n{"request":{"service":"a\\"b\\u0000c"}}\n'
     '{"request":{"service":9007199254740993}}\n{"request":{}}\n', 0),
    ('cursor-input-error', ['-r', '.request.service'],
     '{"request":{"service":"search"}}\n{"request":{"service":"billing"},"tags":[1,]}\n', 5),
    ('guarded-records', ['-c', FILTER],
     '{"id":1,"status":200}\n{"id":2,"status":200,"status":404}\n'
     '{"id":3,"status":500.00,"request":{"service":"billing"}}\n'
     '{"id":4,"status":503,"request":{"service":"search"}}\n', 0),
    ('optional-field', ['-r', '.request.service?'],
     '{"request":{"service":"search"}}\n{"request":false}\n{"request":{"service":"billing"}}\n', 0),
    ('shadow-select', ['-c', 'def select(f): .; ' + FILTER], '{"id":1,"status":200}', 0),
    ('reduce-integers', ['-n', SUM_DURATION],
     '{"duration_ms":9007199254740991}\n{"duration_ms":2}\n{"duration_ms":-9007199254740991}\n', 0),
    ('reduce-mixed', ['-n', SUM_DURATION],
     '{"duration_ms":7}\n{"duration_ms":0.5}\n{}\n{"duration_ms":3}\n', 0),
    ('reduce-overflow', ['-n', SUM_DURATION], '{"duration_ms":4611686018427387904}\n' * 2, 0),
    ('sorted-ties', ['-sc', 'sort_by(.duration_ms) | .[-2:] | map(.id)'],
     '{"id":3,"duration_ms":5}\n{"id":1,"duration_ms":9}\n{"id":2,"duration_ms":5}\n', 0),
    ('buffered-stream', ['-nc', 'range(15000)'], '', 0),
    ('buffered-error', ['-r', '.request.service'],
     '{\n  "request":{"service":"search"}\n}\n{"request":42}\n', 5),
]
LIVE_TIMEOUT = 1.0
LIVE_SAMPLES = [
    ('live-inputs', 'inputs', b'7\n', 'stdout', b'7\n'),
    ('live-first', 'first(inputs)', b'7\n', 'stdout', b'7\n'),
    ('live-range', 'range(0;1000000)', b'', 'stdout', b'0\n'),
    ('live-stderr', 'inputs | stderr | empty', b'"ready\\n"\n', 'stderr', b'ready\n'),
]


def save(name, data):
    (EVIDENCE / name).write_text(json.dumps(data, indent=2) + '\n')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def reference():
    path = SCRATCH / 'jq-macos-arm64'
    if sys.platform == 'darwin' and platform.machine() == 'arm64' and path.exists():
        if sha(path.read_bytes()) != MAC_SHA256:
            raise ValueError(f'{path} does not match the jq 1.8.2 release checksum')
    else:
        found = shutil.which('jq')
        if not found:
            raise ValueError('Install jq 1.8.2 on PATH or provide the macOS arm64 release binary')
        path = Path(found)
    with TemporaryDirectory(dir=SCRATCH) as home:
        version = subprocess.check_output([path, '--version'], env={'HOME': home}, timeout=5).strip()
    if version != b'jq-1.8.2':
        raise ValueError(f'{path}: expected jq-1.8.2, received {version!r}')
    return path


def run(exe, args, data, env, timeout=5):
    start = perf_counter_ns()
    try:
        p = subprocess.run([exe, *args], input=data, env=env, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {'status': 'timeout'}, None, None, None
    elapsed = (perf_counter_ns() - start) / 1e6
    result = {'status': p.returncode, 'stderr': p.stderr[:1024].decode(errors='replace')}
    return result, p.stdout, p.stderr, elapsed


def first_result(exe, args, data, stream, expected, env):
    with subprocess.Popen([exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0, env=env) as child:
        pipe = child.stderr if stream == 'stderr' else child.stdout
        start = monotonic()
        line = b''
        outcome = 'timeout'
        try:
            if data:
                child.stdin.write(data)
            # Keep stdin open. A readable pipe can still contain only part of a line.
            while len(line) < len(expected):
                remaining = LIVE_TIMEOUT - (monotonic() - start)
                if remaining <= 0 or not select([pipe], [], [], remaining)[0]:
                    break
                chunk = os.read(pipe.fileno(), len(expected) - len(line))
                if not chunk:
                    outcome = 'early EOF'
                    break
                line += chunk
                if b'\n' in line or len(line) == len(expected):
                    outcome = 'matched' if line == expected else 'wrong bytes'
                    break
        except BrokenPipeError:
            outcome = 'stdin closed'
        finally:
            elapsed = monotonic() - start
            if child.poll() is None:
                child.kill()
    return {'outcome': outcome, f'{stream}_bytes': repr(line), 'elapsed_ms': elapsed * 1000}


def samples(jq, env):
    cases = []
    for name, args, text, status in SAMPLES:
        case = {'name': name, 'args': args, 'stdin': text, 'expected_status': status}
        data = text.encode()
        case['jq'], expected, expected_err, _ = run(jq, args, data, env)
        case['pear'], actual, actual_err, _ = run(CANDIDATE, args, data, env)
        for binary, stdout in (('jq', expected), ('pear', actual)):
            if stdout is not None and len(stdout) > 1024:
                case[binary].update(stdout_length=len(stdout), stdout_sha256=sha(stdout))
            else:
                case[binary]['stdout_bytes'] = repr(stdout)
        case['passed'] = (case['jq']['status'] == case['pear']['status'] == status and
                          expected == actual)
        if name in ('syntax-error', 'runtime-error', 'buffered-error'):
            case['stderr_matches'] = expected_err is not None and expected_err == actual_err
            case['passed'] = case['passed'] and case['stderr_matches']
        cases.append(case)
    for name, program, data, stream, expected in LIVE_SAMPLES:
        args = ['--unbuffered', '-nc', program]
        case = {'name': name, 'args': args, 'stdin': data.decode(), 'stdin_open': True,
                'stream': stream, 'expected_first_bytes': repr(expected), 'timeout_s': LIVE_TIMEOUT}
        case['jq'] = first_result(jq, args, data, stream, expected, env)
        case['pear'] = first_result(CANDIDATE, args, data, stream, expected, env)
        case['passed'] = case['jq']['outcome'] == case['pear']['outcome'] == 'matched'
        cases.append(case)
    save('cli.json', cases)
    return [case['name'] for case in cases if not case['passed']], len(cases)


def workload():
    records, expected = [], []
    for i in range(ROWS):
        service = ('search', 'billing', 'catalog')[i % 3]
        status = (200, 201, 404, 204, 503)[i % 5]
        record = {'id': i, 'request': {'service': service, 'path': f'/api/items/{i % 700}'},
                  'status': status, 'duration_ms': i % 153, 'cached': i % 2 == 0}
        records.append(json.dumps(record) + '\n')
        if status >= 400:
            expected.append(f'{{"id":{i},"service":"{service}","status":{status}}}\n')
    return ''.join(records).encode(), ''.join(expected).encode()


def benchmark(jq, env):
    data, expected = workload()
    evidence = {'args': ['-c', FILTER], 'rows': ROWS, 'bytes': len(data), 'sha256': sha(data),
                'expected_rows': expected.count(b'\n'), 'expected_sha256': sha(expected), 'runs': []}
    times = {'pear': [], 'jq': []}
    binaries = [('jq', jq), ('pear', CANDIDATE)]
    for trial in range(TRIALS + 1):
        for name, exe in binaries:
            result, stdout, _, elapsed = run(exe, evidence['args'], data, env, timeout=30)
            result.update(binary=name, trial=trial, warmup=trial == 0, passed=False)
            evidence['runs'].append(result)
            if stdout is not None:
                result.update(ms=elapsed, rows=stdout.count(b'\n'), sha256=sha(stdout),
                              passed=result['status'] == 0 and stdout == expected)
                if trial:
                    times[name].append(elapsed)
        if not all(row['passed'] for row in evidence['runs']):
            save('jsonl.json', evidence)
            return []
        binaries.reverse()
    evidence['median_ms'] = {key: median(values) for key, values in times.items()}
    save('jsonl.json', evidence)
    return [{'name': f'{key}-median', 'unit': 'ms', 'value': ms}
            for key, ms in evidence['median_ms'].items()]


def main():
    SCRATCH.mkdir(exist_ok=True)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    jq = reference()
    subprocess.run(['pear', 'compile', 'main.pr', '-O', '3', '-o', CANDIDATE], check=True)
    with TemporaryDirectory(dir=SCRATCH) as home:
        env = {'HOME': home, 'LC_ALL': 'C', 'TZ': 'UTC'}
        failed, total = samples(jq, dict(env, JQ_SAMPLE='pear', JQ_COLORS='31:32:33:34:35:36:37:30'))
        metrics = benchmark(jq, env)
    summary = f'{total - len(failed)}/{total} CLI samples matched jq 1.8.2.'
    if failed:
        summary += ' Failed: ' + ', '.join(failed) + '.'
    if metrics:
        summary += f' JSONL output matched for {ROWS} input rows. Medians: ' + ', '.join(
            f"{m['name']} {m['value']:.2f} ms" for m in metrics) + '.'
    else:
        summary += ' The JSONL workload failed. No valid timing comparison.'
    passed = not failed and bool(metrics)
    status = 'passed' if passed else 'failed'
    save('result.json', {
        'context': {'reference': str(jq), 'version': 'jq-1.8.2', 'rows': ROWS, 'trials': TRIALS,
                    'candidateSha256': sha(CANDIDATE.read_bytes()), 'referenceSha256': sha(jq.read_bytes())},
        'observations': [{'status': status, 'observed': summary, 'evidence': ['cli.json', 'jsonl.json']}],
        'measurements': metrics,
        'facts': {'conditions': [{'metric': m['name'], 'checks': ['jq-smoke']} for m in metrics]},
    })
    print(summary, f'Evidence: {EVIDENCE}')
    return 0 if passed else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f'Cannot run CLI comparison: {error}', file=sys.stderr)
        sys.exit(2)
