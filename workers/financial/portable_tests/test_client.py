"""Subprocess protocol tests with a fake scientific facade; no GPU or API."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('portable_finagent_client', ROOT / 'integration/client.py')
client_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client_module)
FinAgentClient = client_module.FinAgentClient
FinAgentClientError = client_module.FinAgentClientError
FinAgentWorkerError = client_module.FinAgentWorkerError

FAKE_FEATURE = '''
import os
from pathlib import Path
import time

class FakeFeature:
    def __init__(self, root, runtime_dir=None):
        self.root = root
        self.runtime = runtime_dir
    def methods(self):
        return ['interpret','answer','documents','status','close']
    def documents(self):
        print('scientific startup/progress chatter')
        return {'http_status':200,'payload':{'documents':['test_document'],'pid':os.getpid()}}
    def interpret(self, document_id, question, context_session_id=None):
        print('scientific request chatter')
        if question == 'explode':
            raise RuntimeError('SENTINEL_PRIVATE_CREDENTIAL')
        if question == 'crash':
            os._exit(17)
        if question == 'large':
            return {'content':'x'*8192}
        return {'http_status':200,'payload':{'question':question,'document_id':document_id,
            'context_session_id':context_session_id,'pid':os.getpid()}}
    def answer(self, document_id, session_id, expected_revision):
        marker = Path(self.runtime) / 'answer_calls.txt'
        with marker.open('a') as output:
            output.write('one call\\n')
            output.flush()
        if document_id == 'slow':
            time.sleep(10)
        return {'http_status':200,'payload':{'status':'ANSWER_DRAFT'}}
    def status(self):
        return {'http_status':200,'payload':{'pythonpath':os.environ.get('PYTHONPATH'),
            'pythonhome':os.environ.get('PYTHONHOME'),'pid':os.getpid(),
            'key_present':os.environ.get('GEMINI_API_KEY')=='SENTINEL_PRIVATE_CREDENTIAL'}}
    def close(self):
        return {'http_status':200,'payload':{'closed':True}}

def create_feature(root, gemini_api_key=None, runtime_dir=None, actor='analyst',warmup=True,offline=False):
    assert offline is True and warmup is False
    print('scientific import/model chatter')
    return FakeFeature(root,runtime_dir)
'''


@pytest.fixture
def fake_bundle(tmp_path):
    root = tmp_path / 'bundle'
    integration = root / 'integration'
    integration.mkdir(parents=True)
    (integration / '__init__.py').write_text('', encoding='utf8')
    shutil.copyfile(ROOT / 'integration/worker.py', integration / 'worker.py')
    (integration / 'finagent_feature.py').write_text(FAKE_FEATURE, encoding='utf8')
    return root


def create(fake_bundle, **kwargs):
    return FinAgentClient(sys.executable, fake_bundle, runtime_dir=fake_bundle,
                          offline=True, startup_timeout=10, **kwargs)


def test_persistent_worker_roundtrip_unicode_and_no_scientific_stdout(fake_bundle):
    with create(fake_bundle) as client:
        assert client.ready['offline'] is True
        assert client.ready['http_server_started'] is False
        first = client.documents()['payload']['pid']
        second = client.interpret('test_document', 'Lợi nhuận kỳ này bao nhiêu?')['payload']
        assert second['pid'] == first
        assert second['question'] == 'Lợi nhuận kỳ này bao nhiêu?'
        assert client.status()['payload']['pid'] == first
    assert client._process.poll() is not None
    client.close()  # idempotent


def test_sanitizes_python_environment_and_keeps_secret_out_of_argv(fake_bundle):
    with create(fake_bundle, env={'PYTHONPATH':'WRONG_HOST_LIBRARIES',
            'PYTHONHOME':'WRONG_HOST_INTERPRETER','GEMINI_API_KEY':'SENTINEL_PRIVATE_CREDENTIAL'}) as client:
        status = client.status()['payload']
        assert status['pythonpath'] is status['pythonhome'] is None
        assert status['key_present'] is True
        assert 'SENTINEL_PRIVATE_CREDENTIAL' not in str(client._process.args)
    assert not list(fake_bundle.rglob('.env'))


def test_safe_error_contains_only_class_and_does_not_restart_worker(fake_bundle):
    with create(fake_bundle) as client:
        pid = client.status()['payload']['pid']
        with pytest.raises(FinAgentWorkerError, match='^RuntimeError$'):
            client.interpret('test_document','explode')
        assert client.status()['payload']['pid'] == pid


def test_concurrent_host_calls_are_serialized_with_correct_reply_ids(fake_bundle):
    with create(fake_bundle) as client:
        with ThreadPoolExecutor(max_workers=4) as executor:
            rows = list(executor.map(lambda i: client.interpret('test_document',str(i)),range(8)))
        assert [row['payload']['question'] for row in rows] == [str(i) for i in range(8)]
        assert len({row['payload']['pid'] for row in rows}) == 1


def test_timeout_does_not_retry_answer_or_kill_unrelated_child(fake_bundle):
    unrelated = subprocess.Popen([sys.executable,'-c','import time; time.sleep(15)'],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    client = create(fake_bundle, timeout=0.5)
    try:
        with pytest.raises(FinAgentClientError, match='not retried'):
            client.answer('slow','session_test',1)
        assert client._process.poll() is not None
        assert (fake_bundle / 'answer_calls.txt').read_text().splitlines() == ['one call']
        assert unrelated.poll() is None
        with pytest.raises(FinAgentClientError, match='closed'):
            client.answer('slow','session_test',1)
    finally:
        client.close()
        unrelated.terminate()
        unrelated.wait(timeout=5)


def test_crashed_child_is_reported_without_retry(fake_bundle):
    client = create(fake_bundle)
    try:
        with pytest.raises(FinAgentClientError, match='closed or invalid'):
            client.interpret('test_document','crash')
        assert client._process.poll() is not None
    finally:
        client.close()


def test_response_frame_is_bounded(fake_bundle, monkeypatch):
    client = create(fake_bundle)
    try:
        monkeypatch.setattr(client_module,'MAX_FRAME_BYTES',512)
        with pytest.raises(FinAgentClientError, match='closed or invalid'):
            client.interpret('test_document','large')
        assert client._process.poll() is not None
    finally:
        client.close()


def test_non_whitelisted_method_is_local_error(fake_bundle):
    with create(fake_bundle) as client:
        with pytest.raises(ValueError, match='unsupported'):
            client._call('eval',{'code':'1+1'})
        assert client.status()['http_status'] == 200
