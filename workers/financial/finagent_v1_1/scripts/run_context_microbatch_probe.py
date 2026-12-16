"""Probe nguồn thuần: top4 text dài nhất ACB indexed corpus, không QA/Gold.

Chỉ khảo sát tốc độ/bộ nhớ runtime batch1. Không tạo rankings hoặc metric QA.
"""
import argparse
from datetime import datetime,timezone
import gc
import hashlib
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time

OWN=Path(__file__).resolve().parents[1]
sys.dont_write_bytecode=True
sys.path.insert(0,str(OWN/'scripts'))
sys.path.insert(0,str(OWN/'src'))
from corpus_microbatch1_adapter import CorpusMicrobatch1Adapter
from run_context_retrieval_microbatch1 import (EXPECTED_PACKAGES,RetrievalGuard,artifact_pins,local,sha,write)
from finagent_v11.frozen_reference_r5 import verify_frozen_package,_frozen_imports

SOURCE_ROOT=OWN/'runs/live_baseline_r5_outcomes_20261021_a/acb_dev2/upstream'
SOURCE_PINS={'chunks_c1.jsonl':'a93da648cb70406a4341db17ead8710152d7b7b37e3da70fffbc9090833d0f13',
 'source_registry.jsonl':'3a378201c6ce0ca255d9793611945094c32fee76014c21c8671925275b4c0ba4',
 'document_manifest.json':'d6f7e7d7a84954722256bd0006a88bc2842b1b771b553594028f1b4772abde72'}


