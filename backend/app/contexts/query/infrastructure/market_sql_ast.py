"""Bound model SQL to server-owned Market projections without choosing its query.

The model retains its joins, formulas, filters, CTEs, windows and aggregation.
This boundary validates the model tree before inserting trusted projections;
physical source schemas and point-in-time predicates belong to those projections.
Database read-only transactions and execution timeouts remain the caller's duty.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
import re

import sqlglot
from app.contexts.market.application.data_catalog import PUBLIC_MODELS
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope, find_all_in_scope

MAX_SQL_BYTES = 32768
MAX_AST_NODES = 2000
MAX_AST_DEPTH = 64
MAX_JOINS = 12
MAX_CTES = 12
MAX_SUBQUERIES = 24
PUBLIC_TABLES = frozenset(PUBLIC_MODELS)
SAFE_FUNCTIONS = frozenset(
    {
        "ABS",
        "AVG",
        "CAST",
        "CEIL",
        "COALESCE",
        "CONCAT",
        "COUNT",
        "CORR",
        "COVAR_POP",
        "COVAR_SAMP",
        "DATE",
        "DATE_ADD",
        "DATE_DIFF",
        "DATE_SUB",
        "DENSE_RANK",
        "EXP",
        "EXTRACT",
        "FIRST_VALUE",
        "FLOOR",
        "GREATEST",
        "GROUP_CONCAT",
        "LAG",
        "LAST_VALUE",
        "LEAD",
        "LEAST",
        "LENGTH",
        "LN",
        "LOG",
        "LOGICAL_AND",
        "LOGICAL_OR",
        "LOWER",
        "MAX",
        "MIN",
        "NTH_VALUE",
        "NTILE",
        "NULLIF",
        "POWER",
        "PERCENTILE_CONT",
        "PERCENTILE_DISC",
        "RANK",
        "REGR_SLOPE",
        "REGR_INTERCEPT",
        "REGR_R2",
        "REGR_COUNT",
        "ROUND",
        "ROW_NUMBER",
        "SQRT",
        "STDDEV",
        "STDDEV_POP",
        "STDDEV_SAMP",
        "SUM",
        "SUBSTRING",
        "TIME_TO_STR",
        "TIMESTAMP_TRUNC",
        "TRIM",
        "TS_OR_DS_TO_DATE",
        "UPPER",
        "VARIANCE",
        "VAR_POP",
        "VAR_SAMP",
        "CASE",
        "IF",
    }
)


@dataclass(frozen=True, slots=True)
class PreparedMarketSql:
    raw_sql: str
    executed_sql: str
    referenced_tables: tuple[str, ...]
    output_columns: tuple[str, ...]
    column_lineage: dict[str, tuple[str, ...]]
    source_columns: tuple[str, ...]
    qualified_sql: str
    same_session_columns: dict[str, str]
    counted_outputs: tuple[str, ...] = ()


def _default_schema() -> dict[str, dict[str, str]]:
    return {
        name: {column.name: str(column.type) for column in model.__table__.columns}
        for name, model in PUBLIC_MODELS.items()
    }


def _parse_one(sql: str) -> exp.Expr:
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except (SqlglotError, RecursionError) as exc:
        raise ValueError("Market SQL could not be parsed") from exc
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise ValueError("Market SQL must contain one read-only query")
    return statements[0]


def _validate_tree(query: exp.Expr, *, allow_cross_join: bool = False, allow_lateral: bool = False) -> None:
    counts = {"nodes": 0, "joins": 0, "ctes": 0, "subqueries": 0}
    stack = [(query, 0)]
    forbidden = tuple(
        getattr(exp, name)
        for name in (
            "Insert",
            "Update",
            "Delete",
            "Create",
            "Drop",
            "Alter",
            "Merge",
            "TruncateTable",
            "Command",
            "Copy",
            "Into",
            "Lock",
            "Transaction",
            "Commit",
            "Rollback",
            "Grant",
            "Revoke",
            "Execute",
            "Set",
            "Use",
            "Pragma",
            "Attach",
            "Detach",
            "Analyze",
            "Vacuum",
            "Parameter",
            "Placeholder",
            "SessionParameter",
            "TableSample",
            "Lateral",
            "Values",
        )
        if hasattr(exp, name)
    )
    unsupported_select_args = (
        "kind",
        "hint",
        "into",
        "operation_modifiers",
        "exclude",
        "match",
        "laterals",
        "connect",
        "pivots",
        "prewhere",
        "distribute",
        "sort",
        "cluster",
        "locks",
        "sample",
        "settings",
        "format",
        "options",
        "for_",
    )
    while stack:
        node, depth = stack.pop()
        counts["nodes"] += 1
        if counts["nodes"] > MAX_AST_NODES or depth > MAX_AST_DEPTH:
            raise ValueError("Market SQL exceeds its AST budget")
        if node.comments:
            raise ValueError("Model SQL comments are not allowed")
        if isinstance(node, forbidden) and not (allow_lateral and isinstance(node, exp.Lateral)):
            raise ValueError("Market SQL contains a forbidden operation")
        if isinstance(node, exp.Identifier) and node.name.casefold().startswith("_scope_"):
            raise ValueError("Model SQL cannot reference the reserved scope namespace")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise ValueError("Recursive model CTEs are not allowed")
        if isinstance(node, exp.CTE):
            counts["ctes"] += 1
            if node.alias in PUBLIC_TABLES:
                raise ValueError("Model CTEs cannot shadow public Market relations")
        if isinstance(node, exp.Subquery):
            counts["subqueries"] += 1
        if isinstance(node, exp.Join):
            counts["joins"] += 1
            cross = node.args.get("kind") == "CROSS"
            if node.args.get("method") == "NATURAL" or (cross and not allow_cross_join):
                raise ValueError("Natural and Cartesian joins are not supported")
            if not cross and not node.args.get("on") and not node.args.get("using"):
                raise ValueError("Model joins need an explicit join condition")
        if isinstance(node, exp.Select) and any(
            node.args.get(key) for key in unsupported_select_args
        ):
            raise ValueError("Market SQL contains an unsupported SELECT modifier")
        if isinstance(node, exp.Table):
            if node.db or node.catalog or not isinstance(node.this, exp.Identifier):
                raise ValueError("Model SQL cannot name physical schemas or table functions")
            if any(node.args.get(key) for key in ("pivots", "version", "when")):
                raise ValueError("Model SQL contains an unsupported relation modifier")
        if isinstance(node, exp.Column) and (node.db or node.catalog):
            raise ValueError("Model columns cannot name physical schemas")
        # SQLGlot models boolean AND/OR as Func nodes. They remain ordinary
        # validated boolean syntax; treating them as database function calls
        # wrongly rejects every useful multi-condition source filter.
        if isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or)):
            if isinstance(node, exp.Anonymous) or node.sql_name() not in SAFE_FUNCTIONS:
                raise ValueError("Market SQL contains an unsupported function")
        if isinstance(node, exp.DataType) and node.args.get("kind"):
            raise ValueError("User-defined SQL types are not supported")
        stack.extend((child, depth + 1) for child in node.iter_expressions())
    if any(
        counts[key] > maximum
        for key, maximum in (
            ("joins", MAX_JOINS),
            ("ctes", MAX_CTES),
            ("subqueries", MAX_SUBQUERIES),
        )
    ):
        raise ValueError("Market SQL exceeds its query-shape budget")


def _relations(query: exp.Expr, allowed: set[str]) -> set[str]:
    scope = build_scope(query)
    if scope is None:
        raise ValueError("Market SQL needs a readable query scope")
    referenced = set()
    for current in scope.traverse():
        for source in current.sources.values():
            if isinstance(source, exp.Table):
                if source.name not in allowed:
                    raise ValueError("Model SQL may read only supplied public Market projections")
                referenced.add(source.name)
    if not referenced:
        raise ValueError("Market SQL needs a public Market source")
    return referenced


def _lateral_lineage_scope(query: exp.Expr) -> tuple[exp.Expr, Scope]:
    """Give lineage the selected value of a LATERAL subquery, not its filters."""
    query = query.copy()
    for lateral in query.find_all(exp.Lateral):
        subquery = lateral.this
        if not isinstance(subquery, exp.Subquery) or not isinstance(subquery.this, exp.Query):
            raise ValueError("Market SQL LATERAL requires a readable SELECT subquery")
        alias = lateral.args.get("alias")
        if alias is None or not alias.columns:
            continue
        selected = list(subquery.this.selects)
        if len(alias.columns) > len(selected):
            raise ValueError("Market SQL LATERAL aliases must match selected columns")
        for item, name in zip(selected, alias.columns):
            item.replace(exp.Alias(this=item.unalias().copy(), alias=name.copy()))
        names = subquery.this.named_selects
        if len(names) != len(set(names)):
            raise ValueError("Market SQL LATERAL needs unique selected column names")

    root = build_scope(query)
    if root is None:
        raise ValueError("Market SQL needs a readable query scope")
    scopes = list(root.traverse())
    lateral_inputs = {}
    for scope in scopes:
        if isinstance(scope.expression, exp.Lateral):
            if len(scope.subquery_scopes) != 1:
                raise ValueError("Market SQL could not trace its LATERAL subquery")
            child = scope.subquery_scopes[0]
            if child.expression is not scope.expression.this.this:
                raise ValueError("Market SQL could not trace its LATERAL subquery")
            lateral_inputs[scope] = child
    # SQLGlot models LATERAL as a UDTF. Its wrapper has no SELECT project
    # list, so tracing through it can substitute an outer join key for a value.
    for scope in scopes:
        for name, source in scope.sources.items():
            if isinstance(source, Scope) and source in lateral_inputs:
                scope.sources[name] = lateral_inputs[source]
    for lateral, child in lateral_inputs.items():
        for scope in child.traverse():
            for table in {column.table for column in scope.external_columns if column.table}:
                ancestor = scope.parent
                while ancestor is not None and ancestor is not lateral:
                    if table in ancestor.selected_sources:
                        scope.sources[table] = ancestor.sources[table]
                        break
                    ancestor = ancestor.parent
                else:
                    # The wrapper sees only aliases preceding this lateral join.
                    if table in lateral.sources:
                        scope.sources[table] = lateral.sources[table]
    return query, root


def _output_lineage(query: exp.Expr, schema: Mapping[str, Any], referenced: set[str]):
    outputs = [selected.alias_or_name for selected in query.selects]
    if not outputs or any(not name for name in outputs) or len(outputs) != len(set(outputs)):
        raise ValueError("Market SQL needs unique named output columns")
    has_lateral = query.find(exp.Lateral) is not None
    query, scope = _lateral_lineage_scope(query) if has_lateral else (query, build_scope(query))
    graph = lineage(None, query, schema=dict(schema), dialect="postgres", scope=scope)
    columns: dict[str, tuple[str, ...]] = {}
    counted_outputs = []
    for output, root in graph.items():
        sources = set()
        row_count = False
        for node in root.walk():
            # Follow projected aliases through CTEs. COUNT(volume) has the same
            # source as SUM(volume), but it measures rows rather than shares.
            expression = node.expression.unalias()
            while isinstance(expression, (exp.Cast, exp.Paren)):
                expression = expression.this
            if isinstance(expression, exp.Count) and output not in counted_outputs:
                counted_outputs.append(output)
            if has_lateral and isinstance(node.expression, exp.Placeholder):
                raise ValueError(f"Market SQL could not trace a source for output {output[:64]!r}")
            if isinstance(node.expression, exp.Table):
                column = node.name.rsplit(".", 1)[-1].strip('"')
                sources.add(f"{node.expression.name}.{column}")
            counts = (
                find_all_in_scope(node.expression, exp.Count)
                if has_lateral else node.expression.find_all(exp.Count)
            )
            counts_rows = any(
                isinstance(count.this, exp.Star)
                or (isinstance(count.this, exp.Literal) and count.this.this == "1")
                for count in counts
            )
            if counts_rows and has_lateral:
                source = node.source
                from_clause = source.args.get("from_") if isinstance(source, exp.Select) else None
                relation = from_clause.this if from_clause is not None else None
                if not isinstance(relation, exp.Table) or relation.name not in referenced or source.args.get("joins"):
                    raise ValueError(
                        f"Market SQL could not trace counted rows for output {output[:64]!r} with LATERAL. "
                        "Use COUNT on a public source column."
                    )
                sources.add(f"{relation.name}.*")
            row_count |= counts_rows
        if not sources and row_count:
            sources.update(f"{table}.*" for table in referenced)
        if not sources:
            expression = root.expression.unalias()
            if not isinstance(expression, exp.Literal) or not expression.is_string:
                raise ValueError(
                    f"Output {output[:64]!r} must derive its value from a public source column. "
                    "Use requested dates as filters and select the actual trading date from the matching row."
                )
        columns[output] = tuple(sorted(sources))
    if not any(columns.values()):
        raise ValueError("Selected outputs need source-column lineage")
    return tuple(outputs), columns, tuple(counted_outputs)


def _same_session_columns(query: exp.Expr) -> dict[str, str]:
    """Recognize source columns that identify a single daily bar per output row."""
    if not isinstance(query, exp.Select) or query.args.get("with_"):
        return {}
    source = query.args.get("from_")
    joins = query.args.get("joins") or []
    if source is None or len(joins) != 1:
        return {}
    join = joins[0]
    relations = [source.this, join.this]
    if not all(isinstance(table, exp.Table) for table in relations):
        return {}
    aliases = {table.name: table.alias_or_name for table in relations}
    if (aliases.keys() != {"instruments", "price_bars"}
            or join.side or join.kind not in ("", "INNER")):
        return {}
    instruments, bars = aliases["instruments"], aliases["price_bars"]
    on = join.args.get("on")
    conditions = on.flatten() if isinstance(on, exp.And) else (on,)
    identity = {(instruments, "id"), (bars, "instrument_id")}
    for condition in conditions:
        if not isinstance(condition, exp.EQ):
            continue
        operands = (condition.this, condition.expression)
        if (all(isinstance(operand, exp.Column) for operand in operands)
                and {(operand.table, operand.name) for operand in operands} == identity):
            break
    else:
        return {}

    roles = {
        (instruments, "ticker"): "ticker",
        (instruments, "currency"): "currency",
        (bars, "ts"): "day",
        (bars, "adjustment_type"): "adjustment",
        (bars, "timeframe"): "timeframe",
    }
    columns = {}
    for selected in query.selects:
        column = selected.unalias().unnest()
        is_date_cast = isinstance(column, exp.Cast) and column.to.this == exp.DataType.Type.DATE
        is_date_function = (isinstance(column, exp.Date) and not column.expressions
                            and not column.args.get("zone"))
        if is_date_cast or is_date_function:
            column = column.this.unnest()
            if isinstance(column, exp.AtTimeZone):
                zone = column.args.get("zone")
                if not isinstance(zone, exp.Literal) or zone.this != "Asia/Ho_Chi_Minh":
                    continue
                column = column.this.unnest()
            if not isinstance(column, exp.Column) or (column.table, column.name) != (bars, "ts"):
                continue
        if not isinstance(column, exp.Column):
            continue
        role = roles.get((column.table, column.name))
        if column.table == bars and column.name in {"open", "high", "low", "close"}:
            role = "metric"
            columns["measure"] = f"price_bars.{column.name}"
        if role is not None:
            if role in columns:
                return {}
            columns[role] = selected.alias_or_name
    return columns if {"ticker", "day", "metric"} <= columns.keys() else {}


def _history_tickers(query: exp.Expression) -> tuple[str, ...]:
    """Only narrow a direct inner join whose WHERE already requires these tickers."""
    if not isinstance(query, exp.Select) or len(list(query.find_all(exp.Select))) != 1:
        return ()
    joins = query.args.get("joins") or []
    source = query.args.get("from_")
    where = query.args.get("where")
    if len(joins) != 1 or not source or not where:
        return ()
    join = joins[0]
    if join.side or join.kind not in ("", "INNER") or not join.args.get("on"):
        return ()
    tables = (source.this, join.this)
    if not all(isinstance(t, exp.Table) and not t.alias_column_names for t in tables):
        return ()
    names = {t.name: t.alias_or_name for t in tables}
    if set(names) not in ({"instruments", "market_features"}, {"instruments", "price_bars"}):
        return ()
    inst = names.pop("instruments")
    history = next(iter(names.values()))
    def terms(node):
        return node.flatten() if isinstance(node, exp.And) else (node,)

    if not any(
        isinstance(term, exp.EQ) and isinstance(term.left, exp.Column)
        and isinstance(term.right, exp.Column)
        and {(c.table, c.name) for c in (term.left, term.right)}
        == {(inst, "id"), (history, "instrument_id")}
        for term in terms(join.args["on"])
    ):
        return ()
    for term in terms(where.this):
        if isinstance(term, exp.EQ):
            column, values = term.left, [term.right]
        elif isinstance(term, exp.In) and not term.args.get("query"):
            column, values = term.this, term.expressions
        else:
            continue
        if (isinstance(column, exp.Column) and (column.table, column.name) == (inst, "ticker")
                and values and all(isinstance(v, exp.Literal) and v.is_string
                                   and re.fullmatch(r"[A-Z0-9]{1,16}", v.this) for v in values)):
            return tuple(sorted({v.this for v in values}))
    return ()


def prepare_market_sql(
    sql: str,
    projections: Mapping[str, str],
    *,
    max_rows: int = 100,
    schema: Mapping[str, Any] | None = None,
    allow_cross_join: bool = False,
    allow_lateral: bool = False,
    history_projection: Callable[[tuple[str, ...]], Mapping[str, str]] | None = None,
) -> PreparedMarketSql:
    """Validate actual model SQL and substitute trusted scoped relation queries.

    ``projections`` contains server-owned SELECT strings, not model input.
    ``schema`` follows sqlglot's table -> column -> SQL type mapping. Returned
    lineage describes model expressions before projection substitution; it is
    column provenance, not a claim of exact per-row aggregate evidence.
    """
    if not isinstance(sql, str) or not sql.strip() or len(sql.encode("utf-8")) > MAX_SQL_BYTES:
        raise ValueError("Market SQL exceeds its text budget or is empty")
    if type(max_rows) is not int or not 1 <= max_rows <= 1000:
        raise ValueError("max_rows must be between 1 and 1000")
    allowed = set(projections)
    if not allowed or not allowed <= PUBLIC_TABLES:
        raise ValueError("Only public Market projection names are allowed")
    query = normalize_identifiers(_parse_one(sql), dialect="postgres")
    _validate_tree(query, allow_cross_join=allow_cross_join, allow_lateral=allow_lateral)
    referenced = _relations(query, allowed)
    physical_schema = dict(schema) if schema is not None else _default_schema()
    try:
        qualified = qualify(
            query.copy(),
            dialect="postgres",
            schema=physical_schema,
            identify=False,
            quote_identifiers=False,
            allow_partial_qualification=False,
            validate_qualify_columns=True,
        )
        output_columns, column_lineage, counted_outputs = _output_lineage(
            qualified, physical_schema, referenced,
        )
    except (SqlglotError, RecursionError) as exc:
        message = "Market SQL has invalid or ambiguous columns"
        # Qualification runs on the model tree and public dictionary BEFORE
        # trusted physical projections are inserted. Give repair the relevant
        # public/model identifier, never database driver text or expanded SQL.
        diagnostic = str(exc)
        if re.fullmatch(r"(?:Unknown|Ambiguous) column: [\w.\"]{1,128}", diagnostic):
            message += ": " + diagnostic
        elif missing := re.fullmatch(
            r"Column '([\w.\"]{1,128})' could not be resolved(?:\. Line: \d+, Col: \d+)?", diagnostic
        ):
            message += ": Unknown column: " + missing.group(1)
        raise ValueError(message) from exc
    qualified_sql = qualified.sql(dialect="postgres")
    if history_projection and (tickers := _history_tickers(qualified)):
        projections = history_projection(tickers)
    trusted = {}
    for name in referenced:
        projection = projections[name]
        if not isinstance(projection, str):
            raise ValueError("Server projections must be SQL query strings")
        trusted[name] = _parse_one(projection)
    rewritten = qualified.copy()
    # Snapshot the original relation nodes: injected trusted physical relations
    # must never be walked again as if they were model-provided references.
    for table in list(rewritten.find_all(exp.Table)):
        if table.name in trusted:
            alias = table.args.get("alias")
            table.replace(
                exp.Subquery(
                    this=trusted[table.name].copy(),
                    alias=alias.copy()
                    if alias
                    else exp.TableAlias(this=exp.to_identifier(table.name)),
                )
            )
    bounded = exp.select("*").from_(rewritten.subquery("_scope_result")).limit(max_rows + 1)
    executed_sql = bounded.sql(dialect="postgres")
    if len(executed_sql.encode("utf-8")) > 524288:
        raise ValueError("Expanded Market SQL exceeds its text budget")
    return PreparedMarketSql(
        raw_sql=sql,
        executed_sql=executed_sql,
        referenced_tables=tuple(sorted(referenced)),
        output_columns=output_columns,
        column_lineage=column_lineage,
        source_columns=tuple(
            sorted({column for columns in column_lineage.values() for column in columns})
        ),
        qualified_sql=qualified_sql,
        counted_outputs=counted_outputs,
        same_session_columns=_same_session_columns(qualified),
    )
