"""User symbol casing must not weaken issuer evidence extracted from articles."""
from datetime import UTC, datetime, timedelta

import pytest
from app.contexts.news.application.planner import has_vnd_currency_mention, plan_news_query, resolve_tickers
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
    ('Tin fpt telecom mới nhất', ['FOX']), ('Tin fpt retail', ['FRT']),
    ('Tin TP HCM', []), ('Tin thành phố HCM', []),
    ('Tin hcm securities', ['HCM']), ('Giá 100 tỷ vnd', []),
    ('Tỷ giá usd/vnd', []), ('Tin cổ phiếu vnd', ['VND']),
])
def test_query_case_preserves_existing_ambiguity_guards(text, expected):
    assert plan_news_query(text, context_as_of=AS_OF).tickers == expected


@pytest.mark.parametrize('text', [
    'Lãi suất VND qua đêm tăng trở lại.',
    'Lãi suất cho vay VND và thanh khoản liên ngân hàng.',
    'Ngân hàng điều chỉnh lãi suất tiền gửi VND.',
    'Tỷ giá EUR/VND tăng trong ngày.',
    'VND mạnh hơn so với USD.',
    'Cổ phiếu chịu ảnh hưởng khi lãi suất VND tăng.',
])
def test_vnd_currency_context_does_not_create_an_issuer(text):
    assert has_vnd_currency_mention(text)
    assert resolve_tickers(text) == []
    assert plan_news_query(text, context_as_of=AS_OF).tickers == []
    assert plan_news_query(text, context_as_of=AS_OF, context_ticker='VND').tickers == []


@pytest.mark.parametrize(('text', 'expected'), [
    ('Cổ phiếu FPT chịu tác động khi lãi suất VND tăng.', ['FPT']),
    ('Cổ phiếu VND 12.000 đồng khi lãi suất VND tăng.', ['VND']),
    ('Mã VND tăng dù tỷ giá USD/VND đi ngang.', ['VND']),
    ('Lãi suất VND tăng, cổ phiếu VNDirect vẫn đi ngang.', ['VND']),
])
def test_vnd_currency_and_instrument_can_appear_in_the_same_text(text, expected):
    assert has_vnd_currency_mention(text)
    assert resolve_tickers(text) == expected
    assert plan_news_query(text, context_as_of=AS_OF).tickers == expected


def test_vnd_explicit_instrument_is_not_a_currency_mention():
    assert not has_vnd_currency_mention('Cổ phiếu VND 12.000 đồng.')
    assert resolve_tickers('VND stock') == ['VND']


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


def test_explicit_out_of_catalog_ticker_requires_a_source_mention():
    document = NewsDocument(
        id='explicit-code', source_id='cafef', source_name='CafeF', source_type='media',
        canonical_url='https://cafef.vn/explicit-code.chn',
        title='Doanh nghiệp công bố kế hoạch', text='Công ty (QXH) công bố kế hoạch đầu tư.',
        published_at=AS_OF - timedelta(hours=2), first_seen_at=AS_OF - timedelta(hours=1),
        ingested_at=AS_OF - timedelta(hours=1), available_at=AS_OF - timedelta(hours=1),
    )
    misleading = document.model_copy(update={
        'id': 'only-metadata', 'canonical_url': 'https://cafef.vn/different-company.chn',
        'text': 'Công ty công bố kế hoạch đầu tư.', 'tickers': ['QXH'],
    })
    query = plan_news_query('Tin tức mới nhất', context_as_of=AS_OF, context_ticker=' qxh ')

    assert query.tickers == ['QXH']
    assert eligible_documents(query, [misleading, document])[0] == [document]
    assert resolve_tickers('Công ty tìm API tốt hơn', user_query=True) == []
    assert plan_news_query('Tin tức mới nhất', context_ticker='AB--C').tickers == []
