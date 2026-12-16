"""Check locked pilot evidence and explicit semantic reviews; publish gate last.

For each recorded pass, semantic_review_<attempt>.json contains
outcomes_sha256, source_expectations_sha256, and records with case_id,
verdict, and reason. Reviewers assess what was actually displayed; this
script never generates or substitutes an answer or a semantic verdict.
"""
from collections import Counter
from datetime import datetime
import html
import json
import os
import re
import tempfile
import unicodedata

from run_pilot_input_repair import ROOT, RUN, PREREG, read, require, sha, write


LABELS = {
    'CORRECT_SUPPORTED': 'Đúng số, đủ nguồn',
    'LIMITATION_SUPPORTED': 'Đúng: nguồn không công bố số',
    'ANSWERABLE_BUT_UNANSWERED': 'Câu có đáp án nhưng chưa trả được',
    'INCORRECT_OR_UNSUPPORTED': 'Sai hoặc nguồn không chứng minh được',
    'OPERATIONAL_ERROR_UNMEASURED': 'Chưa đo được do lỗi vận hành',
    'CLARIFICATION_FAILURE': 'Chưa xử lý đúng bước làm rõ',
}
SUPPORTED = {'CORRECT_SUPPORTED', 'LIMITATION_SUPPORTED'}
NUMBER = re.compile(r'(?<![\d.,])(?:[-−–]\s*|\(\s*)?(?:\d{1,3}(?:[., \u00a0\u202f]\d{3})+|\d+)(?![\d.,])')


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines() if line.strip()]


def result(row):
    return (((row.get('answer') or {}).get('payload') or {}).get('result') or {})


def citation_ids(row):
    return {cite['source_id'] for cite in result(row).get('citations', [])}


def keyed(records, expected, reason):
    require(isinstance(records, list) and len(records) == len(expected), reason)
    output = {r['case_id']: r for r in records}
    require(set(output) == set(expected), reason)
    return output


def covered(sid, cites, catalog):
    if sid in cites:
        return True
    cell = catalog.get(sid) or {}
    quote = cell.get('text', '').strip()
    table = cell.get('table_id')
    if not quote:
        return False
    for actual in (catalog[c] for c in cites):
        # Permit a verified quote of the whole owning table or original chunk,
        # not a coincidentally equal number cited in a different table.
        owns = sid in (actual.get('canonical_source_unit_ids') or []) or (
            table and table == actual.get('table_id')
            and actual.get('locator_precision') in {'TABLE', 'CHUNK_PAGE'})
        if owns and quote in actual.get('text', ''):
            return True
    return False


def number_value(raw):
    number = int(re.sub(r'\D', '', raw))
    return -number if raw.lstrip().startswith(('-', '−', '–', '(')) else number


def displayed_amounts(answer):
    values = set()
    for match in NUMBER.finditer(answer):
        token = match.group().lstrip()
        prefix = answer[:match.start()].rstrip()
        value = number_value(token)
        if value < 0 and prefix and (
                token.startswith(('-', '−', '–')) and prefix[-1] in '0123456789)'
                or token.startswith('(') and re.search(r'[\d)]\s*[-−–]$', prefix)):
            # A subtraction operator or the right-side operand's grouping is
            # not a negative sign on an otherwise positive operand.
            value = -value
        values.add(value)
    return values


def fold(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value.lower().replace('đ', 'd'))
                   if not unicodedata.combining(c))


