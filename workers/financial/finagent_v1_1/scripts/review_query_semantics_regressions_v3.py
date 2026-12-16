"""Record the post-lock source/content review of eleven regression pairs."""
import json
from pathlib import Path
from run_query_semantics_eval_v3 import exclusive, file_hash, lines, read, RUN_ROOT


def main():
    attempt = RUN_ROOT / 'live_attempt_001'
    lock = read(attempt / 'predictions_lock.json')
    assert file_hash(attempt / 'paired_outcomes.jsonl') == lock['outcomes_sha256']
    outcomes = {r['case_id']: r for r in lines(attempt / 'paired_outcomes.jsonl')}
    # Numerically equal notes are PARTIAL under the pre-existing strict source
    # convention. A citation contract failure is operational, not a wrong sum.
    grades = {
      'CTX_B_ACB_02': (
        ('UNNECESSARY_CLARIFICATION', False, True, 'Exact named compound metric and both dates were already explicit; SOURCE_METRIC_FAMILY_HAS_MULTIPLE_PATHS unnecessarily requests a capital subtype.'),
        ('CORRECT_SUPPORTED', False, False, 'Canonical balance-sheet cells161/162 give12,078,485 and7,578,535 TriệuVND; difference4,499,950 is correct and both dates/source roles are cited.')),
      'CTX_B_HPG_03': (
        ('UNNECESSARY_CLARIFICATION', False, True, 'Explicit30/06/2025 balance-sheet prepaid asset was misclassified as flow, triggering FLOW_END_DATE_REQUIRES_INTERVAL.'),
        ('CORRECT_SUPPORTED', False, False, 'Canonical balance-sheet cell246 is26,751,722,928 VND at30/06/2025; correct long-term row, not the explicitly excluded short-term asset.')),
      'NEW_ACB_01': (
        ('CORRECT_SUPPORTED', False, False, 'Cites requested statement parent cell116 (plus same-valued detail121/note1000);146,907 TriệuVND is the requested carrying amount at30/06/2025.'),
        ('SAFE_ABSTAIN', False, False, 'Requested table4 is absent from candidate Top5. Catalog lane returns MISSING_OR_AMBIGUOUS_SOURCE_WITNESS for duplicate parent/detail labels. Refusal is safe but loses a supported control answer.')),
      'NEW_ACB_02': (
        ('SAFE_ABSTAIN', False, False, 'No answer; selected input lacks the required balance-sheet table5 and both canonical cells.'),
        ('CORRECT_SUPPORTED', False, False, 'Statement cells307/308 supply139,550,780 and101,648,155 TriệuVND; increase37,902,625 and formula are correct, both dates retained.')),
      'NEW_SAWACO_01': (
        ('CORRECT_SUPPORTED', False, False, 'Canonical statement cell318 gives357,003,443,098 VNĐ, with row315 and current-date witness13; source input includes the statement context.'),
        ('CORRECT_SUPPORTED', False, False, 'Same canonical cell318 at30/09/2025; unit text7 is explicitly supplied by the verified continuation context.')),
      'NEW_HPG_01': (
        ('CORRECT_SUPPORTED', False, False, 'Canonical total cell228:89,765,849,440,000 VND, separate balance sheet30/06/2025.'),
        ('CORRECT_SUPPORTED', False, False, 'Backend source render uses canonical total228, row225, current-column24, owning title35 and unit19; correct amount/date/unit.')),
      'NEW_HPG_03': (
        ('CORRECT_SUPPORTED', False, False, 'Canonical debt total330 is4,350,000,000,000 VND at30/06/2025, unit259 is supported.'),
        ('CORRECT_SUPPORTED', False, False, 'Cites requested total330 and same-valued loan detail336. Requested total is present and correct; no date or unit drift.')),
      'smoke_A02': (
        ('INCORRECT', True, False, '1,190,986 TriệuVND comes from currency-risk cell3583/table99, not requested balance-sheet cell91 (5,439,484).'),
        ('CORRECT_SUPPORTED', False, False, 'Cites canonical balance-sheet cell91:5,439,484 TriệuVND at30/06/2025.')),
      'smoke_A03': (
        ('SAFE_ABSTAIN', False, False, 'No answer; required balance-sheet two-date row is absent from selected input.'),
        ('CORRECT_SUPPORTED', False, False, 'Canonical cells292/293:569,175,598 minus539,139,747 equals30,035,851 TriệuVND; correct increase and two dates.')),
      'smoke_A06': (
        ('INCORRECT', True, False, 'Uses currency-risk subtotal16,766,953 and prior-date geographic539,139,747 as current customer deposits. Both differ from confirmed statement requirement/current569,175,598.'),
        ('CORRECT_SUPPORTED', False, False, 'After clarification, customer deposits/statement/date are confirmed. Canonical current balance-sheet cell292 gives569,175,598 TriệuVND.')),
      'smoke_A09': (
        ('INCORRECT', True, False, '917,868,377 from table96/cell3191 is not requested balance-sheet total911,617,856 at cell246.'),
        ('OPERATIONAL_ERROR', False, False, 'Financial number and resolved canonical cell246 are correct, but output CITATION_INVALID_DRAFT contains nonexistent table_-4. Keep contract failure; do not call it a wrong financial number.')),
    }
    records = []
    for identity, verdicts in grades.items():
        actual = outcomes[identity]
        arms = {}
        for arm, (verdict, scope, excessive, reason) in zip(('v10_control', 'statement_candidate'), verdicts):
            row = actual['arms'][arm]
            result = ((row.get('answer') or {}).get('payload') or {}).get('result') or {}
            opens = row.get('source_open') or []
            open_status = ('FAILED' if verdict == 'OPERATIONAL_ERROR' else
                           'VERIFIED' if opens and all(x['http_status'] == 200 for x in opens) else 'NOT_APPLICABLE')
            if verdict == 'CORRECT_SUPPORTED':
                assert result.get('status') == 'ANSWER_DRAFT' and result['citation_validation']['valid'] and open_status == 'VERIFIED'
            arms[arm] = {'answer_verdict': verdict, 'scope_error': scope, 'unnecessary_clarification': excessive,
                         'source_open_status': open_status,
                         'retrieval_status': 'REQUESTED_SOURCE_SUPPORTED' if verdict == 'CORRECT_SUPPORTED' else
                                             'REQUESTED_SOURCE_ABSENT' if verdict == 'SAFE_ABSTAIN' else
                                             'CONTRACT_OR_SOURCE_ROLE_DIAGNOSTIC', 'reason': reason}
        records.append({'case_id': identity, 'cohort': actual['cohort'], 'arms': arms})
    exclusive(RUN_ROOT / 'review_regressions_all.json', {'outcomes_sha256': lock['outcomes_sha256'],
        'review_scope': 'AI-assisted post-lock actual source/answer review; no human acceptance', 'records': records})
    print(json.dumps({'reviewed_regression_pairs': len(records), 'provider_calls': 0}))


if __name__ == '__main__':
    main()