def select_source_probe(chunks,count=4):
    if count!=4 or len({r['chunk_id'] for r in chunks})!=len(chunks):
        raise ValueError('Fixed source-only probe requires four unique chunks')
    return sorted(chunks,key=lambda r:(-len(r['content']),r['chunk_id']))[:count]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project-root',default=str(OWN.parent))
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    project,output=local(args.project_root),local(args.output)
    if output.exists() or output.parent!=OWN/'runs' or not output.name.startswith('context_retrieval_microbatch_probe_'):
        raise ValueError('New append-only probe attempt required')
    # Expected source-only pins copied from accepted paired registration before probe.
    source_pins=dict(SOURCE_PINS)
    frozen,pins=verify_frozen_package(project)
    for name,expected in source_pins.items():
        if sha(SOURCE_ROOT/name)!=expected:raise ValueError('Source-only probe input drift: '+name)
    from run_live_baseline_r5 import configure_runtime
    configure_runtime(project)
    sys.pycache_prefix=str(OWN/'.runtime_cache/context_retrieval/pycache')
    code_paths=[Path(__file__).resolve(),OWN/'scripts/corpus_microbatch1_adapter.py',
        OWN/'scripts/run_context_retrieval_microbatch1.py',OWN/'scripts/run_context_retrieval_experiment_v1.py',
        OWN/'scripts/retrieval_context_representation_v1.py',OWN/'scripts/run_live_baseline_r5.py',
        OWN/'src/finagent_v11/storage.py',OWN/'src/finagent_v11/frozen_reference_r5.py']
    prereg={'status':'SOURCE_ONLY_RUNTIME_PROBE_NOT_RETRIEVAL',
        'created_at':datetime.now(timezone.utc).isoformat(),
        'selection':'FOUR_LONGEST_INDEXED_ACB_TEXTS_BY_CHARACTER_LENGTH_THEN_CHUNK_ID_NO_QUESTION',
        'frozen_factory':True,'dtype':'float32','max_seq_length':8192,'requested_corpus_batch':8,'effective_corpus_batch':1,
        'query_encoding':False,'rankings_generated':False,'Gold_content_reads':0,'Gemini_calls':0,
        'source_pins':{str(SOURCE_ROOT/name):expected for name,expected in source_pins.items()},
        'code_pins':{str(p):sha(p) for p in code_paths},'frozen_package_pins':pins,
        'frozen_manifest_sha256':sha(frozen/'FINAL_PIPELINE_MANIFEST.json')}
    output.mkdir()
    write(output/'preregistration.json',prereg)
    allowed=[*code_paths,*[SOURCE_ROOT/name for name in source_pins],
        frozen/'FINAL_PIPELINE_MANIFEST.json',*[frozen/name for name in pins]]
    guard=RetrievalGuard(project,output,allowed,[])
    guard.install()
    started=time.perf_counter()
    model=None
    result={'status':'BLOCKED_SOURCE_ONLY_RUNTIME_PROBE','model_instances_created':0,
        'Gold_content_reads':0,'Gemini_calls':0,'retrieval_executed':False}
    try:
        from retrieval_context_representation_v1 import build_contextual_corpus
        def load(name,jsonl=False):
            content=(SOURCE_ROOT/name).read_text(encoding='utf8')
            return [json.loads(x) for x in content.splitlines() if x.strip()] if jsonl else json.loads(content)
        indexed=build_contextual_corpus(load('chunks_c1.jsonl',True),load('source_registry.jsonl',True),load('document_manifest.json'))['rows']
        selected=select_source_probe(indexed)
        write(output/'selected_source_texts.jsonl',selected,True)
        packages={name:importlib.metadata.version(name) for name in EXPECTED_PACKAGES}
        if packages!=EXPECTED_PACKAGES:raise ValueError('Pinned ML runtime drift')
        with _frozen_imports(frozen,pins):
            torch=importlib.import_module('torch')
            model=importlib.import_module('finagent.retrieval.models').load_bge_model(frozen/'configs/model_revision.json',atomic=False)
            result['model_instances_created']=1
            runtime={'actual_devices':sorted({str(p.device) for p in model.parameters()}),
                'actual_dtypes':sorted({str(p.dtype) for p in model.parameters()}),'max_seq_length':model.max_seq_length,
                'allocation_metadata':getattr(model,'finagent_allocation_metadata',None),'packages':packages}
            write(output/'model_runtime.json',runtime)
            if torch.cuda.is_available():torch.cuda.reset_peak_memory_stats()
            def receipt(row):write(output/'encode_receipts'/f"{row['sequence']:04d}_{row['status'].lower()}.json",row)
            proxy=CorpusMicrobatch1Adapter(model,receipt)
            texts=[r['content'] for r in selected]
            encode_start=time.perf_counter()
            embeddings=proxy.encode(texts,batch_size=8,show_progress_bar=True,convert_to_numpy=True,normalize_embeddings=True)
            np=importlib.import_module('numpy')
            embeddings=np.asarray(embeddings,dtype=np.float32)
            norms=np.linalg.norm(embeddings,axis=1)
            if embeddings.shape!=(4,1024) or not np.allclose(norms,1.0,atol=.001):raise ValueError('Probe embedding shape/norm failure')
            np.save(output/'probe_embeddings.npy',embeddings,allow_pickle=False)
            result.update(status='PASS_SOURCE_ONLY_RUNTIME_PROBE_NOT_RETRIEVAL_PASS',
                encode_seconds=time.perf_counter()-encode_start,embedding_shape=list(embeddings.shape),
                mean_l2_norm=float(norms.mean()),peak_cuda_allocated_bytes=torch.cuda.max_memory_allocated() if torch.cuda.is_available() else None,
                peak_cuda_reserved_bytes=torch.cuda.max_memory_reserved() if torch.cuda.is_available() else None,
                source_selection=[{'chunk_id':r['chunk_id'],'characters':len(r['content'])} for r in selected])
    except BaseException as error:
        result.update(error_type=type(error).__name__,error=str(error))
        raise
    finally:
        result.update(elapsed_seconds=time.perf_counter()-started,denied_events=guard.denied,
                      Gold_content_reads=guard.gold_content_reads)
        write(output/'runtime_receipt.json',result)
        write(output/'access_log.json',{'events':guard.events,'denied_events':guard.denied,'Gold_content_reads':guard.gold_content_reads})
        write(output/'probe_lock.json',{'created_at':datetime.now(timezone.utc).isoformat(),'status':result['status'],
            'artifact_pins':artifact_pins(output)})
        model=None
        gc.collect()
    print(json.dumps(result,ensure_ascii=True))


if __name__=='__main__':main()
