"""Run the sealed ten-turn study with the credential expressly supplied now."""

import argparse
import getpass
import os
from pathlib import Path
import warnings

from run_primary_scope_live_v1 import (CAP, MODEL, PREREG, RUN, check, exclusive,
                                      file_hash, iso, make_payloads, read, registration, run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe-receipt', type=Path, required=True)
    args = parser.parse_args()
    probe_path = args.probe_receipt.resolve()
    check(probe_path.parent == RUN and probe_path.name.startswith('supplied_key_probe_'), 'unexpected probe receipt')
    probe = read(probe_path)
    check(probe['status'] == 'KEY_AND_MODEL_RESPONDED' and probe['http_status'] == 200
          and probe['model'] == MODEL and probe['secret_saved'] is False
          and probe['financial_document_sent'] is False, 'successful current-credential probe required')
    check(not (RUN / 'live_attempt_001').exists(), 'study already started; no re-entry')
    payloads = make_payloads()
    reg = registration(payloads)
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        credential = getpass.getpass('Same probed Gemini credential (hidden): ').strip()
    check(credential and credential.isascii() and not any(ch.isspace() for ch in credential), 'invalid credential shape')
    receipt = {'status': 'USER_DIRECTED_CREDENTIAL_SINGLE_BOUNDED_ATTEMPT', 'authorized_at_utc': iso(),
               'preregistration_sha256': file_hash(PREREG), 'probe_receipt_sha256': file_hash(probe_path),
               'historical_429_receipt_unchanged': True, 'project_identity_or_remaining_quota_verified': False,
               'purpose': 'Current supplied credential returned HTTP 200; run sealed ten turns as explicitly requested.',
               'attempt_cap': CAP, 'new_key_not_stored': True, 'key_rotation_during_attempt': False,
               'provider_daily_quota_behavior': 'Stop on explicit daily quota; keep all attempted/error/unrun rows.',
               'model_retrieval_cases_scoring_changed': False, 'pilot_service_changed': False}
    exclusive(RUN / 'supplied_key_operational_addendum.json', receipt)
    prior = os.environ.get('GEMINI_API_KEY')
    try:
        os.environ['GEMINI_API_KEY'] = credential
        del credential
        run(payloads, reg, receipt)
    finally:
        if prior is None:
            os.environ.pop('GEMINI_API_KEY', None)
        else:
            os.environ['GEMINI_API_KEY'] = prior


if __name__ == '__main__':
    main()
