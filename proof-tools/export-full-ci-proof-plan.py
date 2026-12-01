"""Bridge an existing selector's package facts to the Rust ranker for the fork proof."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess


def git(checkout, *args):
    return subprocess.check_output(['git', '-C', str(checkout), *args])


def object_name(checkout, name):
    return git(checkout, 'rev-parse', '--verify', name).decode('ascii').strip()


def export(args):
    merge = object_name(args.checkout, args.merge + '^{commit}')
    base = object_name(args.checkout, merge + '^1')
    tree = object_name(args.checkout, merge + '^{tree}')
    if (merge, base, tree) != (args.merge, args.base, args.tree):
        raise ValueError('official app comparison does not match the verified Git objects')
    changed = sorted(set(git(args.checkout, 'diff', '-z', '--name-only', '--no-renames', base, merge)
                         .decode('utf-8').rstrip('\0').split('\0')) - {''})

    spec = spec_from_file_location('proof_selector', args.selector)
    selector = module_from_spec(spec)
    spec.loader.exec_module(selector)
    metadata = json.loads(args.metadata.read_bytes())
    workspace = selector.Workspace(metadata['workspace_root'], metadata)
    members = set(metadata['workspace_members'])
    packages = {row['name']: row['id'] for row in metadata['packages'] if row['id'] in members}
    if set(packages) != set(workspace.dirs) or len(packages) != len(members):
        raise ValueError('ambiguous archive workspace package identities')

    roots = []
    for path in changed:
        owner = workspace.owner(path)
        if owner:
            roots.append(dict(package_id=packages[owner], path=path, relation='changed-member'))
        for reader in sorted(workspace.readers(path)):
            roots.append(dict(package_id=packages[reader], path=path, relation='declared-input'))

    evidence = json.loads(args.evidence.read_bytes()) if args.evidence else []
    if any(row['path'] not in changed for row in evidence):
        raise ValueError('explicit test evidence must point to the tested Git diff')
    result = dict(version=1, source=dict(merge=merge, base=base, tree=tree), changed_paths=changed,
                  roots=roots, evidence=evidence,
                  dependents={packages[name]: sorted(packages[other] for other in readers)
                              for name, readers in sorted(workspace.dependents.items())})
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--checkout', required=True, type=Path)
    cli.add_argument('--selector', required=True, type=Path)
    cli.add_argument('--metadata', required=True, type=Path,
                     help='Exact Cargo workspace metadata recovered in the archive producer')
    cli.add_argument('--merge', required=True)
    cli.add_argument('--base', required=True)
    cli.add_argument('--tree', required=True)
    cli.add_argument('--evidence', type=Path, help='Reviewed exact test-to-diff annotations')
    cli.add_argument('output', type=Path)
    export(cli.parse_args())


if __name__ == '__main__':
    main()
