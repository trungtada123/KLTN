"""User symbol casing must not weaken issuer evidence extracted from articles."""
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import plan_news_query, resolve_tickers
from app.contexts.news.domain.models import NewsDocument
from app.contexts.news.infrastructure.retrieval import eligible_documents

AS_OF = datetime(2026, 11, 7, 15, tzinfo=UTC)


@pytest.mark.parametrize('symbol', ['FPT', 'HPG', 'TCB', 'VCB', 'SSI'])
def test_query_symbol_case_does_not_change_issuer(symbol):
    for spelling in (symbol, symbol.lower(), symbol.title()):
        query = plan_news_query(f'Tin tức mới nhất của {spelling}', context_as_of=AS_OF)
        assert query.tickers == [symbol]


@pytest.mark.parametrize('text', [
    'latest gas prices', 'new CEO appointment', 'a bid for a new contract',
    'dig for minerals', 'pan sales rise', 'pow in international news',
])
def test_lowercase_ordinary_words_do_not_create_issuer_evidence(text):
    assert resolve_tickers(text) == []
    assert plan_news_query(text, context_as_of=AS_OF).tickers == []


@pytest.mark.parametrize(('text', 'expected'), [
    ('Tin cổ phiếu gas', ['GAS']), ('Tin cổ phiếu bid', ['BID']),
    ('Tin fpt telecom mới nhất', []), ('Tin fpt retail', ['FRT']),
    ('Tin TP HCM', []), ('Tin thành phố HCM', []),
    ('Tin hcm securities', ['HCM']), ('Giá 100 tỷ vnd', []),
    ('Tỷ giá usd/vnd', []), ('Tin cổ phiếu vnd', ['VND']),
])
def test_query_case_preserves_existing_ambiguity_guards(text, expected):
    assert plan_news_query(text, context_as_of=AS_OF).tickers == expected


def test_lowercase_multi_issuer_query_keeps_explicit_secondary_company():
    document = NewsDocument(
        id='both', source_id='cafef', source_name='CafeF', source_type='media',
        canonical_url='https://cafef.vn/both-companies.chn',
        title='HPG công bố hợp tác', text='HPG và FPT công bố hợp tác công nghệ.',
        published_at=AS_OF-timedelta(hours=2), first_seen_at=AS_OF-timedelta(hours=1),
        ingested_at=AS_OF-timedelta(hours=1), available_at=AS_OF-timedelta(hours=1),
    )
    query = plan_news_query('Tin hpg và fpt', context_as_of=AS_OF)
    assert set(query.tickers) == {'HPG', 'FPT'}
    assert eligible_documents(query, [document])[0] == [document]
    assert eligible_documents(plan_news_query('Tin fpt', context_as_of=AS_OF), [document])[0] == []