def supported_checks(row, expected, verdict):
    value = result(row)
    answer = value.get('answer_text') or ''
    claims = value.get('claims') or []
    cites = citation_ids(row)
    catalog = value.get('source_catalog') or {}
    require(row['status'] == 'DRAFT_CAPTURED' and row['answer']['http_status'] == 200
        and value.get('status') in {'ANSWER_DRAFT', 'NEEDS_REVIEW'} and answer.strip() and claims
        and (value.get('citation_validation') or {}).get('valid') is True
        and cites and cites <= set(catalog), 'SUPPORTED_REVIEW_WITHOUT_VALID_DISPLAYED_ANSWER:' + row['case_id'])
    if verdict == 'LIMITATION_SUPPORTED':
        require(expected['expected_status'] == 'refusal', 'LIMITATION_ON_ANSWERABLE_CASE:' + row['case_id'])
        return []
    require(expected['expected_status'] == 'answer', 'NUMERIC_VERDICT_ON_NONDISCLOSURE:' + row['case_id'])
    values = expected['value'] if isinstance(expected['value'], list) else [expected['value']]
    amounts = displayed_amounts(answer)
    errors = []
    if not {number_value(v) for v in values} <= amounts:
        errors.append('DISPLAYED_AMOUNT_OR_SIGN_MISMATCH')
    if not all(covered(sid, cites, catalog) for sid in expected['required_numeric_citation_ids']):
        errors.append('REQUIRED_SOURCE_CELL_NOT_CITED')
    # Scope, period assignment, formula direction, and contextual unit support
    # are reviewed semantically. The unit must at least be visible in the text.
    units = {'trieu vnd': r'\btrieu\s*(?:vnd|dong)\b', 'vnd': r'\b(?:vnd|dong)\b'}
    unit_pattern = units.get(fold(expected['unit']))
    if unit_pattern and not re.search(unit_pattern, fold(answer)):
        errors.append('DISPLAYED_UNIT_MISSING')
    return errors


def clarification_ok(row, case, expected):
    initial, resolved = row.get('interpret') or {}, row.get('resolve') or {}
    i, r = initial.get('payload') or {}, resolved.get('payload') or {}
    if initial.get('http_status') != 200:
        return False
    if not case.get('resolution_reply'):
        return i.get('action') == expected.get('expected_initial_action', 'SEARCH') and not resolved
    return (i.get('action') == expected['expected_initial_action']
            and resolved.get('http_status') == 200
            and r.get('action') == expected['expected_after_resolution_action']
            and i.get('session_id') == r.get('session_id')
            and type(i.get('revision')) is int and r.get('revision') == i['revision'] + 1)


