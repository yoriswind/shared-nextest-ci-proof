"""Generate report-only cutoff comparisons from an identified full-suite result."""

import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re


THRESHOLDS = tuple(map(Decimal, ('0.0', '0.1', '0.2', '0.5', '0.8', '0.85', '0.9', '0.95')))
IDENTITY = ('platform', 'shard', 'job', 'binary_id', 'test_name')
TERMINAL = {'pass', 'fail', 'ignored', 'filtered'}
NEXTEST_COMPLETION = re.compile(
    r'^\s*(PASS|FAIL|TIMEOUT|ABORT|LEAK|SEGFAULT)\s+\[\s*(\d+(?:\.\d+)?)s\]\s+'
    r'\(\d+/\d+\)\s+(\S+)\s+(.+?)\s*$'
)


def nextest_outcomes(log):
    """Read counted completion lines. The later failure summary repeats some identities."""
    for line in log.splitlines():
        match = NEXTEST_COMPLETION.fullmatch(line)
        if match:
            status, seconds, binary, test = match.groups()
            yield dict(binary_id=binary, test_name=test,
                       result='pass' if status == 'PASS' else 'fail', elapsed_seconds=float(seconds))


def merge_full_observations(evidence):
    """Join one full run's advisory plan and observed outcomes by exact test identity."""
    rows = []
    gaps = []
    scopes = set()
    for invocation in evidence['invocations']:
        scope = tuple(invocation[key] for key in IDENTITY[:3])
        if scope in scopes:
            raise ValueError(f'duplicate invocation scope: {scope!r}')
        scopes.add(scope)
        run = invocation['run']
        if run['binding'] != invocation['binding']:
            raise ValueError(f'archive, source or configuration mismatch: {scope!r}')
        plan = {(case['binary_id'], case['test_name']): case for case in invocation['plan']}
        if len(plan) != len(invocation['plan']):
            raise ValueError(f'duplicate listed test identity: {scope!r}')
        fixed = {(case['binary_id'], case['test_name']): case['reason']
                 for case in invocation.get('fixed_tests', [])}
        if fixed.keys() - plan.keys() or any(not reason for reason in fixed.values()):
            raise ValueError(f'fixed test lacks an exact inventory match or reason: {scope!r}')
        outcomes = run['outcomes'] if 'outcomes' in run else list(nextest_outcomes(run['nextest_log']))
        results = {(row['binary_id'], row['test_name']): row for row in outcomes}
        if len(results) != len(outcomes):
            raise ValueError(f'duplicate result identity: {scope!r}')
        unexpected = results.keys() - plan.keys()
        if unexpected:
            gaps.append({'scope': scope, 'problem': 'outcomes outside the exact inventory',
                         'identities': sorted(unexpected)})
        for key, case in sorted(plan.items()):
            eligibility = case['eligibility']
            eligibility_fallback = {'ignored': 'ignored', 'outside-filter': 'filtered'}.get(eligibility, 'not-run')
            observed = results.get(key, {})
            status = observed.get('result', eligibility_fallback)
            seconds = observed.get('elapsed_seconds')
            if eligibility == 'selected' and status not in {'pass', 'fail'}:
                gaps.append({'scope': scope, 'identity': key, 'result': status,
                             'problem': 'selected test lacks an executed terminal result'})
            elif eligibility != 'selected' and status in {'pass', 'fail'}:
                gaps.append({'scope': scope, 'identity': key, 'result': status,
                             'problem': 'test executed outside its recorded selection'})
            row = dict(case, **dict(zip(IDENTITY[:3], scope)), result=status, elapsed_seconds=seconds)
            if key in fixed:
                row['mandatory_reason'] = fixed[key]
            rows.append(row)

    expected = {tuple(row[key] for key in IDENTITY[:3]) for row in evidence['expected_invocations']}
    if scopes != expected:
        gaps.append({'problem': 'full invocation set mismatch',
                     'missing': sorted(expected - scopes), 'unexpected': sorted(scopes - expected)})
    actual_checks = {row['job']: row['status'] for row in evidence['fixed_checks']}
    for job in evidence['required_workflow_jobs']:
        status = actual_checks.get(job)
        if status not in {'pass','fail'}:
            gaps.append({'problem': 'fixed check lacks an executed terminal result', 'job': job, 'status': status})
    if len(actual_checks) != len(evidence['fixed_checks']):
        raise ValueError('duplicate fixed check identity')
    return {**evidence, 'rows': rows, 'full_comparator_complete': not gaps,
            'coverage_gaps': gaps}


