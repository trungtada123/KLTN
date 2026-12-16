"""Forward runtime adapter: corpus batch8→1, query16 giữ nguyên.

Không đổi tokenizer/text/max_seq_length/precision/scoring hoặc model factory.
Không fallback nếu encode fail. Đây không phải historical batch8 exact.
"""
import copy
from datetime import datetime, timezone
import hashlib
import json
import time

CLASSIFICATION='RUNTIME_CORPUS_MICROBATCH_1_NOT_HISTORICAL_EXACT'


def texts_sha(texts):
    return hashlib.sha256(json.dumps(texts,ensure_ascii=False,separators=(',',':')).encode('utf8')).hexdigest()


class CorpusMicrobatch1Adapter:
    def __init__(self,model,receipt=None):
        self._model=model
        self._receipt=receipt
        self._sequence=0

    def __getattr__(self,name):
        return getattr(self._model,name)

    def encode(self,texts,**kwargs):
        expected={'batch_size','show_progress_bar','convert_to_numpy','normalize_embeddings'}
        if (set(kwargs)!=expected or type(kwargs.get('batch_size')) is not int
                or kwargs['batch_size'] not in (8,16)
                or any(kwargs[k] is not True for k in expected-{'batch_size'})
                or not isinstance(texts,list) or not texts or not all(isinstance(t,str) for t in texts)):
            raise ValueError('Microbatch adapter requires exact frozen encode contract')
        self._sequence+=1
        requested=kwargs['batch_size']
        effective=1 if requested==8 else 16
        forwarded=dict(kwargs,batch_size=effective)
        row={'classification':CLASSIFICATION,'sequence':self._sequence,
             'requested_batch_size':requested,'effective_batch_size':effective,
             'input_text_count':len(texts),'input_texts_sha256':texts_sha(texts),
             'arguments_other_than_batch_unchanged':True,
             'created_at':datetime.now(timezone.utc).isoformat()}
        def emit(status,**extra):
            if self._receipt:self._receipt(copy.deepcopy(dict(row,status=status,**extra)))
        emit('STARTED')
        started=time.perf_counter()
        try:
            result=self._model.encode(texts,**forwarded)
        except BaseException as error:
            emit('FAILED',elapsed_seconds=time.perf_counter()-started,error_type=type(error).__name__,error=str(error))
            raise
        emit('COMPLETE',elapsed_seconds=time.perf_counter()-started)
        return result
