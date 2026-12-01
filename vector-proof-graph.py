"""VectorCraft adapter for the isolated hosted ranking comparator."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import re
import subprocess
import sys
import time


def execute(*command, **options):
    return subprocess.run(command, check=True, **options)


def git(*args):
    return subprocess.check_output(['git', *args]).decode().strip()


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def digest(path):
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def bind(case):
    source = case['source']
    head = source['merge']
    assert git('rev-parse', 'HEAD') == head
    assert git('rev-parse', f'{head}^1') == source['base']
    assert git('rev-parse', f'{head}^{{tree}}') == source['tree']
    assert git('diff', '--name-only', source['base'], head).splitlines() == case['changed_paths']
    return source


def unpack(archive, extraction):
    extraction.mkdir()
    execute('cargo', 'nextest', 'list', '--archive-file', str(archive), '--workspace-remap', str(Path.cwd()),
            '--extract-to', str(extraction), '--list-type', 'binaries-only', stdout=subprocess.DEVNULL)
    target = extraction / 'target'
    return ['--cargo-metadata', str(target / 'nextest/cargo-metadata.json'),
            '--binaries-metadata', str(target / 'nextest/binaries-metadata.json'),
            '--workspace-remap', str(Path.cwd()), '--target-dir-remap', str(target)]


def inventories(arguments, invocations, payload):
    common = ['cargo', 'nextest', 'list', *arguments, '--color', 'never', '--message-format', 'json']
    with (payload / 'all-discovered.json').open('wb') as file:
        execute(*common, '--run-ignored', 'all', stdout=file)
    for invocation in invocations:
        selection = invocation['selection']
        if '--no-tests=pass' in selection:
            selection = [arg for arg in selection if arg != '--no-tests=pass']
        with (payload / f'{invocation["id"]}.inventory.json').open('wb') as file:
            execute(*common, *selection, stdout=file)


def produce(case_dir, graph, payload, provider):
    case = read(case_dir / 'exact-inputs.json')
    source = bind(case)
    patch = case_dir / 'ci-plan-export.patch'
    assert digest(patch) == case['instrumentation']['sha256']
    execute('git', 'apply', '--check', '--whitespace=error', str(patch))
    execute('git', 'apply', '--whitespace=error', str(patch))
    plan = json.loads(subprocess.check_output(['cargo', 'xtask', 'ci', 'rank-proof-plan']))
    assert plan['version'] == 1 and [row['shard'] for row in plan['shards']] == list(range(1, 7))
    assert plan['shards'][-1]['checks'] and {row['archive_graph'] for row in plan['shards'][:-1]} == {1, 3, 4, 5}
    rows = [row for row in plan['shards'] if row.get('archive_graph') == graph]
    packages, targets = rows[0]['package_args'], rows[0]['target_args']
    assert all(row['package_args'] == packages and row['target_args'] == targets for row in rows)
    execute('git', 'apply', '--reverse', str(patch))
    execute('git', 'diff', '--exit-code', 'HEAD', '--')
    # Compile clean landed product and test bytes, after reverting plan-only instrumentation.
    payload.mkdir(parents=True)
    archive = payload / 'suite.tar.zst'
    execute('cargo', 'nextest', 'archive', '--locked', '--archive-file', str(archive), *packages, *targets)
    extraction = payload.parent / 'producer-extract'
    remap = unpack(archive, extraction)
    invocations = [{'id': f'{row["shard"]}-{index + 1}', 'shard': row['shard'], 'selection': selection,
                    'fixed': graph == 1 and index != 0}
                   for row in rows for index, selection in enumerate(row['nextest_runs'])]
    if graph == 1:
        assert [item['fixed'] for item in invocations] == [False, True, False, True]
    inventories(remap, invocations, payload)
    cargo_metadata = extraction / 'target/nextest/cargo-metadata.json'
    (payload / 'cargo-metadata.json').write_bytes(cargo_metadata.read_bytes())
    export = [sys.executable, str(provider / 'export-full-ci-proof-plan.py'), '--checkout', str(Path.cwd()),
              '--selector', str(provider / 'select_platforms.py'), '--metadata', str(payload / 'cargo-metadata.json'),
              '--merge', source['merge'], '--base', source['base'], '--tree', source['tree']]
    reviewed = case_dir / 'reviewed-test-evidence.json'
    if reviewed.is_file():
        export.extend(['--evidence', str(reviewed)])
    facts = payload / 'affected.json'
    exported = subprocess.run([*export, str(facts)], capture_output=True, text=True)
    facts_hash = None
    export_error = None
    if exported.returncode:
        export_error = exported.stderr.strip() or f'export exited with {exported.returncode}'
    else:
        assert read(facts)['source'] == source
        facts_hash = digest(facts)
    write(payload / 'binding.json', {'source': source, 'pr': case['pr'], 'graph': graph, 'invocations': invocations,
                                     'instrumentation_sha256': digest(patch), 'archive_sha256': digest(archive),
                                     'facts_sha256': facts_hash, 'facts_error': export_error, 'plan': rows})


def producer_checks(payload):
    """Keep these real commands independently visible even during the red comparator."""
    rows = read(payload / 'binding.json')['plan']
    commands = []
    for row in rows:
        docs = row['doctest_package_args']
        if docs:
            commands.append(['cargo', 'test', *docs, '--doc'])
        if row['i18n_report']:
            commands.append(['cargo', 'test', *row['package_args'], *row['target_args'], '--',
                             'i18n::tests::untranslated_report', '--exact', '--nocapture'])
    outcomes = [subprocess.run(command).returncode for command in commands]
    write(payload / 'producer-checks.json', {'commands': commands, 'returncodes': outcomes})
    return 1 if any(outcomes) else 0


def run_shard(case_dir, payload, shard, evidence, ranker):
    source = bind(read(case_dir / 'exact-inputs.json'))
    binding = read(payload / 'binding.json')
    assert source == binding['source']
    archive = payload / 'suite.tar.zst'
    assert digest(archive) == binding['archive_sha256']
    evidence.mkdir(parents=True)
    remap = unpack(archive, evidence.parent / 'consumer-extract')
    facts = payload / 'affected.json'
    (evidence / 'all-discovered.json').write_bytes((payload / 'all-discovered.json').read_bytes())
    facts_error = binding['facts_error']
    if not facts_error:
        if not facts.is_file() or digest(facts) != binding['facts_sha256'] or read(facts)['source'] != source:
            facts_error = 'The graph facts are missing or their source binding does not match.'
        else:
            (evidence / facts.name).write_bytes(facts.read_bytes())
    outcomes = []
    selected = [invocation for invocation in binding['invocations'] if invocation['shard'] == shard]
    assert selected
    for invocation in selected:
        identity = invocation['id']
        inventory = payload / f'{identity}.inventory.json'
        (evidence / inventory.name).write_bytes(inventory.read_bytes())
        command = ['cargo', 'nextest', 'run', *remap, '--color', 'never', '--no-fail-fast', *invocation['selection']]
        log = evidence / f'{identity}.nextest.log'
        start = time.monotonic()
        first_failure = None
        with log.open('wb') as file, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            for line in process.stdout:
                file.write(line)
                if first_failure is None and re.match(rb'^\s*(FAIL|TIMEOUT|ABORT|LEAK|SEGFAULT)\s+\[', line):
                    first_failure = time.monotonic() - start
            result = process.wait()
        outcomes.append({'invocation': invocation, 'exit': result, 'seconds': time.monotonic() - start,
                         'first_failure_seconds': first_failure, 'inventory_sha256': digest(inventory), 'log_sha256': digest(log)})
    for invocation, outcome in zip(selected, outcomes, strict=True):
        if invocation['fixed']:
            outcome['ranking'] = 'fixed-pin-batch'
            continue
        if facts_error or not ranker or not ranker.is_file():
            outcome['ranking_error'] = facts_error or 'The same-workflow ranker executable is unavailable.'
            continue
        identity = invocation['id']
        inventory = payload / f'{identity}.inventory.json'
        rankings = evidence / f'{identity}.ranking'
        ranked = subprocess.run([str(ranker), str(facts), str(inventory), source['merge'], source['base'], source['tree'], '30', str(rankings)],
                                capture_output=True, text=True)
        if ranked.returncode:
            outcome['ranking_error'] = ranked.stderr.strip() or f'ranker exited with {ranked.returncode}'
        else:
            outcome['ranking'] = 'advisory'
    write(evidence / 'RESULT.json', {'source': source, 'shard': shard, 'archive_sha256': binding['archive_sha256'],
                                     'mode': 'one ordinary run per original invocation; rankings are advisory. Continue all selected tests and return failures.',
                                     'invocations': outcomes})
    return 1 if any(item['exit'] != 0 for item in outcomes) else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', choices=['produce', 'producer-checks', 'run-shard'])
    parser.add_argument('--case', type=lambda value: Path(value).resolve())
    parser.add_argument('--graph', type=int, choices=[1, 3, 4, 5])
    parser.add_argument('--payload', required=True, type=lambda value: Path(value).resolve())
    parser.add_argument('--evidence', type=lambda value: Path(value).resolve())
    parser.add_argument('--shard', type=int, choices=[1, 2, 3, 4, 5])
    parser.add_argument('--ranker', type=lambda value: Path(value).resolve())
    parser.add_argument('--provider-tools', type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    if args.stage == 'produce':
        produce(args.case, args.graph, args.payload, args.provider_tools)
    elif args.stage == 'producer-checks':
        return producer_checks(args.payload)
    else:
        return run_shard(args.case, args.payload, args.shard, args.evidence, args.ranker)
    return 0


if __name__ == '__main__':
    sys.exit(main())