def summarize(data, input_digest):
    if data['score_definition'] != 'rust-ranker-v1-ordinal-100':
        raise ValueError('unrecognized score definition')
    rows = {}
    scores = {}
    for entry in data['rows']:
        identity = tuple(entry[key] for key in IDENTITY)
        if identity in rows:
            raise ValueError(f'duplicate exact test identity: {identity!r}')
        rows[identity] = entry
        score = entry['relevance']
        seconds = entry.get('elapsed_seconds')
        if seconds is not None and (type(seconds) not in (int, float) or not 0 <= seconds < float('inf')):
            raise ValueError('observed test duration must be a finite nonnegative number')
        if score is not None:
            if type(score) is not int or not 0 <= score <= 100:
                raise ValueError('relevance must be an ordinal integer from 0 to 100')
            if score == 0 and not entry.get('verified_unaffected_reason'):
                raise ValueError('zero requires explicit verified-unaffected evidence')
            scores[identity] = Decimal(score) / 100
    checked = {identity for identity, row in rows.items() if row['eligibility'] == 'selected'}
    unknown = checked - scores.keys()
    forced = {k for k in checked if rows[k].get('mandatory_reason')}
    complete = bool(data['full_comparator_complete']) and all(rows[k]['result'] in {'pass','fail'} for k in checked)
    if any(row['result'] not in TERMINAL | {'not-run', 'cancelled'} for row in rows.values()):
        raise ValueError('invalid full-result status')
    cutoffs = sorted({*THRESHOLDS, *(scores[k] for k in checked - unknown - forced)})
    eligible = checked - unknown - forced

    def omit(threshold):
        return {k for k in eligible if scores[k] <= threshold}

    def as_rows(identities):
        return [dict(zip(IDENTITY, k)) for k in sorted(identities)]

    zero = omit(Decimal('0.0'))
    previous = set()
    previous_threshold = None
    comparisons = []
    for threshold in cutoffs:
        removed = omit(threshold)
        by_group = Counter(k[:3] for k in removed)
        removed_durations = [rows[k]['elapsed_seconds'] for k in removed
                             if rows[k].get('elapsed_seconds') is not None]
        threshold_text = str(threshold.quantize(Decimal('0.01')))
        comparisons.append({
            'threshold': threshold_text,
            'compared_with_adjacent_threshold': previous_threshold,
            'removed_count': len(removed),
            'removed_by_platform_shard_job': [dict(zip(IDENTITY[:3], k), count=v) for k, v in sorted(by_group.items())],
            'relative_to_zero': as_rows(removed - zero),
            'relative_to_previous': as_rows(removed - previous),
            'retained_count': len(checked - removed),
            'affected_retained_count': sum(scores.get(k, Decimal(0)) > 0 for k in checked - removed),
            'unknown_retained_count': len(unknown - removed),
            'mandatory_retained_count': len(forced - removed),
            'observed_full_run_failures_hidden': as_rows(k for k in removed if rows[k]['result'] == 'fail'),
            'removed_with_unobserved_result_count': sum(rows[k]['result'] not in {'pass','fail'} for k in removed),
            'modeled_removed_test_process_seconds': round(sum(removed_durations), 6),
            'removed_without_duration_count': len(removed) - len(removed_durations),
        })
        previous, previous_threshold = removed, threshold_text
    return {
        'source_identity': data['source_identity'],
        'score_definition': data['score_definition'],
        'input_sha256': input_digest,
        'full_comparator_complete': complete,
        'listed_count': len(rows),
        'selected_count': len(checked),
        'selected_without_duration_count': sum(rows[k].get('elapsed_seconds') is None for k in checked),
        'eligibility_counts': dict(Counter(row['eligibility'] for row in rows.values())),
        'required_workflow_jobs': data['required_workflow_jobs'],
        'observed_full_workflow': data.get('observed_full_workflow'),
        'coverage_gaps': data.get('coverage_gaps', []),
        'executed_workflow_omissions': [],
        'notes': 'Advisory evaluation of one full run. Summed test process time models omitted work and does not measure workflow wall time or saved runner time.',
        'thresholds': comparisons,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('full_evidence', type=Path)
    cli.add_argument('report', type=Path)
    cli.add_argument('--full-rank-inventory', type=Path,
                     help='Write full per-case rows and observed outcomes from the single benchmark run')
    args = cli.parse_args()
    raw = args.full_evidence.read_bytes()
    observations = json.loads(raw)
    if 'invocations' in observations:
        observations = merge_full_observations(observations)
    report = summarize(observations, sha256(raw).hexdigest())
    args.report.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    if args.full_rank_inventory:
        args.full_rank_inventory.write_text(json.dumps(observations['rows'], indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
