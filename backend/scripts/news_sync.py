"""Durable News mirror. Never imported or invoked by the Chat request handler."""

import argparse
import json
import os
import signal
from functools import partial
from pathlib import Path
from threading import Event, Thread

from app.contexts.news.infrastructure.hybrid_dense import (
    REVISION,
    SharedEncoder,
    model_version,
    worker_app,
)
from app.contexts.news.infrastructure.repository import _INSTRUMENTS_BY_TICKER
from app.contexts.news.infrastructure.sync_jobs import SyncJobs
from app.contexts.news.infrastructure.sync_objects import NewsObjectStore
from app.contexts.news.infrastructure.sync_vectors import BGEEncoder, NewsVectors
from app.db.session import _session_factory


def model_path():
    cache = Path(os.getenv("NEWS_MODEL_CACHE", "/models"))
    folder = cache / "models--BAAI--bge-m3" / "snapshots" / REVISION
    required = (
        "config.json",
        "modules.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "pytorch_model.bin",
        "1_Pooling/config.json",
    )

    def ready():
        return all(
            (folder / name).is_file() and (folder / name).stat().st_size for name in required
        )

    if not ready() and os.getenv("NEWS_MODEL_DOWNLOAD", "true").lower() == "true":
        from huggingface_hub import snapshot_download

        snapshot_download(
            "BAAI/bge-m3",
            revision=REVISION,
            cache_dir=cache,
            allow_patterns=["*.json", "*.model", "pytorch_model.bin", "1_Pooling/*"],
        )
    if not ready():
        raise RuntimeError("Missing pinned News model snapshot")
    return str(folder)


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def run_batch(jobs, store, vectors, stop, *, batch, audit, lease=600):
    jobs.backfill(batch)
    processed = 0
    for _ in range(batch):
        if stop.is_set():
            break
        item = jobs.claim(lease_seconds=lease, audit_after_seconds=audit)
        if item is None:
            break
        stage = "object"
        try:
            store.ensure_bucket()
            key = store.ensure(item)
            jobs.mark_stored(item, key)
            stage = "index"
            companies = [
                _INSTRUMENTS_BY_TICKER[ticker][1]
                for ticker in item.annotations.get("tickers", [])
                if ticker in _INSTRUMENTS_BY_TICKER
            ]
            vectors.ensure_collection()
            chunks = vectors.sync(item, companies, heartbeat=partial(jobs.renew, item, lease))
            jobs.complete(item, chunks)
            emit(event="verified", document=item.document_id, chunks=chunks)
        except Exception as exc:
            jobs.fail(item, exc)
            emit(event="retry", document=item.document_id, stage=stage, error=type(exc).__name__)
        processed += 1
    return processed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", nargs="?", choices=["run", "once", "status", "probe", "serve"], default="run"
    )
    parser.add_argument("--query")
    args = parser.parse_args()
    env = os.environ
    half = env.get("NEWS_EMBED_FP16", "true").lower() == "true"
    version = model_version()
    jobs = SyncJobs(_session_factory(env["DATABASE_URL"]), version)
    if args.action == "status":
        emit(model=version, **jobs.status())
        return
    batch = int(env.get("NEWS_SYNC_BATCH", "16"))
    audit = int(env.get("NEWS_AUDIT_SECONDS", "86400"))
    interval = int(env.get("NEWS_SYNC_INTERVAL", "10"))
    lease = int(env.get("NEWS_SYNC_LEASE", "600"))
    if not 1 <= batch <= 512 or min(audit, interval, lease) < 1:
        raise ValueError("Invalid News sync limits")
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    store = NewsObjectStore.connect(
        endpoint=env["NEWS_S3_ENDPOINT"],
        bucket=env["NEWS_S3_BUCKET"],
        access_key=env["AWS_ACCESS_KEY_ID"],
        secret_key=env["AWS_SECRET_ACCESS_KEY"],
    )
    encoder = BGEEncoder(
        model_path(), threads=int(env.get("NEWS_EMBED_THREADS", "2")), low_memory=half
    )
    shared = SharedEncoder(encoder)
    server = None
    vectors = NewsVectors(
        env["NEWS_VECTOR_URL"],
        env["NEWS_VECTOR_COLLECTION"],
        version,
        shared,
        batch_size=int(env.get("NEWS_EMBED_BATCH", "2")),
        api_key=env.get("NEWS_VECTOR_KEY"),
    )
    try:
        if args.action == "probe":
            if not args.query:
                parser.error("probe requires --query")
            emit(points=vectors.query(args.query))
            return
        if args.action == "serve" or (
            args.action == "run" and env.get("NEWS_QUERY_EMBED_ENABLED", "").lower() == "true"
        ):
            import uvicorn

            encoder.warmup()
            emit(event="model_ready", model=version)
            server = uvicorn.Server(
                uvicorn.Config(
                    worker_app(shared, store),
                    host="0.0.0.0",
                    port=8091,
                    access_log=False,
                    limit_concurrency=12,
                    timeout_graceful_shutdown=5,
                )
            )
            thread = Thread(target=server.run, daemon=True)
            thread.start()
            while thread.is_alive() and not server.started and not stop.wait(0.1):
                pass
            if not server.started:
                raise RuntimeError("News query endpoint did not start")
            if args.action == "serve":
                while not stop.wait(1):
                    if not thread.is_alive():
                        raise RuntimeError("News query endpoint stopped")
                return
        # Initialize independently. A vector outage must not block the object checkpoint.
        pending = [store.ensure_bucket, vectors.ensure_collection]
        while not stop.is_set():
            for initialize in pending.copy():
                try:
                    initialize()
                    pending.remove(initialize)
                except Exception as exc:
                    emit(event=initialize.__name__, error=type(exc).__name__)
            # The daemon keeps a hot model. A one-shot audit only needs model
            # memory if a verified vector is actually missing or corrupt.
            if args.action == "run" and encoder.model is None:
                encoder.warmup()
                emit(event="model_ready", model=version)
            count = run_batch(jobs, store, vectors, stop, batch=batch, audit=audit, lease=lease)
            if args.action == "once":
                summary = jobs.status()
                emit(**summary)
                if summary["retry"] or (not count and pending):
                    raise SystemExit(1)
                return
            if count < batch:
                stop.wait(interval)
    finally:
        if server is not None:
            server.should_exit = True
        vectors.close()


if __name__ == "__main__":
    main()
