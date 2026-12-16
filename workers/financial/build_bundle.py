"""Build a bounded source/evidence handoff without secrets, weights or old QA caches.

Only writes generated workspace/, assets/, research_archive/, evidence/ and
PATH_MAP.json under this script's staging directory. Runtime source is copied
byte-for-byte; notebooks are explicitly sanitized reference copies.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil

STAGING = Path(__file__).resolve().parent
DEFAULT_SOURCE = STAGING.parent
ALLOWED_OUTPUTS = {'workspace', 'assets', 'research_archive', 'evidence'}
TEXT_SUFFIXES = {'.py', '.ps1', '.sh', '.cmd', '.bat', '.json', '.jsonl', '.md',
    '.html', '.js', '.css', '.txt', '.toml', '.in', '.lock', '.yaml', '.yml', '.svg'}
SECRET_PATTERN = re.compile(r'(?<![A-Za-z0-9_])(?:AIza[A-Za-z0-9_-]{25,}|AQ\.[A-Za-z0-9_-]{25,})')
PRIVATE_LITERAL = re.compile(
    r'''(?i)(?:["']?(?:reviewer_api_key|api_key|access_token|refresh_token|client_secret|password|GEMINI_API_KEY|LANDINGAI_API_KEY)["']?\s*[:=]\s*)(["'])([A-Za-z0-9_.-]{24,})\1''')
NOTEBOOK_ASSIGNMENT = re.compile(
    r'''(?im)((?:\b[A-Za-z0-9_]*(?:api_?key|secret|password|access_token|refresh_token)[A-Za-z0-9_]*|os\.environ\s*\[\s*["'][^"']*(?:KEY|TOKEN|SECRET|PASSWORD)[^"']*["']\s*\])\s*(?::[^=\n]+)?=\s*)(["'])([^"'\r\n]{8,})\2''')
SYNTHETIC = re.compile(r'(?i)(?:synthetic|redacted|your[_-]|example|placeholder|changeme|never[_-]|must[_-]not)')


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for data in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(data)
    return digest.hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


class Builder:
    def __init__(self, source):
        self.root = Path(source).resolve()
        self.project = self.root.parent
        self.copied = {}
        self.skipped = []
        self.missing = []
        self.security_findings = []
        self.notebooks = []

    def local(self, name):
        text = str(name).replace('\\', '/')
        lowered = text.lower()
        for prefix in ('d:/experiments/finagent_v1_1/', '/mnt/d/experiments/finagent_v1_1/'):
            if lowered.startswith(prefix):
                return (self.root / text[len(prefix):]).resolve()
        for prefix in ('d:/experiments/', '/mnt/d/experiments/'):
            if lowered.startswith(prefix):
                return (self.project / text[len(prefix):]).resolve()
        if lowered.startswith('d:/'):
            return Path('D:/' + text[3:]).resolve()
        if lowered.startswith('/mnt/d/'):
            return Path('D:/' + text[7:]).resolve()
        if text.startswith('finagent_v1_1/'):
            return (self.project / text).resolve()
        path = Path(text)
        return path.resolve() if path.is_absolute() else (self.root / path).resolve()

    def destination(self, source):
        source = Path(source).resolve()
        if source.is_relative_to(self.root):
            return Path('workspace/finagent_v1_1') / source.relative_to(self.root)
        frozen = self.project / 'finagent_final'
        if source.is_relative_to(frozen):
            return Path('workspace/finagent_final') / source.relative_to(frozen)
        if source.suffix.lower() == '.pdf':
            return Path('assets/pdfs') / source.name
        raise ValueError('Unregistered external non-PDF dependency: ' + str(source))

    def target(self, relative):
        relative = Path(relative)
        target = (STAGING / relative).resolve()
        if (not target.is_relative_to(STAGING) or not relative.parts
                or relative.parts[0] not in ALLOWED_OUTPUTS):
            raise ValueError('Build target outside owned output directories')
        return target

    def scan(self, source, raw):
        if source.suffix.lower() not in TEXT_SUFFIXES:
            return []
        text = raw.decode('utf8', errors='replace')
        findings = []
        if SECRET_PATTERN.search(text):
            findings.append('API_TOKEN_LITERAL')
        if any(not SYNTHETIC.search(match.group(2)) for match in PRIVATE_LITERAL.finditer(text)):
            findings.append('PRIVATE_CREDENTIAL_LITERAL')
        return findings

    def copy(self, source, *, relative=None, expected=None, reason='runtime_source'):
        source = self.local(source)
        if not source.is_file():
            self.missing.append({'path': str(source), 'reason': reason})
            return None
        # No filesystem traversal is allowed through links or old private state.
        if source.is_symlink():
            raise ValueError('Source symlink is not an exportable dependency: ' + str(source))
        lower = source.name.lower()
        parts = {part.lower() for part in source.parts}
        if lower == '.env' or lower.startswith('.env.') or lower == 'demo_access.json' or parts.intersection({'__pycache__', '.venv', '.parser_venv'}):
            self.skipped.append({'path': str(source), 'reason': 'PRIVATE_OR_ENVIRONMENT_ARTIFACT'})
            return None
        if source.suffix.lower() in {'.pdf', '.json', '.jsonl', '.csv', '.xlsx', '.npy', '.ipynb'} and (
                'fpt' in lower or re.search(r'(?:^|[_\-.])gold(?:[_\-.]|$)', lower)):
            self.skipped.append({'path': str(source), 'reason': 'HELDOUT_OR_GOLD_ARTIFACT'})
            return None
        raw = source.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected is not None and digest != expected:
            raise ValueError('Frozen dependency hash differs: ' + str(source))
        relative = relative or self.destination(source)
        key = Path(relative).as_posix()
        if key in self.copied:
            if self.copied[key]['sha256'] != digest:
                raise ValueError('Destination collision: ' + key)
            return self.target(relative)
        findings = self.scan(source, raw)
        if findings:
            self.security_findings.append({'path': str(source), 'target': key, 'codes': findings,
                'required_pin': expected is not None, 'secret_values_recorded': False})
            return None
        target = self.target(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        if sha(target) != digest:
            raise RuntimeError('Copy verification failed: ' + key)
        self.copied[key] = {'source': str(source), 'sha256': digest,
            'size_bytes': len(raw), 'reason': reason, 'byte_preserved': True}
        return target

    def write(self, relative, payload):
        target = self.target(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
        return target

    def tree(self, folder, *, suffixes=None, reason='source_tree'):
        folder = self.local(folder)
        if not folder.is_dir():
            self.missing.append({'path': str(folder), 'reason': reason})
            return
        for path in sorted(folder.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts and (
                    suffixes is None or path.suffix.lower() in suffixes):
                self.copy(path, reason=reason)

    def pinned(self, pins, *, base=None, reason='frozen_pin'):
        for name, digest in pins.items():
            path = (base / name) if base is not None else self.local(name)
            self.copy(path, expected=digest, reason=reason)

    def source_closure(self):
        manifest_path = self.root / 'configs/pilot_source_manifest.json'
        manifest = read(manifest_path)
        self.copy(manifest_path)
        for doc, cfg in manifest['documents'].items():
            if doc not in {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}:
                raise ValueError('Unexpected document registration; not an unbounded data export')
            self.pinned(cfg['input_pins'], reason='canonical_source:' + doc)
            cache = cfg.get('corpus_cache')
            if cache:
                for field, pin_field in [('path', 'sha256'), ('runtime_path', 'runtime_sha256'),
                                         ('checkpoint_lock_path', 'checkpoint_lock_sha256')]:
                    self.copy(cache[field], expected=cache.get(pin_field), reason='accepted_corpus:' + doc)
                vector = self.local(cache['path'])
                producer = vector.parents[3]
                for filename in ('preregistration.json', 'model_runtime.json'):
                    self.copy(producer / filename, reason='corpus_producer_metadata')
        selected_path = self.root / 'runs/m1_m2_handoff_20261101_a/selected_candidate_config.json'
        self.copy(selected_path, expected='0d488bb54a433b0465ac74a2a902515f92485117d9fbf8e78c20b485c28ae30f', reason='selected_answer_authority')
        selected = read(selected_path)
        self.pinned(selected['answer']['source_code_pins'], reason='selected_answer_code_pin')
        frozen = self.project / 'finagent_final'
        self.pinned(selected['answer']['frozen_package_pins'], base=frozen, reason='frozen_package_pin')
        for name in ('FINAL_PIPELINE_MANIFEST.json', 'pyproject.toml', 'requirements.in', 'requirements.lock'):
            self.copy(frozen / name, reason='frozen_package_authority')
        retrieval_path = self.local(selected['retrieval']['config_path'])
        self.copy(retrieval_path, expected=selected['retrieval']['config_sha256'], reason='selected_retrieval_authority')
        retrieval = read(retrieval_path)
        self.pinned(retrieval['implementation_sha256'], reason='selected_retrieval_code_pin')
        self.pinned(retrieval['source_prediction_locks'], reason='retrieval_lock_metadata')
        # Runtime cache lineage reads the header-role lock and its sibling preregistration.
        for name in retrieval['source_prediction_locks']:
            if 'retrieval_header_role_20261031_a' in str(name):
                lock = self.local(name)
                self.copy(lock.with_name('preregistration.json'), expected=read(lock)['preregistration_sha256'],
                    reason='accepted_m1_cache_authority')
        freeze = self.root / 'runs/thesis_v1_1_freeze_20261105_a/freeze_manifest.json'
        self.copy(freeze, reason='historical_thesis_freeze_record')
        self.pinned(read(freeze)['code_and_evidence_pins'], reason='thesis_freeze_pin')

    def evidence(self):
        run = self.root / 'runs/pilot_flash31_acceptance_20261105_a'
        names = ('preregistration.json', 'cases.jsonl', 'source_expectations.jsonl', 'activation_gate.json',
            'closeout.json', 'offline_test_receipt.json', 'selected_attempt.json',
            'semantic_review_live_attempt_001.json', 'source_geometry_verification_live_attempt_001.json',
            'service_verification.json', 'review_dashboard.html', 'worker_terminal.json')
        for filename in names:
            self.copy(run / filename, reason='locked_acceptance_evidence')
        attempt = run / 'live_attempt_001'
        lock = read(attempt / 'predictions_lock.json')
        self.copy(attempt / 'predictions_lock.json', reason='locked_acceptance_evidence')
        self.copy(attempt / 'outcomes.jsonl', expected=lock['outcomes_sha256'], reason='locked_acceptance_outputs')
        for filename in ('ui_check.json', 'source_access.jsonl'):
            self.copy(attempt / filename, reason='locked_acceptance_evidence')
        outcomes = [json.loads(line) for line in (attempt / 'outcomes.jsonl').read_text(encoding='utf8').splitlines() if line]
        if len(outcomes) != 10:
            raise ValueError('Expected exactly ten locked records')
        for row in outcomes:
            result = ((row.get('answer') or {}).get('payload') or {}).get('result') or {}
            for field in ('request_artifact', 'result_artifact'):
                path = self.local(result[field])
                if not path.is_relative_to(attempt / 'inference'):
                    raise ValueError('Outcome artifact is outside the selected inference attempt')
                self.copy(path, reason='fresh_generation_request_or_result')
        for run_name in ('pilot_flash31_real_preflight_20261105_a', 'pilot_flash31_scope_preflight_20261105_a'):
            for path in sorted((self.root / 'runs' / run_name).glob('*.json')):
                self.copy(path, reason='three_case_preflight_evidence')
        summary = self.root / 'runs/m1_m2_handoff_20261101_a'
        for filename in ('selected_candidate_config.json', 'index.html'):
            path = summary / filename
            if path.exists():
                self.copy(path, reason='m1_m2_selected_summary')

    def notebook_archive(self):
        for source in sorted(self.project.glob('phase*.ipynb')):
            raw = source.read_bytes()
            notebook = json.loads(raw.decode('utf-8-sig'))
            count = {'outputs_removed': 0, 'credential_fragments_redacted': 0}
            for cell in notebook.get('cells', []):
                if cell.get('cell_type') == 'code':
                    count['outputs_removed'] += len(cell.get('outputs', []))
                    cell['outputs'] = []
                    cell['execution_count'] = None
                cell.pop('attachments', None)
            notebook.get('metadata', {}).pop('widgets', None)

            def clean(value):
                if isinstance(value, str):
                    value, n = SECRET_PATTERN.subn('[REDACTED_API_TOKEN]', value)
                    count['credential_fragments_redacted'] += n
                    value, n = NOTEBOOK_ASSIGNMENT.subn(lambda m: m.group(1) + m.group(2) + '[REDACTED_CREDENTIAL]' + m.group(2), value)
                    count['credential_fragments_redacted'] += n
                    value, n = PRIVATE_LITERAL.subn(lambda m: m.group(0).replace(m.group(2), '[REDACTED_CREDENTIAL]'), value)
                    count['credential_fragments_redacted'] += n
                    return value
                if isinstance(value, list):
                    return [clean(item) for item in value]
                if isinstance(value, dict):
                    return {key: clean(item) for key, item in value.items()}
                return value
            notebook = clean(notebook)
            notebook.setdefault('metadata', {})['finagent_handoff'] = {
                'classification': 'SANITIZED_RESEARCH_REFERENCE_NOT_RUNTIME_OR_BYTE_EXACT_ORIGINAL',
                'original_source_sha256': hashlib.sha256(raw).hexdigest(),
                'outputs_cleared': True, 'credential_literals_redacted': True}
            relative = Path('research_archive/notebooks') / source.name
            target = self.write(relative, notebook)
            findings = self.scan(source.with_suffix('.json'), target.read_bytes())
            if findings:
                raise ValueError('Sanitized notebook still contains a credential pattern: ' + source.name)
            self.notebooks.append({'original_source': str(source), 'original_sha256': hashlib.sha256(raw).hexdigest(),
                'sanitized_path': relative.as_posix(), 'sanitized_sha256': sha(target), **count})
        self.write('research_archive/NOTEBOOK_LINEAGE.json', {'classification': 'SANITIZED_REFERENCE_ONLY',
            'runtime_requires_notebooks': False, 'original_notebook_bytes_included': False,
            'records': self.notebooks})

    def path_map(self):
        rows = []
        for doc, cfg in read(self.root / 'configs/pilot_source_manifest.json')['documents'].items():
            original = str(cfg['pdf_path']).replace('\\', '/')
            target = self.destination(self.local(original)).as_posix()
            wsl = '/mnt/' + original[0].lower() + original[2:] if re.match(r'^[A-Za-z]:/', original) else None
            for name in (original, wsl):
                if name:
                    rows.append({'from': name, 'to': target, 'match': 'exact', 'source_document': doc})
        for original, target in [('D:/experiments/finagent_v1_1', 'workspace/finagent_v1_1'),
                                 ('D:/experiments/finagent_final', 'workspace/finagent_final')]:
            rows.extend([{'from': original, 'to': target, 'match': 'prefix'},
                {'from': '/mnt/d' + original[2:], 'to': target, 'match': 'prefix'}])
        rows.sort(key=lambda item: len(item['from']), reverse=True)
        payload = {'schema_version': 1, 'resolution': 'LONGEST_PREFIX_OR_EXACT_BEFORE_LEGACY_PATH_RESOLUTION',
            'paths_relative_to_bundle_root': True, 'frozen_file_bytes_rewritten': False, 'relocations': rows}
        (STAGING / 'PATH_MAP.json').write_text(json.dumps(payload, indent=2) + '\n', encoding='utf8')

    def run(self):
        for folder, suffixes in [('src', {'.py', '.json', '.md'}),
                ('scripts', {'.py', '.ps1', '.sh', '.cmd', '.bat'}), ('docs', None), ('static', None)]:
            self.tree(self.root / folder, suffixes=suffixes)
        for filename in ('pyproject.toml', 'requirements.in', 'requirements.lock', 'requirements.api.in', 'README.md'):
            self.copy(self.root / filename, reason='project_packaging')
        self.copy(self.root / 'configs/pilot_a_dialogue.local.json', reason='original_runtime_configuration')
        self.source_closure()
        self.evidence()
        self.notebook_archive()
        self.path_map()
        self.write('research_archive/REFERENCE_ARCHIVE.json', {
            'classification': 'BOUNDED_HANDOFF_NOT_ALL_EXPERIMENT_RUNS',
            'copied_runtime_is_byte_preserved': True,
            'historical_docs_included': True,
            'all_historical_run_payloads_included': False,
            'unshipped_historical_links': 'Historical docs/receipts can reference runs or questions not included. Such references are provenance, not a claim that every old run can be replayed from this bundle.',
            'explicit_run_payload_policy': 'Only selected configuration/cache authorities, thesis freeze pins, ten-case acceptance, three-case preflight and small M1/M2 summaries are copied.',
            'Gold_data_or_FPT_pdf_included': False,
            'credentials_or_environment_folders_included': False})
        totals = {'files_copied_byte_exact': len(self.copied),
            'bytes_copied_byte_exact': sum(item['size_bytes'] for item in self.copied.values()),
            'sanitized_notebooks': len(self.notebooks), 'missing_dependencies': len(self.missing),
            'security_findings': len(self.security_findings), 'skipped_private_or_heldout': len(self.skipped)}
        self.write('evidence/BUILD_RECEIPT.json', {'schema_version': 1,
            'status': 'PASS_BOUNDED_EXPORT' if not self.missing and not self.security_findings else 'BLOCKED_EXPORT_REQUIRES_REVIEW',
            'created_at': datetime.now(timezone.utc).isoformat(), 'source_root': str(self.root),
            'totals': totals, 'missing': self.missing, 'security_findings': self.security_findings,
            'skipped': self.skipped, 'copies': self.copied,
            'API_calls': 0, 'model_downloads': 0, 'source_files_modified': False,
            'portable_runtime_verified_by_build': False})
        print(json.dumps(totals, indent=2))
        return 0 if not self.missing and not self.security_findings else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', default=str(DEFAULT_SOURCE))
    return Builder(parser.parse_args().source_root).run()


if __name__ == '__main__':
    raise SystemExit(main())