def assess_all():
    registration = read(PREREG)
    prereg_sha = sha(PREREG)
    selection_path = RUN / 'selected_attempt.json'
    selection = read(selection_path)
    attempts = selection['attempts']
    names = [item['name'] for item in attempts]
    selected = selection['selected_attempt']
    require(registration['status'] == 'INPUT_REPAIR_REVIEWED_PILOT_PREREGISTERED'
        and registration['case_count'] == 10 and registration['top_k'] == 5
        and names in (['live_attempt_001'], ['live_attempt_001', 'live_attempt_002'])
        and selected == names[-1] and selection['primary_attempt'] == names[0]
        and selection['whole_pass_selection'] is True and selection['semantic_tuning'] is False,
        'CLOSEOUT_SELECTION_DRIFT')
    case_path, expect_path = RUN / 'cases.jsonl', RUN / 'source_expectations.jsonl'
    expectation_sha = sha(expect_path)
    cases = lines(case_path)
    identities = registration['case_ids']
    require(sha(case_path) == registration['cases_sha256']
        and expectation_sha == registration['source_expectations_sha256']
        and len(identities) == len(set(identities)) == 10
        and [case['case_id'] for case in cases] == identities, 'CLOSEOUT_CASES_DRIFT')
    expectations = keyed(lines(expect_path), identities, 'CLOSEOUT_EXPECTATION_IDENTITIES')
    require(Counter(item['expected_status'] for item in expectations.values()) == {'answer': 9, 'refusal': 1},
        'CLOSEOUT_EXPECTATION_COUNTS')
    verifier_path = ROOT / 'scripts/verify_input_repair_sources.py'
    verifier_sha = sha(verifier_path)
    require(registration['code_pins'][verifier_path.relative_to(ROOT).as_posix()] == verifier_sha,
        'CLOSEOUT_VERIFIER_PIN_DRIFT')

    blockers, passes, page_rows = [], [], []
    previous_calls = 0
    first_pass_cutoff = None
    for attempt_record in attempts:
        name = attempt_record['name']
        attempt = RUN / name
        lock_path, outcome_path = attempt / 'predictions_lock.json', attempt / 'outcomes.jsonl'
        lock = read(lock_path)
        lock_sha, outcomes_sha = sha(lock_path), sha(outcome_path)
        require(lock['status'] == 'TEN_INPUT_REPAIR_OUTPUTS_LOCKED' and lock['case_count'] == 10
            and lock['preregistration_sha256'] == prereg_sha
            and lock['outcomes_sha256'] == attempt_record['outcomes_sha256'] == outcomes_sha
            and attempt_record['lock_sha256'] == lock_sha and lock['semantic_review_before_lock'] is False
            and lock['expectations_read_during_inference'] is False and lock['production_approved'] is False
            and lock['forbidden_read_attempts'] == lock['Gold_reads'] == lock['FPT_reads'] == 0,
            'CLOSEOUT_LOCK_DRIFT:' + name)
        provider_calls = lock['provider_state']['calls_total']
        require(type(provider_calls) is int and 0 <= provider_calls <= 100
            and 0 <= provider_calls - previous_calls <= 60
            and provider_calls - previous_calls == lock['provider_attempts_this_pass'],
            'CLOSEOUT_PROVIDER_BUDGET_DRIFT:' + name)
        previous_calls = provider_calls
        if name == names[0]:
            first_pass_cutoff = datetime.fromisoformat(lock['at']).timestamp()
        rows = lines(outcome_path)
        require([row['case_id'] for row in rows] == identities
            and all(all(row[k] == case[k] for k in ('case_id', 'document_id', 'question'))
                    for row, case in zip(rows, cases)), 'CLOSEOUT_OUTCOME_IDENTITIES:' + name)
        source_path = RUN / f'source_geometry_verification_{name}.json'
        geometry = read(source_path)
        require(geometry['case_count'] == 10 and geometry['arm'] == 'input_repair'
            and geometry['preregistration_sha256'] == prereg_sha
            and geometry['prediction_lock_sha256'] == lock_sha and geometry['outcomes_sha256'] == outcomes_sha
            and geometry['source_audit_sha256'] == lock['source_audit_sha256'] == sha(attempt / 'source_access.jsonl')
            and geometry['ui_check_sha256'] == sha(attempt / 'ui_check.json')
            and geometry['ui_checks'] == read(attempt / 'ui_check.json')
            and geometry['ui_checks'] == {'root_status': 200, 'assets': {'app.js': 200, 'style.css': 200},
                                         'unauthorized_documents_status': 401}
            and geometry['verifier_sha256'] == verifier_sha and geometry['verifier_in_preregistered_code_pins'] is True
            and geometry['technical_review_is_financial_acceptance'] is False
            and geometry['provider_calls'] == geometry['Gold_reads'] == geometry['FPT_reads'] == 0,
            'CLOSEOUT_GEOMETRY_DRIFT:' + name)
        geometry_by_id = keyed(geometry['records'], identities, 'CLOSEOUT_GEOMETRY_IDENTITIES:' + name)
        gaps = {row['case_id'] for row in rows if row['status'] != 'DRAFT_CAPTURED'}
        require(gaps == {gap['case_id'] for gap in geometry['operational_gaps']}
            and geometry['operational_gap_count'] == len(gaps)
            and geometry['all_slots_measured'] is (not gaps)
            and geometry['status'] == ('LOCKED_PARTIAL_CANONICAL_SOURCE_GEOMETRY_VERIFIED' if gaps
                                     else 'LOCKED_CANONICAL_SOURCE_GEOMETRY_VERIFIED'), 'CLOSEOUT_GAPS_DRIFT:' + name)
        review_path = RUN / f'semantic_review_{name}.json'
        review = read(review_path)
        require(review['outcomes_sha256'] == outcomes_sha and review['source_expectations_sha256'] == expectation_sha,
            'CLOSEOUT_SEMANTIC_REVIEW_DRIFT:' + name)
        reviews = keyed(review['records'], identities, 'CLOSEOUT_REVIEW_IDENTITIES:' + name)
        summary = Counter()
        per_case = []
        for case, row in zip(cases, rows):
            cid = row['case_id']
            expected, check, assessment = expectations[cid], geometry_by_id[cid], reviews[cid]
            verdict, reason = assessment['verdict'], assessment['reason']
            require(expected['document_id'] == check['document_id'] == row['document_id']
                and verdict in LABELS and isinstance(reason, str) and reason.strip(), 'CLOSEOUT_REVIEW_RECORD:' + cid)
            value = result(row)
            captured = cid not in gaps
            if captured:
                cites = citation_ids(row)
                require(check.get('source_open_defects') == []
                    and set(check['cited_source_ids']) == set(check['opened_source_ids']) == cites
                    and set(check['rendered_pages']) == {p['page'] for p in row['source_pages']}
                    and check['technical_review']['financial_acceptance'] is False
                    and check['technical_review']['human_review_status'] == 'PENDING_HUMAN_REVIEW',
                    'CLOSEOUT_CAPTURED_SOURCE_RECEIPT:' + cid)
            else:
                require(verdict not in SUPPORTED, 'CLOSEOUT_SUPPORT_ON_UNMEASURED_CASE:' + cid)
            require((row['status'] == 'OPERATIONAL_ERROR') == (verdict == 'OPERATIONAL_ERROR_UNMEASURED'),
                'CLOSEOUT_OPERATIONAL_VERDICT_MISMATCH:' + cid)
            errors = []
            if verdict in SUPPORTED:
                errors.extend(supported_checks(row, expected, verdict))
            if (captured and ((value.get('citation_validation') or {}).get('valid') is not True
                    or value.get('status') == 'CITATION_INVALID_DRAFT')) or row['status'] == 'APP_CONTRACT_ERROR':
                errors.append('INVALID_CITATION_OR_APP_CONTRACT')
            if verdict == 'INCORRECT_OR_UNSUPPORTED':
                errors.append('WRONG_OR_UNSUPPORTED_ASSERTION')
            clarification = clarification_ok(row, case, expected)
            if name == selected:
                if not clarification:
                    errors.append('CLARIFICATION_BEHAVIOR_NOT_PROVEN')
                if verdict != ('CORRECT_SUPPORTED' if expected['expected_status'] == 'answer' else 'LIMITATION_SUPPORTED'):
                    errors.append('EXPECTED_SUPPORTED_OUTCOME_NOT_MET')
                if not captured:
                    errors.append('SELECTED_CASE_NOT_MEASURED')
            blockers.extend({'attempt': name, 'case_id': cid, 'reason': code} for code in errors)
            summary[verdict] += 1
            per_case.append({'case_id': cid, 'verdict': verdict, 'clarification_ok': clarification,
                             'content_status': value.get('status'), 'errors': errors})
            page_rows.append((name, row, assessment, clarification))
        passes.append({'name': name, 'prediction_lock_sha256': lock_sha, 'outcomes_sha256': outcomes_sha,
            'geometry_sha256': sha(source_path), 'semantic_review_sha256': sha(review_path),
            'provider_attempts': lock['provider_attempts_this_pass'], 'verdict_counts': dict(summary),
            'operational_or_unmeasured_slots': len(gaps), 'cases': per_case})

    terminals = [read(path) for path in sorted((RUN / 'provider/records').glob('*/terminal.json'))]
    first_503 = any(item.get('terminal_status') == 'API_FAILURE' and item.get('http_status') == 503
        and item['completed_epoch'] <= first_pass_cutoff for item in terminals)
    require((len(names) == 2) == first_503 and selection['reason'] == (
        'LATEST_WHOLE_PASS_AFTER_PREDECLARED_PROVIDER_503_REPEAT' if first_503 else 'SINGLE_WHOLE_PASS'),
        'CLOSEOUT_UNPROVED_WHOLE_PASS_503_TRIGGER')
    transport = Counter(str(read(path).get('http_status'))
        for path in sorted((RUN / 'provider/records').glob('*/attempt_*_response.json')))
    selected_summary = passes[-1]
    gate = {'decision': 'KEEP_V10' if blockers else 'PASS_INTERNAL_REVIEWED_PILOT',
        'preregistration_sha256': prereg_sha, 'selected_attempt_sha256': sha(selection_path),
        'selected_attempt': selected, 'case_count': 10, 'outcomes_sha256': selected_summary['outcomes_sha256'],
        'prediction_lock_sha256': selected_summary['prediction_lock_sha256'], 'passes': passes,
        'provider_calls_total': previous_calls, 'provider_http_status_counts': dict(transport),
        'provider_terminal_failures': dict(Counter(str(item.get('http_status'))
            for item in terminals if item.get('terminal_status') == 'API_FAILURE')),
        'whole_pass_503_repeat': first_503, 'blockers': blockers, 'human_review_required': True,
        'production_approved': False, 'human_financial_acceptance': False, 'FPT_opened': False}
    return gate, page_rows


