"""Read-only hash checks. Old output payloads are hashed, never JSON decoded."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def path(value):
    name = str(value).replace('\\', '/')
    if len(name) > 2 and name[1] == ':':
        name = '/mnt/' + name[0].lower() + name[2:]
    p = Path(name)
    return p if p.is_absolute() else ROOT / p

def sha(p):
    h = hashlib.sha256()
    with p.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()

def metadata(p):
    return json.loads(p.read_text(encoding='utf8'))

def verify(p, expected):
    assert 'fpt' not in str(p).casefold()
    assert not p.name.casefold().startswith('qa_gold')
    actual = sha(p)
    assert actual == expected, str(p)
    return actual

selected_path = ROOT / 'runs/m1_m2_handoff_20261101_a/selected_candidate_config.json'
verify(selected_path, '0d488bb54a433b0465ac74a2a902515f92485117d9fbf8e78c20b485c28ae30f')
selected = metadata(selected_path)
handoff = metadata(selected_path.with_name('handoff_manifest.json'))
groups = {}
code = {}
for run in ('m2_source_id_20261031_a', 'm2_source_decimal_20261101_a'):
    folder = ROOT / 'runs' / run
    lockpath = folder / 'prediction_lock.json'
    expected = next(v for k, v in handoff['external_pins'].items() if run + '\\prediction_lock.json' in k)
    verify(lockpath, expected)
    lock = metadata(lockpath)
    count = 0
    for relative, digest in lock['artifact_pins'].items():
        target = (folder / relative).resolve()
        assert target.is_relative_to(folder.resolve())
        verify(target, digest)
        count += 1
    prereg = metadata(folder / 'preregistration.json')
    for group in ('input_pins', 'code_pins'):
        for name, digest in prereg.get(group, {}).items():
            p = path(name)
            if p.suffix == '.py' and (p.is_relative_to(ROOT / 'src') or p.is_relative_to(ROOT / 'scripts')):
                verify(p, digest)
                code[str(p)] = digest
    groups[run] = {'prediction_lock_sha256': expected, 'artifact_pins_checked': count,
                  'all_artifact_pins_match': True, 'old_output_payloads_decoded': 0}

original_src = list((ROOT / 'src/finagent_v11').glob('*.py'))
assert all(str(p) in code for p in original_src)
for name, digest in selected['answer']['source_code_pins'].items():
    verify(path(name), digest)

report = {'created_at': datetime.now(timezone.utc).isoformat(),
          'status': 'PASS_M2_A_B_HASHES_AND_PROTECTED_LEGACY_CODE_UNCHANGED',
          'groups': groups, 'protected_legacy_code_paths_checked': len(code),
          'all_current_finagent_v11_modules_pin_covered': True,
          'finagent_v11_modules_checked': len(original_src),
          'selected_config_sha256': sha(selected_path),
          'Gold_files_opened': 0, 'FPT_files_opened': 0,
          'model_loads': 0, 'embedding_calls': 0, 'API_calls': 0,
          'scope': 'Metadata JSON decoding plus immutable code/output SHA256-only reads'}
out = ROOT / 'runs/pilot_pdf_highlight_20261102_a/frozen_hash_verification.json'
with out.open('x', encoding='utf8') as stream:
    json.dump(report, stream, indent=2)
print(json.dumps(report))
