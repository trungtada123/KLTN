"""Execute the sealed pair using the single credential explicitly authorized."""
import getpass
import os
import warnings

from run_statement_integrated_eval_v1 import (
    PRIMARY, PREREG, ROOT, RUN_ROOT, check, exclusive, file_hash, iso,
    load_cases, read, run, verify_registration,
)


def main():
    cohorts = load_cases()
    reg = verify_registration(cohorts)
    prior = PRIMARY / 'live_attempt_001/live_predictions_lock.json'
    lock = read(prior)
    check(lock['status'] == 'LOCKED_PRIMARY_SCOPE_LIVE_10_TURNS' and
          lock['counts'] == {'COMPLETE': 10, 'OPERATIONAL_ERROR': 0, 'NOT_RUN_AFTER_PROVIDER_STOP': 0} and
          lock['paired_outcomes_sha256'] == file_hash(prior.with_name('paired_outcomes.jsonl')),
          'the fixed-input study has not completed')
    check(not (RUN_ROOT / 'live_attempt_001').exists(), 'evaluation already started; inspect before continuing')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('Authorized Gemini credential (hidden): ').strip()
    check(key and key.isascii() and not any(c.isspace() for c in key), 'invalid credential shape')
    receipt = {'status': 'USER_AUTHORIZED_SINGLE_CREDENTIAL_BOUNDED_INTEGRATED_TRIAL',
        'created_at': iso(), 'preregistration_sha256': file_hash(PREREG),
        'fixed_input_prediction_lock_sha256': file_hash(prior),
        'credential_key_not_saved': True, 'project_quota_not_independently_verified': True,
        'maximum_provider_attempts': reg['provider_policy']['max_calls'],
        'key_rotation_during_run': False, 'old_provider_cooldown_not_assumed_for_new_credential': True,
        'method': 'Use user-authorized credential; keep sealed model/cases/algorithms/scoring. Stop scheduling on explicit daily quota and preserve all error/unrun outcomes.',
        'pilot_is_restored_by_outer_wrapper': True,
        'review_protocol_sha256': file_hash(ROOT / 'docs/statement_integrated_review_protocol_20261103.md')}
    exclusive(RUN_ROOT / 'authorized_execution_addendum.json', receipt)
    previous = os.environ.get('GEMINI_API_KEY')
    try:
        os.environ['GEMINI_API_KEY'] = key
        del key
        run(cohorts, receipt, reg)
    finally:
        if previous is None:
            os.environ.pop('GEMINI_API_KEY', None)
        else:
            os.environ['GEMINI_API_KEY'] = previous


if __name__ == '__main__':
    main()
