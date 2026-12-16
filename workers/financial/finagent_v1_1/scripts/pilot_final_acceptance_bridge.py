"""Reuse hash-pinned lifecycle scripts in an isolated final acceptance namespace.

Only harness paths and the launch prerequisite are bound here. The prior
scripts remain unchanged, and no imported module is monkeypatched.
"""
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = ROOT / 'runs/pilot_input_repair_recheck_20261105_a/preregistration.json'
PREVIOUS_SHA = 'f0ea9cee4d37df3091ebc00fc7ba311ccf5078854e71d7b50de37117af0340da'
NAMES = {
    'run_pilot_input_repair_recheck': 'run_pilot_final_acceptance',
    'verify_input_repair_recheck_sources': 'verify_pilot_final_acceptance_sources',
    'close_pilot_input_repair_recheck': 'close_pilot_final_acceptance',
    'rollback_pilot_input_repair_recheck': 'rollback_pilot_final_acceptance',
    'verify_input_repair_recheck_service': 'verify_pilot_final_acceptance_service',
}


def real_payload_availability(root, model):
    """Check three reviewed real-payload receipts; never contact the provider."""
    receipt = root / 'runs/pilot_final_real_preflight_20261105_a/preflight_semantic_receipt.json'
    raw = receipt.read_bytes()
    probe = json.loads(raw)
    expected = {
        'SRC_E_SAW_03': 'CORRECT_SUPPORTED',
        'A02_FX_SUBTOTAL': 'CORRECT_SUPPORTED',
        'SRC_E_HPG_03': 'LIMITATION_SUPPORTED',
    }
    rows = probe.get('results')
    if (probe.get('status') != 'PASS_REAL_PAYLOADS' or probe.get('model') != model
            or not isinstance(rows, list) or len(rows) != len(expected)
            or not all(isinstance(row, dict) and row.get('http_status') == 200 for row in rows)
            or {row.get('case_id'): row.get('verdict') for row in rows} != expected):
        raise ValueError('FINAL_PILOT_REAL_DOCUMENT_PREFLIGHT_NOT_PASSED')
    return hashlib.sha256(raw).hexdigest()


def execute(stem, namespace):
    registration = PREVIOUS.read_bytes()
    if hashlib.sha256(registration).hexdigest() != PREVIOUS_SHA:
        raise ValueError('FINAL_PILOT_PREVIOUS_RECHECK_REGISTRATION_DRIFT')
    path = ROOT / 'scripts' / f'{stem}.py'
    data = path.read_bytes()
    pins = json.loads(registration)['code_pins']
    if hashlib.sha256(data).hexdigest() != pins[path.relative_to(ROOT).as_posix()]:
        raise ValueError(f'FINAL_PILOT_PREVIOUS_RECHECK_HARNESS_DRIFT:{stem}')
    code = data.decode('utf8')
    for old, new in NAMES.items():
        code = code.replace(old, new)
    code = code.replace('runs/pilot_input_repair_recheck_20261105_a', 'runs/pilot_final_acceptance_20261105_a')
    if stem == 'run_pilot_input_repair_recheck':
        code = code.replace('import run_pilot_input_repair as frozen',
                            'import run_pilot_input_repair_recheck as frozen')
        code = code.replace('8eafc426655af31653c10a9ebb856575fcbcbe90ddf7f5361c43e5f2622a235d', PREVIOUS_SHA)
        start, end = code.index('def availability():'), code.index('def register():')
        code = code[:start] + (
            "def availability():\n"
            "    from pilot_final_acceptance_bridge import real_payload_availability\n"
            "    return real_payload_availability(ROOT, config()['provider_policy']['model'])\n\n\n"
        ) + code[end:]
        code = code.replace("'verify_pilot_final_acceptance_service.py'):",
                            "'verify_pilot_final_acceptance_service.py', 'pilot_final_acceptance_bridge.py'):")
        code = code.replace("'availability_probe_sha256':", "'real_payload_semantic_receipt_sha256':")
        code = code.replace("'frozen_cases_and_financial_criteria': True}",
                            "'frozen_cases_and_financial_criteria': True,\n"
                            "        'exact_archived_requests_preflight': True,\n"
                            "        'preflight_counted_in_full_run': False, 'human_financial_acceptance': False}")
    exec(compile(code, namespace['__file__'], 'exec'), namespace)
