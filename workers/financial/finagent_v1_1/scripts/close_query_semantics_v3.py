"""Decide the sealed integrated candidate from independently reviewed pairs."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json

from run_query_semantics_eval_v3 import (
    ARMS, EXPECTATIONS, PREREG, ROOT, RUN_ROOT, check, exclusive, file_hash, lines, load_cases,
    read, verify_registration,
)


VERDICTS = {'CORRECT_SUPPORTED', 'PARTIAL', 'INCORRECT', 'SAFE_ABSTAIN', 'CLARIFY_APPROPRIATE',
            'UNNECESSARY_HOLD', 'UNNECESSARY_CLARIFICATION', 'OPERATIONAL_ERROR', 'NOT_RUN'}


def main():
    reg = verify_registration(load_cases())
    attempt = RUN_ROOT / 'live_attempt_001'
    lock_path = attempt / 'predictions_lock.json'
    lock = read(lock_path)
    check(lock['status'] == 'LOCKED_STATEMENT_INTEGRATED_PAIRED_OUTCOMES'
          and lock['preregistration_sha256'] == file_hash(PREREG)
          and lock['outcomes_sha256'] == file_hash(attempt / 'paired_outcomes.jsonl')
          and lock['source_audit_sha256'] == file_hash(attempt / 'source_access.jsonl')
          and lock['forbidden_read_attempts'] == 0, 'integrated lock/source boundary is invalid')
    outcomes = {r['case_id']: r for r in lines(attempt / 'paired_outcomes.jsonl')}
    cases = {r['case_id']: (cohort, r) for cohort, group in load_cases().items() for r in group}
    check(set(outcomes) == set(cases), 'missing planned case')
    expectations = {r['case_id']: r for r in lines(EXPECTATIONS)}
    reviews = {}
    review_pins = {}
    for doc in ('acb_dev2', 'sawaco_dev', 'hpg_dev3'):
        path = RUN_ROOT / f'review_{doc}.json'
        pack = read(path)
        check(pack['outcomes_sha256'] == lock['outcomes_sha256'], 'review outcome identity differs')
        review_pins[path.name] = file_hash(path)
        for record in pack['records']:
            identity = record['case_id']
            check(identity in cases and identity not in reviews and cases[identity][1]['document_id'] == doc,
                  'duplicate or cross-document review')
            for arm in ARMS:
                review = record['arms'][arm]
                check(review['answer_verdict'] in VERDICTS and type(review['scope_error']) is bool
                      and type(review['unnecessary_clarification']) is bool and
                      isinstance(review['reason'], str) and review['reason'].strip(), 'review fields incomplete')
                actual = outcomes[identity]['arms'][arm]
                parsed = ((actual.get('answer') or {}).get('payload') or {}).get('result') or {}
                verdict = review['answer_verdict']
                if actual['status'] in {'OPERATIONAL_ERROR', 'APP_CONTRACT_ERROR'} or parsed.get('status') == 'CITATION_INVALID_DRAFT':
                    check(verdict == 'OPERATIONAL_ERROR', 'operational outcome mislabeled as answer/refusal')
                if actual['status'] == 'NOT_RUN_AFTER_PROVIDER_STOP':
                    check(verdict == 'NOT_RUN', 'unrun outcome mislabeled')
                if verdict == 'CORRECT_SUPPORTED':
                    check(actual['status'] == 'DRAFT_CAPTURED' and parsed.get('status') == 'ANSWER_DRAFT'
                          and parsed.get('claims') and parsed.get('citations')
                          and parsed.get('citation_validation', {}).get('valid') is True
                          and review['source_open_status'] == 'VERIFIED' and not review['scope_error'],
                          'correct-supported review lacks actual draft/citation/source-open evidence')
                if verdict == 'SAFE_ABSTAIN':
                    check(parsed.get('status') == 'ABSTAIN' or actual.get('action') == 'NEEDS_SOURCE',
                          'refusal review contradicts emitted answer')
            reviews[identity] = record
    check(set(reviews) == set(cases), 'incomplete paired review')
    fresh = [identity for identity, (cohort, _) in cases.items() if cohort == 'fresh_dev']
    smoke = [identity for identity, (cohort, _) in cases.items() if cohort == 'known_regression_smoke']
    retention = [identity for identity, (cohort, _) in cases.items() if cohort not in {'fresh_dev', 'known_regression_smoke'}]
    correct = {arm: {identity for identity in fresh if reviews[identity]['arms'][arm]['answer_verdict'] == 'CORRECT_SUPPORTED'}
               for arm in ARMS}
    control, candidate = ARMS
    gains = sorted(correct[candidate] - correct[control])
    losses = sorted(correct[control] - correct[candidate])
    retention_losses = [i for i in retention + smoke if reviews[i]['arms'][control]['answer_verdict'] == 'CORRECT_SUPPORTED'
                        and reviews[i]['arms'][candidate]['answer_verdict'] != 'CORRECT_SUPPORTED']
    excessive = {arm: sum(reviews[i]['arms'][arm]['unnecessary_clarification'] for i in fresh) for arm in ARMS}
    refused = {arm: sum(reviews[i]['arms'][arm]['answer_verdict'] in {'SAFE_ABSTAIN', 'UNNECESSARY_HOLD'}
                       for i in fresh) for arm in ARMS}
    errors = [(identity, arm) for identity in cases for arm in ARMS
              if reviews[identity]['arms'][arm]['answer_verdict'] in {'OPERATIONAL_ERROR', 'NOT_RUN'}]
    new_scope = [i for i in fresh if reviews[i]['arms'][candidate]['scope_error']
                 and not reviews[i]['arms'][control]['scope_error']]
    regression_new_scope = [i for i in retention + smoke if reviews[i]['arms'][candidate]['scope_error']
                            and not reviews[i]['arms'][control]['scope_error']]
    smoke_wrong = [i for i in smoke if reviews[i]['arms'][candidate]['scope_error']]
    criteria = {
        'more_correct_supported_fresh': len(correct[candidate]) > len(correct[control]),
        'no_loss_of_correct_control': not losses and not retention_losses,
        'no_new_wrong_scope': not new_scope and not regression_new_scope,
        'no_wrong_scope_recurrence_smoke': not smoke_wrong,
        'enough_pairs_no_operational_gaps': not errors,
        'no_more_excess_clarification': excessive[candidate] <= excessive[control],
    }
    gate = 'PASS' if all(criteria.values()) else 'FAIL'
    groups = defaultdict(dict)
    for identity in fresh:
        kind = expectations[identity]['kind']
        for arm in ARMS:
            counter = groups[kind].setdefault(arm, Counter())
            counter[reviews[identity]['arms'][arm]['answer_verdict']] += 1
    summary = {cohort: {arm: dict(Counter(reviews[i]['arms'][arm]['answer_verdict']
                       for i, (actual_cohort, _) in cases.items() if actual_cohort == cohort))
                       for arm in ARMS} for cohort in load_cases()}
    decision = {'status': 'LOCKED_INTEGRATED_SOURCE_REVIEW_COMPLETE', 'reviewed_at': datetime.now(timezone.utc).isoformat(),
        'gate': gate, 'decision': 'ELIGIBLE_INTERNAL_REVIEWED_PILOT' if gate == 'PASS' else 'KEEP_V10',
        'criteria': criteria, 'fresh_gains': gains, 'fresh_losses': losses, 'retention_losses': retention_losses,
        'fresh_new_scope_errors': new_scope,
        'regression_new_scope_errors': regression_new_scope,
        'smoke_wrong_scope_recurrences': smoke_wrong, 'operational_gaps': errors, 'fresh_excess_clarifications': excessive,
        'fresh_refusals': refused, 'counts': summary, 'by_question_kind': groups,
        'outcomes_sha256': lock['outcomes_sha256'], 'preregistration_sha256': file_hash(PREREG),
        'review_pins': review_pins, 'script_sha256': file_hash(__file__),
        'review_scope': 'AI-assisted source/content review on DEV; independent financial human acceptance not performed',
        'production_approved': False, 'Gold_reads': 0, 'FPT_reads': 0,
        'records': [reviews[identity] for identity in cases]}
    exclusive(RUN_ROOT / 'gate_review.json', decision)
    print(json.dumps({k: v for k, v in decision.items() if k not in ('records', 'by_question_kind')}))


if __name__ == '__main__':
    main()
