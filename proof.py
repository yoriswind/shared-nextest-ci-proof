"""Exercise the exact shared action's CLI with real Nextest archive execution."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
RANKER_HEAD = '09b0b7adb2bbf2e529f9d5cc19b479b21e265e18'
FAILURE = ('ui', 'tests::z_related_pressure_contract')
NEW = ('ui', 'tests::z_new_pressure_range_passes')
FIXED = ('ui', 'tests::m_fixed_input_safety')
ORDINARY = ('ui', 'tests::a_ordinary_panel_layout')
IGNORED = ('control', 'tests::z_ignored_control')
STATUS = re.compile(r'^\s*(PASS|FAIL|SKIP)\s+\[[^]]*\]\s+(?:\([^)]*\)\s+)?(\S+)\s+(\S+)')
PINNED_BYTES = {
    'proof-actions/rank-nextest-tests/Cargo.lock': '16862939ccc5bf01808785f78796a55091260a81f4e87b4be672a143ef0f9c12',
    'proof-actions/rank-nextest-tests/Cargo.toml': 'b6700443ab0d05443786800b8677b28b0913c2cecdb639456f8d04c66e693662',
    'proof-actions/rank-nextest-tests/README.md': '221e791a48b9d006cd32dac43c1c47be123de3a1d3fe316a27c9231763978051',
    'proof-actions/rank-nextest-tests/action.yml': '3aa226d2d1fdfdcadde03b13fce77a0cabba8a8937834d06abbd5307f4e698a3',
    'proof-actions/rank-nextest-tests/src/lib.rs': 'b714fe4675add35444b6c3f27496ae1b11ba2f3e15c8505c380a4a53cb162c31',
    'proof-actions/rank-nextest-tests/src/main.rs': 'e4eb8521e65202be252aecb8a68c96eac8c03e16b08b5e4221fe07eb58873258',
    'proof-actions/rank-nextest-tests/tests/ranking.rs': '7dda2e34d261542c56c1888ad3efe7a3e55524b6e2e6cc0a5751f5386c23d10a',
    'proof-actions/select-platforms/select_platforms.py': 'bea1be671e440b133ca70d99020fbe3156f558f2487641eb069642eb0a56022e',
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def command(root, *args):
    return subprocess.check_output(args, cwd=root, timeout=90)


def proposed_merge(root):
    shutil.copytree(HERE / 'fixture', root)
    git = lambda *args: command(root, 'git', *args).decode().strip()
    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 'CI Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    git('add', '.')
    git('commit', '-qm', 'Fixture base')
    base = git('rev-parse', 'HEAD')
    git('switch', '-qc', 'proposal')
    brush = root / 'brush/src/lib.rs'
    text = brush.read_text()
    assert text.count('pub const DEFAULT_PRESSURE: u8 = 7;') == 1
    brush.write_text(text.replace('pub const DEFAULT_PRESSURE: u8 = 7;', 'pub const DEFAULT_PRESSURE: u8 = 8;'))
    ui = root / 'ui/src/lib.rs'
    text = ui.read_text()
    marker = '// HOSTED_PROOF_INSERT_NEW_TEST'
    new_test = '#[test]\n    fn z_new_pressure_range_passes() { assert!((1..=10).contains(&brush::pressure())); }'
    assert text.count(marker) == 1
    ui.write_text(text.replace(marker, new_test))
    git('add', '.')
    git('commit', '-qm', 'Change brush default and add a passing probe')
    git('switch', '-q', 'main')
    git('merge', '-q', '--no-ff', '-m', 'Proposed fixture merge', 'proposal')
    assert git('rev-parse', 'HEAD^1') == base
    paths = command(root, 'git', 'diff', '--name-only', '--no-renames', '-z', base, 'HEAD')
    assert set(paths.decode().split('\0')) == {'brush/src/lib.rs', 'ui/src/lib.rs', ''}
    old = git('show', f'{base}:ui/src/lib.rs')
    assert marker in old and 'z_related_pressure_contract' in old
    assert ui.read_text().replace(new_test, marker).strip() == old
    return {'base': base, 'merge': git('rev-parse', 'HEAD'), 'tree': git('rev-parse', 'HEAD^{tree}')}, paths


def stock_cases(listing):
    return {(suite['binary-id'], name): test['ignored'] for suite in listing['rust-suites'].values()
            for name, test in suite['testcases'].items() if test['filter-match']['status'] == 'matches'}


def exact_filter(identities):
    return '(' + ' | '.join(f'(binary_id(={binary}) & test(={test}))' for binary, test in sorted(identities)) + ')'


def affected_plan(metadata_path, source, changed, evidence):
    # Fixture adapter for the already-existing selector. The Rust ranker only reads its facts.
    spec = importlib.util.spec_from_file_location('fixture_selector', HERE / 'proof-actions/select-platforms/select_platforms.py')
    selector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selector)
    metadata = json.loads(metadata_path.read_bytes())
    workspace = selector.Workspace(Path(metadata['workspace_root']), metadata)
    members = set(metadata['workspace_members'])
    ids = {p['name']: p['id'] for p in metadata['packages'] if p['id'] in members}
    roots = []
    for path in changed:
        for reader in sorted(workspace.readers(path)):
            roots.append({'package_id': ids[reader], 'path': path, 'relation': 'declared-input'})
        owner = workspace.owner(path)
        if owner is not None:
            roots.append({'package_id': ids[owner], 'path': path, 'relation': 'changed-member'})
    return {'version': 1, 'source': source, 'changed_paths': changed,
            'roots': roots, 'dependents': {ids[name]: sorted(ids[p] for p in children)
                                         for name, children in workspace.dependents.items()},
            'evidence': evidence}


def filters_for(caller, listing):
    if caller == 'vector-style':
        return ('package(=brush) | package(=ui)', 'package(=desktop) | package(=control)')
    # Keep the observed UI cohort together but split the other archive's exact case list.
    cases = sorted(stock_cases(listing))
    left = {identity for identity in cases if identity[0] == 'ui'}
    for index, identity in enumerate(case for case in cases if case[0] != 'ui'):
        if index % 2 == 0:
            left.add(identity)
    return exact_filter(left), exact_filter(set(cases) - left)


def run_arm(root, args, log, selected):
    started = time.monotonic()
    nextest_start = first_failure = None
    results, transcript = [], []
    with subprocess.Popen(args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding='utf-8', errors='replace') as process:
        for line in process.stdout:
            transcript.append(line)
            if re.search(r'^\s*Starting \d+ tests?', line):
                nextest_start = time.monotonic()
            match = STATUS.match(line)
            if match and (match[2], match[3]) in selected:
                results.append(list(match.groups()))
                if match[1] == 'FAIL' and first_failure is None:
                    assert nextest_start is not None
                    first_failure = time.monotonic() - nextest_start
        code = process.wait()
    log.write_text(''.join(transcript), encoding='utf-8')
    return {'exit': code, 'observed_seconds': time.monotonic() - started,
            'first_failure_since_nextest_start_seconds': first_failure, 'outcomes_in_order': results}


def advisory_shadow(root, groups, actual):
    protected = {'2'}
    full = {'1', '2'}

    def preview(scores, limit, *, inputs_known=True, proposed=None):
        selected = full if proposed is None else set(proposed)
        if not inputs_known or selected != full or set(scores) != full:
            return []
        return sorted(g for g, (score, reason) in scores.items() if g not in protected and score is not None
                      and score <= limit and (score > 0 or reason == 'verified-unaffected'))

    # Illustrative slider numbers exercise inclusive boundaries without calibrating test risk.
    thresholds = [Decimal('0.0'), Decimal('0.1'), Decimal('0.2')]
    slider = {}
    for label, score, reason in [('exact-zero', '0.0', 'verified-unaffected'),
                                 ('rounded-zero', '0.0', 'weak'), ('lower-boundary', '0.1', 'weak'),
                                 ('upper-boundary', '0.2', 'weak'), ('unknown', None, 'unknown')]:
        scores = {'1': (Decimal(score) if score is not None else None, reason), '2': (Decimal('0.0'), 'verified-unaffected')}
        values = [preview(scores, t) for t in thresholds]
        assert all(set(a) <= set(b) for a, b in zip(values, values[1:]))
        slider[label] = dict(zip(map(str, thresholds), values))
    assert slider['exact-zero']['0.0'] == ['1'] and slider['rounded-zero']['0.2'] == []
    assert slider['lower-boundary']['0.0'] == [] and slider['lower-boundary']['0.1'] == ['1']
    assert slider['upper-boundary']['0.1'] == [] and slider['upper-boundary']['0.2'] == ['1']
    assert slider['unknown']['0.2'] == []
    ui_source = (root / 'ui/src/lib.rs').read_text()
    assert 'include_str!' in ui_source and '#[path' in ui_source
    git_files = command(root, 'git', 'ls-files', 'docs', 'shared').decode().splitlines()
    assert any(p.startswith('docs/') for p in git_files) and any(p.startswith('shared/') for p in git_files)
    zero = {'1': (Decimal(0), 'verified-unaffected'), '2': (Decimal(0), 'verified-unaffected')}
    full_fallback = ['compiled-doc base read', 'hidden shared module', 'rename or deletion with unknown old inputs', 'unknown reach', 'missing evidence']
    for _ in full_fallback:
        assert preview(zero, Decimal('.2'), inputs_known=False) == []
    assert preview(zero, Decimal('.2'), proposed=['1']) == []
    assert preview(zero, Decimal('.2'), proposed=['99', '2']) == []
    assert set().union(*(set(shard) for shard in groups)) == set(actual)
    assert actual[FAILURE] == 'FAIL' and actual[NEW] == 'PASS'
    failure_owner = str(next(i for i, shard in enumerate(groups, 1) if FAILURE in shard))
    assert failure_owner == '1'
    wrong_omission = preview(zero, Decimal(0))
    assert failure_owner in wrong_omission and any(actual[test] == 'FAIL' for test in groups[0])
    return {'slider': slider, 'full_fallback': full_fallback,
            'missing_required_and_malformed_plan': 'full', 'unchanged_failure_wrongly_omitted': 'unsafe in full comparator',
            'compiled_reader_note': 'Actual fixture source checked; policy controls are report-only inputs, not production selector output.'}


def main(caller, output):
    output.mkdir(parents=True)
    verify_source()
    ranker = os.environ['RANKER_PATH']
    os.environ.update(GIT_AUTHOR_DATE='2026-11-30T00:00:00Z', GIT_COMMITTER_DATE='2026-11-30T00:00:00Z')
    root = output.parent / 'tested-workspace'
    revision, paths = proposed_merge(root)
    changed = output / 'changed-files'
    changed.write_bytes(paths)
    archive = output.parent / 'fixture.tar.zst'
    build_start = time.monotonic()
    command(root, 'cargo', 'nextest', 'archive', '--workspace', '--locked', '--archive-file', str(archive))
    build_seconds = time.monotonic() - build_start
    archive_hash = digest(archive)
    extract = output.parent / 'listed'
    extract.mkdir()
    nextest = ['cargo', 'nextest']
    common = ['--archive-file', str(archive), '--profile', 'ci', '--color', 'never']
    list_base = [*nextest, 'list', *common, '--message-format', 'json', '--run-ignored', 'all']
    full_list = json.loads(command(root, *list_base, '--extract-to', str(extract)))
    metadata = extract / 'target/nextest/cargo-metadata.json'
    assert metadata.is_file()
    filters = filters_for(caller, full_list)
    evidence = [{'binary_id': 'ui', 'test_name': NEW[1], 'path': 'ui/src/lib.rs', 'relation': 'changed-test'},
                {'binary_id': 'ui', 'test_name': FAILURE[1], 'path': 'brush/src/lib.rs', 'relation': 'behavior-contract'}]
    facts = output / 'affected-plan.json'
    write(facts, affected_plan(metadata, revision, [p for p in paths.decode().split('\0') if p], evidence))
    groups, extra_args, plans = [], [], []
    for number, shard_filter in enumerate(filters, 1):
        args = ['-E', shard_filter]
        listing = output / f'listed-{number}.json'
        listing.write_bytes(command(root, *list_base, *args))
        groups.append(stock_cases(json.loads(listing.read_bytes())))
        ranked = output / f'rank-{number}'
        checked = [ranker, str(facts), str(listing), revision['merge'], revision['base'], revision['tree'], '30']
        if number == 1:
            stale = output / 'stale-rank'
            bad = subprocess.run([*checked[:3], 'a' * 40, *checked[4:], str(stale)], cwd=root,
                                 capture_output=True, text=True, timeout=20)
            assert bad.returncode != 0 and 'different tested' in bad.stderr and not stale.exists()
        command(root, *checked, str(ranked))
        config = ranked / 'priority.toml'
        overlay = ['--tool-config-file', f'craft-rank:{config}'] if config.exists() else []
        after = json.loads(command(root, *list_base, *args, *overlay))
        assert stock_cases(after) == groups[-1]
        extra_args.append(overlay)
        plans.append(json.loads((ranked / 'plan.json').read_bytes()))
    assert not (set(groups[0]) & set(groups[1]))
    assert set(groups[0]) | set(groups[1]) == set(stock_cases(full_list))
    assert all(identity in groups[0] for identity in (FIXED, NEW, FAILURE, ORDINARY))
    assert any(IGNORED in shard and shard[IGNORED] for shard in groups)
    first = {(row['binary_id'], row['test_name']): row for row in plans[0]}
    assert first[NEW]['priority'] > first[FAILURE]['priority'] > first[ORDINARY]['priority']
    results = {}
    run_base = [*nextest, 'run', *common, '--status-level', 'all', '--final-status-level', 'none']
    for green_control in (False, True):
        for ranked in (False, True):
            name = ('passing-controls-' if green_control else 'full-') + ('ranked' if ranked else 'ordinary')
            start = time.monotonic()
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = []
                for idx, group_filter in enumerate(filters):
                    if green_control:
                        group_filter = f'({group_filter}) & not {exact_filter([FAILURE])}'
                    args = [*run_base, '-E', group_filter, *(extra_args[idx] if ranked else [])]
                    selected = set(groups[idx]) - ({FAILURE} if green_control else set())
                    pending.append(pool.submit(run_arm, root, args, output / f'{name}-{idx+1}.log', selected))
                shards = [item.result() for item in pending]
            results[name] = {'elapsed_seconds': time.monotonic() - start, 'sum_shard_seconds': sum(s['observed_seconds'] for s in shards), 'shards': shards}
    def outcomes(shard):
        return Counter(tuple(row) for row in shard['outcomes_in_order'])
    for mode in ('full-', 'passing-controls-'):
        ordinary, ranked = [results[mode + arm]['shards'] for arm in ('ordinary', 'ranked')]
        for idx, (baseline, candidate) in enumerate(zip(ordinary, ranked)):
            expected_exit = 100 if mode == 'full-' and idx == 0 else 0
            assert baseline['exit'] == candidate['exit'] == expected_exit, (mode, baseline, candidate)
            assert outcomes(baseline) == outcomes(candidate)
    base_first = results['full-ordinary']['shards'][0]['outcomes_in_order']
    rank_first = results['full-ranked']['shards'][0]['outcomes_in_order']
    index = lambda rows, case: next(i for i, row in enumerate(rows) if tuple(row[1:]) == case)
    assert index(base_first, FIXED) == index(rank_first, FIXED) == 0
    assert index(base_first, ORDINARY) < index(base_first, FAILURE)
    assert index(rank_first, NEW) < index(rank_first, FAILURE) < index(rank_first, ORDINARY)
    observed = {(binary, test): status for run in results['full-ordinary']['shards'] for status, binary, test in run['outcomes_in_order']}
    assert observed[IGNORED] == 'SKIP'
    shadow = advisory_shadow(root, groups, observed)
    assert digest(archive) == archive_hash
    receipt = {'caller': caller, 'ranker_revision': RANKER_HEAD, 'ranker_binary_sha256': digest(Path(ranker)),
               'stale_plan_rejected': True, 'tested': revision, 'archive_sha256': archive_hash, 'one_build_seconds': build_seconds,
               'results': results, 'advisory_shadow': shadow, 'scope': 'Original small fixture, Linux. Passing controls use the same archive with only the deliberate failing case excluded.'}
    write(output / 'PROOF.json', receipt)
    print(json.dumps(receipt, indent=2))


def verify_source():
    for path, expected in PINNED_BYTES.items():
        assert digest(HERE / path) == expected, path
    print(f'Shared Rust ranker {RANKER_HEAD}')


if __name__ == '__main__':
    if sys.argv[1:] == ['--verify-source']:
        verify_source()
    else:
        main(sys.argv[1], Path(sys.argv[2]))