def assess():
    """Return the reproducible gate, without publishing artifacts or calling APIs."""
    return assess_all()[0]


def dashboard(gate, records):
    def esc(value):
        return html.escape(str(value if value is not None else ''), quote=True)

    parts = ['<!doctype html><html lang="vi"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             '<title>Kiểm tra pilot sau khi sửa đầu vào</title>',
             '<style>body{font:16px/1.55 system-ui;margin:auto;padding:24px;max-width:1050px;background:#f1f5f9;color:#102b43}article{background:white;padding:16px 20px;margin:15px 0;border-left:4px solid #2563a5;border-radius:10px}h2{font-size:20px}h3{font-size:17px}a{color:#1655a1}.answer,.quote{white-space:pre-wrap;overflow-wrap:anywhere}</style>',
             '<h1>Kiểm tra pilot sau khi sửa đầu vào</h1>',
             '<p><b>' + ('Đủ điều kiện bật pilot nội bộ có rà soát' if gate['decision'] == 'PASS_INTERNAL_REVIEWED_PILOT'
                          else 'Giữ V10') + '</b>. Đây là bộ kiểm 10 ca; chưa phải chứng nhận production.</p>',
             '<p>HTTP từ Gemini, tính riêng với kết quả nội dung: ' + esc(gate['provider_http_status_counts']) + '.</p>']
    for current_pass in gate['passes']:
        name = current_pass['name']
        parts.append(f'<h2>{esc(name)}{" — lần đánh giá chính" if name == gate["selected_attempt"] else ""}</h2>')
        parts.append('<ul>' + ''.join(f'<li>{esc(LABELS[key])}: {count}</li>'
            for key, count in current_pass['verdict_counts'].items()) + '</ul>')
        for attempt, row, assessment, clarification in records:
            if attempt != name:
                continue
            cid, value = row['case_id'], result(row)
            links = ' · '.join(f'<a href="{name}/source_pages/input_repair_{esc(cid)}_{int(page["page"])}.png">Trang {int(page["page"])}</a>'
                for page in row.get('source_pages') or [] if page.get('png_valid') is True)
            citations = ''.join(f'<li class="quote"><b>{esc(cite["source_id"])}</b> {esc(cite.get("quote"))}</li>'
                for cite in value.get('citations') or [])
            parts.append(f'<article><h3>{esc(cid)} — {esc(LABELS[assessment["verdict"]])}</h3><p>{esc(row["question"])}</p>'
                f'<p class="answer">{esc(value.get("answer_text") or "Không có câu trả lời được ghi nhận.")}</p>'
                f'<p>{esc(assessment["reason"])}</p><p>Làm rõ: {"đúng luồng" if clarification else "chưa xác nhận đúng luồng"}. {links}</p>'
                f'<details><summary>Nguồn trích dẫn</summary><ul>{citations}</ul></details></article>')
    if gate['blockers']:
        parts.append('<h2>Điều kiện chưa đạt</h2><ul>' + ''.join(
            f'<li>{esc(b["attempt"])} / {esc(b["case_id"])}: {esc(b["reason"])}</li>' for b in gate['blockers']) + '</ul>')
    parts.append('</html>')
    return '\n'.join(parts)


