"""SQL boundary controls use model queries, not answer/query templates."""

import sqlite3

import pytest
import sqlglot
from app.contexts.query.infrastructure.market_sql_ast import prepare_market_sql

SCHEMA = {
    "price_bars": {
        "id": "BIGINT",
        "instrument_id": "TEXT",
        "ts": "TIMESTAMP",
        "close": "DECIMAL",
        "volume": "BIGINT",
    },
    "instruments": {"id": "TEXT", "ticker": "TEXT"},
}
PROJECTIONS = {
    "price_bars": "SELECT id, instrument_id, ts, close, volume FROM raw_bars WHERE visible = 1",
    "instruments": "SELECT id, ticker FROM raw_instruments WHERE permitted = 1",
}


def prepare(sql, **kwargs):
    return prepare_market_sql(sql, PROJECTIONS, schema=SCHEMA, **kwargs)


def execute(sql):
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE raw_bars(id INTEGER, instrument_id TEXT, ts TEXT,
                                  close REAL, volume INTEGER, visible INTEGER);
            INSERT INTO raw_bars VALUES
              (1, 'a', '2025-01-01', 10.0, 100, 1),
              (2, 'a', '2025-01-02', 20.0, 200, 1),
              (3, 'a', '2025-01-03', 30.0, 300, 1),
              (4, 'a', '2025-01-04', 999.0, 9999, 0);
            CREATE TABLE raw_instruments(id TEXT, ticker TEXT, permitted INTEGER);
            INSERT INTO raw_instruments VALUES ('a', 'AAA', 1), ('b', 'BBB', 0);
        """)
        return db.execute(sql).fetchall()


def test_model_cte_averages_last_n_scoped_rows_before_outer_limit():
    raw = """WITH recent AS (
        SELECT close FROM price_bars ORDER BY ts DESC LIMIT 2
    ) SELECT AVG(close) AS average_close FROM recent"""
    result = prepare(raw, max_rows=4)
    assert result.raw_sql == raw
    assert execute(result.executed_sql) == [(25.0,)]
    assert result.referenced_tables == ("price_bars",)
    assert result.output_columns == ("average_close",)
    assert result.column_lineage == {"average_close": ("price_bars.close",)}
    assert "LIMIT 5" in result.executed_sql


@pytest.mark.parametrize(("price", "day", "join", "proven"), [
    ("p.close", "p.ts::date", "i.id = p.instrument_id", True),
    ("p.close", "DATE(p.ts)", "i.id = p.instrument_id AND p.close > 0", True),
    ("p.close", "p.ts", "i.id = p.instrument_id", True),
    ("p.close", "(p.ts AT TIME ZONE 'Asia/Ho_Chi_Minh')::date", "i.id = p.instrument_id", True),
    ("p.close * 1000", "p.ts::date", "i.id = p.instrument_id", False),
    ("p.close", "p.ts + interval '1 day'", "i.id = p.instrument_id", False),
    ("p.close", "(p.ts AT TIME ZONE 'UTC')::date", "i.id = p.instrument_id", False),
    ("p.close", "p.ts::date", "i.id = p.instrument_id OR p.close > 0", False),
])
def test_same_session_proof_requires_direct_columns_and_identity_join(price, day, join, proven):
    query = f"""SELECT i.ticker AS ma, {day} AS observed_day, {price} AS gia
              FROM instruments i JOIN price_bars p ON {join}"""
    result = prepare(query)
    expected = {
        "ticker": "ma", "day": "observed_day", "metric": "gia", "measure": "price_bars.close",
    }
    assert result.same_session_columns == (expected if proven else {})


@pytest.mark.parametrize(
    "predicate,expected",
    [
        ("close >= 20 AND volume < 400", [20.0, 30.0]),
        ("close = 10 OR volume = 300", [10.0, 30.0]),
        ("(close >= 20 AND volume < 400) OR close = 10", [10.0, 20.0, 30.0]),
    ],
)
def test_boolean_filters_are_syntax_not_unsafe_database_functions(predicate, expected):
    result = prepare(f"SELECT close FROM price_bars WHERE {predicate} ORDER BY ts")
    assert [row[0] for row in execute(result.executed_sql)] == expected


def test_boolean_filter_does_not_hide_unsafe_function():
    with pytest.raises(ValueError):
        prepare("SELECT close FROM price_bars WHERE close > 1 AND pg_sleep(10) IS NULL")


@pytest.mark.parametrize("sql,output,sources", [
    ("SELECT TO_CHAR(ts, 'YYYY-MM') AS month FROM price_bars", "month", {"price_bars.ts"}),
    ("SELECT CONCAT(ticker, ':', ticker) AS label FROM instruments", "label", {"instruments.ticker"}),
    ("SELECT SUBSTRING(ticker, 1, 2) AS prefix FROM instruments", "prefix", {"instruments.ticker"}),
    ("SELECT LENGTH(ticker) AS length FROM instruments", "length", {"instruments.ticker"}),
    ("SELECT BOOL_AND(close > 0) AS positive FROM price_bars", "positive", {"price_bars.close"}),
    ("SELECT BOOL_OR(close > 0) AS positive FROM price_bars", "positive", {"price_bars.close"}),
    ("SELECT STRING_AGG(ticker, ',') AS tickers FROM instruments", "tickers", {"instruments.ticker"}),
])
def test_public_market_formatting_and_summary_functions_retain_lineage(sql, output, sources):
    result = prepare(sql)
    assert set(result.column_lineage[output]) == sources
    assert result.referenced_tables


def test_allowed_string_function_does_not_hide_private_source_or_unsafe_nested_function():
    for sql in (
        "SELECT CONCAT(account_no, '') AS label FROM private_accounts",
        "SELECT CONCAT(ticker, pg_read_file('/etc/passwd')) AS label FROM instruments",
    ):
        with pytest.raises(ValueError):
            prepare(sql)


def test_repair_diagnostic_identifies_missing_cte_output_before_projection_expansion():
    with pytest.raises(ValueError, match="Unknown column: ticker") as error:
        prepare("WITH ids AS (SELECT id FROM instruments) SELECT ticker FROM ids")
    assert "raw_instruments" not in str(error.value)
    assert "permitted" not in str(error.value)


def test_model_window_return_formula_survives_scope_substitution():
    raw = """SELECT ts, (close / LAG(close) OVER (ORDER BY ts) - 1) * 100 AS pct
             FROM price_bars ORDER BY ts"""
    result = prepare(raw)
    rows = execute(result.executed_sql)
    assert [row[1] for row in rows] == [None, 100.0, 50.0]
    assert "price_bars.close" in result.column_lineage["pct"]
    assert "price_bars.ts" in result.column_lineage["pct"]


def test_join_and_nested_subquery_keep_original_aliases_and_filters():
    result = prepare("""SELECT i.ticker, p.close FROM instruments AS i
        JOIN (SELECT instrument_id, close FROM price_bars WHERE volume >= 200) AS p
        ON i.id = p.instrument_id ORDER BY p.close DESC""")
    assert execute(result.executed_sql) == [("AAA", 30.0), ("AAA", 20.0)]
    assert result.column_lineage["ticker"] == ("instruments.ticker",)
    assert result.column_lineage["close"] == ("price_bars.close",)


def _prepare_lateral(sql, *, allow_lateral=True):
    fundamentals = {"instrument_id": "TEXT", "as_of": "DATE", "pe": "DECIMAL", "pb": "DECIMAL"}
    return prepare_market_sql(
        sql, {**PROJECTIONS, "market_fundamentals": "SELECT * FROM raw_fundamentals"},
        schema={**SCHEMA, "market_fundamentals": fundamentals}, allow_lateral=allow_lateral,
    )


def test_lateral_lineage_traces_each_selected_value_not_the_outer_join_key():
    sql = """SELECT i.ticker, p.close, f.pe AS latest_pe, f.pb AS latest_pb
        FROM instruments i
        LEFT JOIN price_bars p ON p.instrument_id = i.id AND p.ts = (
          SELECT MAX(p2.ts) FROM price_bars p2 WHERE p2.instrument_id = i.id
        )
        LEFT JOIN LATERAL (
          SELECT mf.pe, mf.pb FROM market_fundamentals mf
          WHERE mf.instrument_id = i.id ORDER BY mf.as_of DESC LIMIT 1
        ) f ON TRUE
        WHERE i.ticker = 'AAA'"""
    result = _prepare_lateral(sql)
    assert result.column_lineage == {
        "ticker": ("instruments.ticker",), "close": ("price_bars.close",),
        "latest_pe": ("market_fundamentals.pe",), "latest_pb": ("market_fundamentals.pb",),
    }
    assert "mf.instrument_id = i.id" in result.qualified_sql
    assert "LEFT JOIN LATERAL" in result.executed_sql
    with pytest.raises(ValueError, match="forbidden operation"):
        _prepare_lateral(sql, allow_lateral=False)


def test_lateral_lineage_retains_an_outer_column_used_in_an_aliased_formula():
    result = _prepare_lateral("""WITH latest AS (
        SELECT f.latest_pe FROM instruments i LEFT JOIN LATERAL (
          SELECT mf.pe + LENGTH(i.ticker) FROM market_fundamentals mf
          WHERE mf.instrument_id = i.id ORDER BY mf.as_of DESC LIMIT 1
        ) f(latest_pe) ON TRUE
    ) SELECT latest_pe FROM latest""")
    assert result.column_lineage == {"latest_pe": ("instruments.ticker", "market_fundamentals.pe")}
    assert "f(latest_pe)" in result.executed_sql


def test_lateral_numeric_constant_cannot_inherit_the_outer_join_key_as_evidence():
    sql = """SELECT i.ticker, f.pe FROM instruments i LEFT JOIN LATERAL (
        SELECT 999 AS pe FROM market_fundamentals mf WHERE mf.instrument_id = i.id LIMIT 1
    ) f ON TRUE"""
    with pytest.raises(ValueError, match="Output 'pe' must derive"):
        _prepare_lateral(sql)


def test_chained_lateral_lineage_traces_the_previous_lateral_projection():
    result = _prepare_lateral("""SELECT i.ticker, second.adjusted_pe FROM instruments i
        LEFT JOIN LATERAL (
            SELECT mf.pe FROM market_fundamentals mf WHERE mf.instrument_id = i.id
            ORDER BY mf.as_of DESC LIMIT 1
        ) first ON TRUE
        LEFT JOIN LATERAL (SELECT first.pe + 1 AS adjusted_pe) second ON TRUE""")
    assert result.column_lineage == {
        "ticker": ("instruments.ticker",), "adjusted_pe": ("market_fundamentals.pe",),
    }


def test_lateral_row_count_only_traces_the_counted_relation():
    result = _prepare_lateral("""SELECT i.ticker, f.observations FROM instruments i
        LEFT JOIN LATERAL (
            SELECT COUNT(*) AS observations FROM market_fundamentals mf WHERE mf.instrument_id = i.id
        ) f ON TRUE""")
    assert result.column_lineage == {
        "ticker": ("instruments.ticker",), "observations": ("market_fundamentals.*",),
    }


def test_lateral_row_count_rejects_opaque_counted_relations():
    with pytest.raises(ValueError, match=r"could not trace counted rows.*LATERAL"):
        _prepare_lateral("""SELECT COUNT(*) AS observations FROM instruments i
            LEFT JOIN LATERAL (
                SELECT mf.pe FROM market_fundamentals mf WHERE mf.instrument_id = i.id LIMIT 1
            ) f ON TRUE""")


def test_lateral_does_not_expand_the_model_source_allowlist():
    with pytest.raises(ValueError, match="only supplied public Market projections"):
        _prepare_lateral("""SELECT i.ticker, f.pe FROM instruments i LEFT JOIN LATERAL (
            SELECT other.pe FROM relation_outside_public_catalog other WHERE other.instrument_id = i.id
        ) f ON TRUE""")


def test_trusted_physical_schema_is_injected_only_after_model_validation():
    result = prepare_market_sql(
        "SELECT close FROM price_bars",
        {
            "price_bars": (
                "SELECT close FROM actual_market_scope.price_bars WHERE revision_id = 'pinned'"
            )
        },
        schema=SCHEMA,
    )
    assert "actual_market_scope.price_bars" in result.executed_sql
    assert "revision_id = 'pinned'" in result.executed_sql
    assert result.referenced_tables == ("price_bars",)


def test_outer_limit_bounds_an_existing_large_model_limit_and_reports_extra_row():
    result = prepare("SELECT close FROM price_bars LIMIT 9999999", max_rows=1)
    assert len(execute(result.executed_sql)) == 2
    ast = sqlglot.parse_one(result.executed_sql, read="postgres")
    assert ast.args["limit"].expression.this == "2"


def test_count_star_has_explicit_relation_row_count_lineage():
    result = prepare("SELECT COUNT(*) AS observations FROM price_bars")
    assert execute(result.executed_sql) == [(3,)]
    assert result.column_lineage == {"observations": ("price_bars.*",)}


def test_literal_string_whitespace_and_comment_characters_are_data():
    result = prepare("SELECT 'two  spaces -- literal' AS label, close FROM price_bars")
    assert execute(result.executed_sql)[0] == ("two  spaces -- literal", 10.0)


def test_session_date_must_come_from_the_same_match_as_the_price():
    with pytest.raises(ValueError, match="Output 'session_date' must derive"):
        prepare("SELECT close, CAST('2025-01-02' AS DATE) AS session_date FROM price_bars")

    result = prepare("""
        WITH session AS (
            SELECT close, CAST(ts AS DATE) AS trading_date FROM price_bars
            WHERE CAST(ts AS DATE) = CAST('2025-01-02' AS DATE)
        )
        SELECT (SELECT close FROM session) AS price,
               (SELECT trading_date FROM session) AS session_date
    """)
    assert result.column_lineage == {
        "price": ("price_bars.close",),
        "session_date": ("price_bars.ts",),
    }


def test_default_catalog_schema_validates_real_columns_without_database_access():
    result = prepare_market_sql(
        "SELECT close FROM price_bars", {"price_bars": "SELECT * FROM trusted_bars"}
    )
    assert result.column_lineage == {"close": ("price_bars.close",)}


@pytest.mark.parametrize(
    "raw",
    [
        "SELECT close INTO copied_rows FROM price_bars",
        "SELECT close FROM price_bars FOR UPDATE",
        "SELECT close FROM price_bars FOR SHARE",
        "DELETE FROM price_bars",
        "WITH changed AS (DELETE FROM price_bars RETURNING close) SELECT close FROM changed",
        "SELECT close FROM price_bars; DROP TABLE users",
        "SELECT close FROM price_bars -- ignored guard",
        "SELECT /* hidden */ close FROM price_bars",
    ],
)
def test_mutations_locks_multiple_statements_and_comments_are_rejected(raw):
    with pytest.raises(ValueError):
        prepare(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "SELECT id FROM users",
        "SELECT close FROM public.price_bars",
        "SELECT oid FROM pg_catalog.pg_class",
        "SELECT p.close, (SELECT COUNT(*) FROM users u WHERE u.id = p.instrument_id) "
        "AS n FROM price_bars p",
        "SELECT close FROM (SELECT close FROM portfolio_snapshots) AS nested",
        "SELECT close FROM missing_cte",
    ],
)
def test_private_system_qualified_and_correlated_sources_cannot_bypass_scope(raw):
    with pytest.raises(ValueError):
        prepare(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "SELECT pg_sleep(2) AS wait, close FROM price_bars",
        "SELECT pg_read_file('/tmp/file') AS data, close FROM price_bars",
        "SELECT mystery_udf(close) AS value FROM price_bars",
        "SELECT CURRENT_USER AS identity, close FROM price_bars",
        "SELECT CURRENT_TIMESTAMP AS moment, close FROM price_bars",
        "SELECT * FROM generate_series(1, 1000000)",
        "SELECT close FROM price_bars WHERE id = :user_value",
        "SELECT close FROM price_bars WHERE id = $1",
    ],
)
def test_unsafe_functions_table_functions_and_user_placeholders_are_rejected(raw):
    with pytest.raises(ValueError):
        prepare(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "WITH price_bars AS (SELECT 42 AS close) SELECT close FROM price_bars",
        "WITH PRICE_BARS AS (SELECT 42 AS close) SELECT close FROM PRICE_BARS",
        "WITH _scope_custom AS (SELECT close FROM price_bars) SELECT close FROM _scope_custom",
        "SELECT close AS _scope_result FROM price_bars",
        "WITH RECURSIVE x AS (SELECT close FROM price_bars UNION ALL SELECT close FROM x) "
        "SELECT close FROM x",
    ],
)
def test_cte_shadowing_reserved_namespace_and_recursion_are_rejected(raw):
    with pytest.raises(ValueError):
        prepare(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "SELECT invented_metric FROM price_bars",
        "SELECT id FROM price_bars p JOIN instruments i ON p.instrument_id = i.id",
        "SELECT close AS value, volume AS value FROM price_bars",
        "SELECT close, close FROM price_bars",
        "SELECT 42 AS close FROM price_bars",
        "WITH fake AS (SELECT 42 AS close FROM price_bars) SELECT close FROM fake",
        "SELECT '42'::numeric AS close FROM price_bars",
        "SELECT 'made up' AS value FROM price_bars",
    ],
)
def test_unknown_ambiguous_duplicate_or_fabricated_outputs_are_rejected(raw):
    with pytest.raises(ValueError):
        prepare(raw)


@pytest.mark.parametrize("max_rows", [0, 1001, True])
def test_row_cap_must_be_a_bounded_integer(max_rows):
    with pytest.raises(ValueError):
        prepare("SELECT close FROM price_bars", max_rows=max_rows)


def test_sql_text_and_ast_depth_budgets_are_enforced():
    with pytest.raises(ValueError):
        prepare("SELECT '" + "x" * 33000 + "' AS value FROM price_bars")
    with pytest.raises(ValueError):
        prepare("SELECT " + "ABS(" * 90 + "close" + ")" * 90 + " AS value FROM price_bars")


def test_projection_mapping_cannot_expose_an_additional_table():
    with pytest.raises(ValueError):
        prepare_market_sql("SELECT id FROM users", {"users": "SELECT id FROM raw_users"})


@pytest.mark.parametrize(("join", "predicate", "expected"), [
    ("JOIN", "i.ticker = 'ABC' AND f.rsi14 > 10", ("ABC",)),
    ("JOIN", "i.ticker IN ('XYZ','ABC')", ("ABC", "XYZ")),
    ("LEFT JOIN", "i.ticker = 'ABC'", None),
    ("JOIN", "i.ticker = 'ABC' OR f.rsi14 > 10", None),
    ("JOIN", "i.ticker <> 'ABC'", None),
    ("JOIN", "f.rsi14 > 10", None),
])
def test_history_pushdown_requires_direct_ticker_constraint(join, predicate, expected):
    schema = dict(SCHEMA, market_features={"instrument_id": "TEXT", "rsi14": "DECIMAL"})
    projections = dict(PROJECTIONS, market_features="SELECT instrument_id, rsi14 FROM raw_features")
    calls = []

    def scoped(symbols):
        calls.append(symbols)
        return projections

    query = (f"SELECT f.rsi14 FROM instruments i {join} market_features f "
             f"ON i.id = f.instrument_id WHERE {predicate}")
    result = prepare_market_sql(query, projections, schema=schema, history_projection=scoped)
    assert calls == ([expected] if expected else [])
    assert result == prepare_market_sql(query, projections, schema=schema)


@pytest.mark.parametrize("expr", ["COUNT(id)", "COUNT(*)", "COUNT(volume)"])
def test_share_volume_is_not_a_row_count(expr):
    from app.contexts.query.infrastructure.market_query_execution import _check_traded_shares

    sql = prepare(f"SELECT {expr} AS n FROM price_bars WHERE volume > 0")
    with pytest.raises(ValueError, match="traded shares"):
        _check_traded_shares("Hôm qua có bao nhiêu cổ phiếu ABC được giao dịch?", sql)
    _check_traded_shares("Có bao nhiêu phiên có khối lượng giao dịch dương?", sql)


@pytest.mark.parametrize("expr", ["volume", "AVG(volume)", "SUM(volume)", "COUNT(id) AS n, AVG(volume)"])
def test_volume_aggregates_remain_valid(expr):
    from app.contexts.query.infrastructure.market_query_execution import _check_traded_shares

    _check_traded_shares("Khối lượng giao dịch trung bình?", prepare(
        f"SELECT {expr} AS v FROM price_bars"
    ))


def test_share_volume_and_traded_value_are_not_interchangeable():
    from app.contexts.query.infrastructure.market_query_execution import _check_traded_shares

    schema = {**SCHEMA, "price_bars": {**SCHEMA["price_bars"], "value": "DECIMAL"}}
    projections = {"price_bars": "SELECT value, volume FROM raw_bars"}
    value = prepare_market_sql("SELECT value FROM price_bars", projections, schema=schema)
    volume = prepare_market_sql("SELECT volume FROM price_bars", projections, schema=schema)
    _check_traded_shares("Giá trị giao dịch?", value)
    _check_traded_shares("Khối lượng giao dịch?", volume)
    with pytest.raises(ValueError, match="currency"):
        _check_traded_shares("Giá trị giao dịch?", volume)
    with pytest.raises(ValueError, match="monetary"):
        _check_traded_shares("Khối lượng giao dịch?", value)


def test_count_trades_not_price_bars_and_preserve_breadth():
    from app.contexts.query.infrastructure.market_query_execution import _check_traded_shares

    with pytest.raises(ValueError, match="individual executions"):
        _check_traded_shares("Có bao nhiêu giao dịch khớp lệnh?", prepare(
            "SELECT COUNT(id) AS n FROM price_bars"
        ))
    _check_traded_shares("Có bao nhiêu cổ phiếu được giao dịch trên sàn?", prepare(
        "SELECT COUNT(DISTINCT instrument_id) AS n FROM price_bars"
    ))


def test_share_count_cannot_be_hidden_behind_a_cte_alias():
    from app.contexts.query.infrastructure.market_query_execution import _check_traded_shares

    query = prepare(
        "WITH x AS (SELECT COUNT(volume) AS n FROM price_bars) SELECT n AS amount FROM x"
    )
    with pytest.raises(ValueError, match="traded shares"):
        _check_traded_shares("Khối lượng giao dịch?", query)
