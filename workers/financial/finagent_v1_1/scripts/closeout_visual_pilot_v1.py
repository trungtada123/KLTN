"""Pin the display-only release and verify the prior pilot was not rewritten."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_pdf_highlight_20261102_a'


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    validation = load(OUT / 'live_validation.json')
    assert validation['status'] == 'PASS_LIVE_CANONICAL_SOURCE_HIGHLIGHTS'
    assert validation['location_counts'] == {'LOCATED': 46, 'PAGE_ONLY': 4}
    original = load(ROOT / 'runs/pilot_a_integration_20261102_a/pilot_integration_receipt.json')
    old_checked = 0
    for name, digest in original['artifact_sha256'].items():
        assert sha(ROOT / name) == digest, 'prior pilot integration artifact changed'
        old_checked += 1
    registered = load(ROOT / 'runs/pilot_a_integration_20261102_a/live20_after_cache_fix/registration.json')
    for name, digest in registered['code_pins'].items():
        assert sha(name) == digest, 'prior Candidate A implementation changed'
        old_checked += 1
    frozen = load(OUT / 'frozen_hash_verification.json')
    assert frozen['status'] == 'PASS_M2_A_B_HASHES_AND_PROTECTED_LEGACY_CODE_UNCHANGED'
    files = list((ROOT / 'src/finagent_pilot_visual').glob('*.py'))
    files += list((ROOT / 'static/pilot_a_v2').glob('*'))
    files += [ROOT / name for name in ('configs/pilot_a_visual.local.json',
        'scripts/start_candidate_a_visual_pilot.ps1', 'scripts/stop_candidate_a_visual_pilot.ps1',
        'scripts/stop_candidate_a_visual_pilot_v1.py', 'scripts/verify_pilot_pdf_highlights_live_v1.py')]
    report = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'PILOT_SOURCE_HIGHLIGHT_LIVE', 'url': 'http://127.0.0.1:8788/',
        'viewer_version': 'pilot-a-v2-source-highlight', 'candidate': 'A', 'top_k_unchanged': 5,
        'retrieval_changed': False, 'prompt_changed': False, 'model_changed': False,
        'Gemini_calls_for_visualization_validation': 0,
        'old_pilot_artifact_and_implementation_hashes_checked': old_checked,
        'prior_pilot_artifacts_unchanged': True, 'M2_A_B_and_v1_hashes_unchanged': True,
        'live_citation_occurrences_checked': 50, 'exact_location': 46, 'page_only': 4,
        'source_highlight_origin': 'AUTHORIZED_DRAFT_AND_CANONICAL_SOURCE_REGISTRY',
        'fake_browser_geometry_rejected': True, 'wrong_document_rejected': True,
        'credentials_retained': True, 'review_history_retained': True,
        'physical_PDF_pages': True, 'PDF_source_files_modified': False,
        'PNG_previews_inspected': [item['path'] for item in validation['previews']],
        'browser_visual_QA': 'BLOCKED_BROWSER_ACCESS_HOST_UNAVAILABLE',
        'synthetic_browser_DOM_flow_tests': 20, 'combined_Python_tests': 95,
        'final_backend_suite_tests': 24, 'tests_are_not_accuracy': True,
        'new_answer_accuracy_claim': False, 'production_approved': False,
        'quality_decision_unchanged': 'NO_GO_M2_QUALITY', 'FPT_opened': False,
        'implementation_pins': {str(path.relative_to(ROOT)): sha(path) for path in files if path.is_file()},
        'validation_sha256': sha(OUT / 'live_validation.json'),
        'frozen_hash_verification_sha256': sha(OUT / 'frozen_hash_verification.json'),
        'hash_design': 'Hashes external files only; no self-reference and no Gold/freeze modifications.'}
    with (OUT / 'visual_pilot_release_receipt.json').open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({key: report[key] for key in ('status', 'top_k_unchanged', 'exact_location', 'page_only',
        'old_pilot_artifact_and_implementation_hashes_checked', 'production_approved')}))


if __name__ == '__main__':
    main()