def main():
    gate, records = assess_all()
    target, report, receipt = (RUN / name for name in ('activation_gate.json', 'review_dashboard.html', 'closeout.json'))
    require(not any(path.exists() for path in (target, report, receipt)), 'CLOSEOUT_ALREADY_PUBLISHED')
    with report.open('x', encoding='utf8') as stream:
        stream.write(dashboard(gate, records))
        stream.flush()
        os.fsync(stream.fileno())
    write(receipt, {**gate, 'dashboard_sha256': sha(report), 'activation_is_separate': True})
    fd, staging = tempfile.mkstemp(prefix='.activation_gate_', suffix='.tmp', dir=RUN)
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            json.dump(gate, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        # The worker only sees the complete file, after both report artifacts.
        # Hard-link publication refuses to overwrite any already-published gate.
        os.link(staging, target)
    finally:
        os.unlink(staging)
    print(json.dumps({'decision': gate['decision'], 'selected_attempt': gate['selected_attempt'],
        'counts': gate['passes'][-1]['verdict_counts'], 'blockers': gate['blockers'],
        'activation_gate_sha256': sha(target)}, ensure_ascii=True))
    return 0 if gate['decision'] == 'PASS_INTERNAL_REVIEWED_PILOT' else 1


if __name__ == '__main__':
    raise SystemExit(main())
