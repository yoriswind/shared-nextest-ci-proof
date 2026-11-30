"""Rank the tests in one already-selected Nextest invocation."""

import argparse
from collections import defaultdict, deque
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'select-platforms'))
from select_platforms import Workspace


EVIDENCE = {
    'changed-test': (30, 100),
    'behavior-contract': (25, 85),
    'owning-module': (20, 70),
    'integration-neighbor': (20, 70),
}
BINARY_LITERAL = re.compile(r'[A-Za-z0-9_.:@/-]+')
TEST_LITERAL = re.compile(r'[A-Za-z0-9_.:@-]+')


def selected_cases(inventory):
    """Map runnable exact Nextest identities to packages in the same list scope."""
    cases = {}
    for suite in inventory['rust-suites'].values():
        for name, test in suite['testcases'].items():
            if test['ignored'] or test['filter-match']['status'] != 'matches':
                continue
            case = (suite['binary-id'], name)
            if case in cases:
                raise ValueError(f'duplicate Nextest case {case!r}')
            cases[case] = suite['package-id']
    return cases


def package_routes(workspace, changed):
    """Find the closest validated change to each package along reverse dependencies."""
    owners = {}
    readers = {}
    for path in sorted(set(changed)):
        for reader in sorted(workspace.readers(path)):
            readers.setdefault(reader, (path, reader, 0, 'declared-input'))
        owner = workspace.owner(path)
        if owner is not None:
            owners.setdefault(owner, (path, owner, 0, 'changed-member'))
    routes = {**owners, **readers}
    pending = deque(sorted(routes))
    while pending:
        package = pending.popleft()
        path, source, hops, _ = routes[package]
        for dependent in sorted(workspace.dependents.get(package, ())):
            if dependent not in routes:
                routes[dependent] = (path, source, hops + 1, 'reverse-dependency')
                pending.append(dependent)
    return routes


def build_plan(inventory, cargo_metadata, changed, evidence=()):
    """Return one advisory row per runnable test, including unknown relationships."""
    cases = selected_cases(inventory)
    paths = set(changed)
    workspace = Workspace(Path(cargo_metadata['workspace_root']), cargo_metadata)
    routes = package_routes(workspace, paths)
    members = set(cargo_metadata['workspace_members'])
    package_names = {package['id']: package['name'] for package in cargo_metadata['packages'] if package['id'] in members}
    exact = defaultdict(list)
    for row in evidence:
        case = (row['binary_id'], row['test_name'])
        if case in cases and row['path'] in paths and row['relation'] in EVIDENCE:
            exact[case].append((row['relation'], row['path']))

    plan = []
    for (binary, name), package_id in sorted(cases.items()):
        case = (binary, name)
        package = package_names.get(package_id)
        priority = relevance = reason = None
        if package and BINARY_LITERAL.fullmatch(binary) and TEST_LITERAL.fullmatch(name):
            if exact[case]:
                relation, path = min(exact[case], key=lambda pair: (-EVIDENCE[pair[0]][0], pair))
                priority, relevance = EVIDENCE[relation]
                reason = {'relation': relation, 'changed_path': path}
            elif package in routes:
                path, source, hops, relation = routes[package]
                if relation == 'declared-input':
                    priority, relevance = 20, 70
                elif hops == 0:
                    priority, relevance = 15, 55
                else:
                    priority, relevance = max(1, 11 - hops), max(1, 40 - hops)
                reason = {'relation': relation, 'changed_path': path, 'source_package': source, 'hops': hops}
        plan.append({'binary_id': binary, 'test_name': name, 'status': 'ranked' if reason else 'unknown',
                     'priority': priority, 'relevance': relevance, 'reason': reason})
    return plan


def tool_config(plan):
    """Render lowest-precedence overrides scoped to exact selected test identities."""
    grouped = defaultdict(list)
    for row in plan:
        if row['status'] == 'ranked':
            grouped[row['priority']].append(f"(binary_id(={row['binary_id']}) & test(={row['test_name']}))")
    blocks = []
    for priority, terms in sorted(grouped.items(), reverse=True):
        for offset in range(0, len(terms), 64):
            expression = ' | '.join(terms[offset:offset + 64])
            blocks.append(f"[[profile.default.overrides]]\nfilter = '{expression}'\npriority = {priority}\n")
    return '\n'.join(blocks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--cargo-metadata', type=Path, required=True)
    parser.add_argument('--changed-files', type=Path, required=True, help='NUL-delimited paths from the tested merge diff')
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()

    def read_json(path):
        return json.loads(path.read_text(encoding='utf-8-sig'))

    plan_path = args.output_dir / 'plan.json'
    config_path = args.output_dir / 'priority.toml'
    try:
        changed = args.changed_files.read_bytes().decode().split('\0')
        plan = build_plan(read_json(args.inventory), read_json(args.cargo_metadata), filter(None, changed),
                          read_json(args.evidence) if args.evidence else ())
    except (KeyError, OSError, TypeError, ValueError, AttributeError, SystemExit):
        # Ranking is optional. The existing test job can use its ordinary queue.
        print('::notice::Test ranking inputs unavailable or invalid; using ordinary Nextest order')
        return
    plan_path.write_text(json.dumps(plan, indent=2) + '\n', encoding='utf-8')
    config = tool_config(plan)
    if config:
        config_path.write_text(config, encoding='utf-8')


if __name__ == '__main__':
    main()
