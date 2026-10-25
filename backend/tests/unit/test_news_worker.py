"""Worker refresh uses the shared repository and closes a usable snapshot."""

import pytest
from app.core.config import Settings
from app.db.models import Base
from app.workers.news import refresh_news
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.mark.asyncio
async def test_disabled_worker_does_not_collect_or_open_database():
    def forbidden():
        pytest.fail("disabled worker must not open database")

    assert (await refresh_news(settings=Settings(news_enabled=False), factory=forbidden))[
        "status"
    ] == "disabled"


@pytest.mark.asyncio
async def test_worker_preserves_failure_warning_and_freezes_local_corpus(tmp_path):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)

    class Collector:
        async def collect(self, question, existing):
            return [], ["RSS discovery failed for test publisher."]

    result = await refresh_news(
        settings=Settings(news_enabled=True, news_artifact_dir=str(tmp_path)),
        factory=sessionmaker(engine),
        collector=Collector(),
    )
    assert result["ingested_count"] == 0
    assert result["dataset_snapshot_id"].startswith("news-")
    assert result["warnings"] == ["RSS discovery failed for test publisher."]
    engine.dispose()
