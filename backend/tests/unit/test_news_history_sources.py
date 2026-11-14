from app.contexts.news.infrastructure.providers import LiveNewsCollector
from app.contexts.news.infrastructure.sources import source_for_url


def test_registered_issuer_disclosures_use_primary_source_with_same_owner_group():
    for url, source_id, group in [
        ("https://www.hoaphat.com.vn/tin-tuc/example.html", "hoaphat", "hoa-phat-group"),
        ("https://techcombank.com/content/dam/example.pdf", "techcombank", "techcombank"),
    ]:
        source = source_for_url(url)
        assert source.id == source_id
        assert source.source_type == "primary"
        assert source.full_text_retention
        assert source.origin_group == group


def test_primary_search_uses_registry_issuer_metadata_without_changing_other_queries():
    assert "hoaphat" in {
        s.id for s in LiveNewsCollector._search_sources("HPG tin tức", "HPG tin tức")
    }
    assert "techcombank" in {
        s.id for s in LiveNewsCollector._search_sources("TCB tin tức", "TCB tin tức")
    }
    assert "techcombank" not in {
        s.id for s in LiveNewsCollector._search_sources("FPT tin tức", "FPT tin tức")
    }
    assert "fpt" not in {
        s.id for s in LiveNewsCollector._search_sources("FPT Telecom", "FPT Telecom")
    }
