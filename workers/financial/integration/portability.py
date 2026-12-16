"""Explicit I/O relocation; frozen research files are never rewritten."""
import json
from pathlib import Path
import sys

_ACTIVE = None


def activate_bundle(bundle_root):
    global _ACTIVE
    bundle = Path(bundle_root).resolve()
    root = bundle / 'workspace' / 'finagent_v1_1'
    if _ACTIVE is not None:
        if _ACTIVE != bundle:
            raise RuntimeError('One research bundle per Python process; use the isolated client')
        return root
    if not (root / 'src/finagent_pilot/retrieval.py').is_file():
        raise ValueError('Bundle workspace missing')
    for value in (root, root / 'scripts', root / 'src'):
        sys.path.insert(0, str(value))
    import finagent_pilot.retrieval as retrieval
    if not Path(retrieval.__file__).resolve().is_relative_to(root):
        raise RuntimeError('A different FinAgent module is already loaded; use the isolated client')
    original = retrieval.resolve_path
    config = json.loads((bundle / 'PATH_MAP.json').read_text(encoding='utf8'))
    if config.get('schema_version') != 1:
        raise ValueError('Unknown path-map schema')
    mappings = sorted(config['relocations'], key=lambda row: len(row['from']), reverse=True)
    for row in mappings:
        target = (bundle / row['to']).resolve()
        if not target.is_relative_to(bundle):
            raise ValueError('Relocation target outside bundle')

    def relocated(value, project_root):
        name = str(value).replace('\\', '/')
        compare = name.casefold() if len(name) > 1 and name[1] == ':' else name
        target = None
        for row in mappings:
            source = row['from'].replace('\\', '/').rstrip('/')
            source_compare = source.casefold() if len(source) > 1 and source[1] == ':' else source
            if compare == source_compare or (row.get('match', 'prefix') == 'prefix'
                                            and compare.startswith(source_compare + '/')):
                suffix = name[len(source):].lstrip('/')
                target = (bundle / row['to'] / suffix).resolve()
                break
        if target is None:
            target = original(value, project_root)
        if not target.is_relative_to(bundle):
            raise ValueError('Unmapped external research path; extend an explicit source registration')
        return target

    # Install before downstream engines import the resolver. Scientific logic,
    # source bytes, source/hash checks and forbidden-source checks stay intact.
    retrieval.resolve_path = relocated
    _ACTIVE = bundle
    return root
