"""Explicit single-ticker daily prices from the versioned SSI files."""

import re
from zoneinfo import ZoneInfo

from app.contexts.market.application.price_request import fold_price_text, parse_price_request
from app.contexts.query.application.query_plan import QueryPlan, QueryTask
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

RAW = re.compile(
    r"\b(?:goc|nguyen ban|thuc te|(?:chua|khong|truoc khi|truoc) dieu chinh|unadjusted|raw)\b"
)
ADJ = re.compile(r"\b(?:(?:da |sau khi |sau )?dieu chinh|adjusted)\b")
METRICS = {"mo cua": "open", "cao nhat": "high", "thap nhat": "low", "dong cua": "close"}
LABELS = {"open": "mở cửa", "high": "cao nhất", "low": "thấp nhất", "close": "đóng cửa"}
BASIS = {"unadjusted": ("raw", "gốc"), "adjusted": ("adjusted", "đã điều chỉnh")}


def price_plan(request, context, service):
    q = request.question
    if (
        len(q) > 400
        or request.dataset_snapshot_id
        or request.context.as_of
        or request.context.document_id
        or request.context.portfolio_id
        or request.context.period
        or request.options.portfolio_account
        or request.options.force_refresh
        or request.options.plan_followup
        or request.options.financial_followup
        or getattr(service, "pinned_scope", None) is not None
    ):
        return None
    words = fold_price_text(q)
    # Protect a ticker such as VND or HAY from the filler-word grammar.
    known = {
        e["ticker"]
        for e in context["entities"]
        if e.get("ticker") and "market" in e.get("services", ())
    }
    explicit = [token for token in re.findall(r"\b[A-Z][A-Z0-9]{2,9}\b", q) if token in known]
    if len(set(explicit)) > 1:
        return None
    if explicit:
        words = re.sub(r"\b" + re.escape(explicit[0].lower()) + r"\b", "@ticker@", words, count=1)
    words = re.sub(
        r"\b(?:truoc va sau|truoc/sau) (?:khi )?dieu chinh\b", "goc va dieu chinh", words
    )
    raw = bool(RAW.search(words))
    words = RAW.sub(" ", words)
    adjusted = bool(ADJ.search(words))
    both = bool(re.search(r"\bca (?:hai|2) (?:loai |muc )?gia\b", words))
    if not (raw or adjusted or both):
        return None
    cue = parse_price_request(q)
    if (
        cue.wants_today
        or cue.invalid_date
        or cue.is_date_range
        or cue.wants_intraday
        or cue.force_refresh
    ):
        return None
    if not re.search(r"\b(?:gia|dong cua|mo cua|cao nhat|thap nhat|price|close)\b", words):
        return None
    words = ADJ.sub(" ", words)
    words = re.sub(r"\b(?:gia giao dich|gia thuc hien)\b", "gia", words)
    for token in cue.date_tokens:
        words = words.replace(token, " ")
    # Only a complete, bounded price question may bypass the mixed planner.
    metrics = [v for k, v in METRICS.items() if k in words]
    if len(metrics) > 1:
        return None
    metric = metrics[0] if metrics else "close"
    words = re.sub(
        r"\b(?:dong cua|mo cua|cao nhat|thap nhat|cho biet|co phieu|bao nhieu|"
        r"moi nhat|gan nhat|so sanh|doi chieu|ca hai|ca 2|lan luot|"
        r"cho|minh|toi|xin|hoi|xem|biet|hay|gia|cua|ma|tuong ung|"
        r"du lieu|cho xem|xuat|kem|nguon|tren|vao|ngay|phien|la|va|"
        r"tai|o|muc|loai|voi|nhe|giup|duoc|khong|vnd|dong|price|close|and|on)\b",
        " ",
        words,
    )
    words = re.sub(r"[,():/]", " ", words)
    ticker = words.strip(" .,?!:()").upper()
    if explicit and ticker == "@TICKER@":
        ticker = explicit[0]
    if not re.fullmatch(r"[A-Z][A-Z0-9]{2,9}", ticker):
        return None
    if request.context.ticker and ticker != request.context.ticker.upper():
        return None
    matches = [
        e
        for e in context["entities"]
        if e.get("ticker") == ticker and "market" in e.get("services", ())
    ]
    if len(matches) != 1:
        return None
    basis = "both" if both or (raw and adjusted) else "unadjusted" if raw else "adjusted"
    day = cue.requested_date
    task = QueryTask(
        task_id="ssi_daily_" + basis,
        service="market",
        operation="quote",
        interpreted_question=q,
        entities=[{"ticker": ticker, "entity_id": matches[0]["id"], "mention": ticker}],
        metrics=["price_bars." + metric],
        quote_kind="daily_close" if metric == "close" else "unspecified",
        parameters={"adjustment": basis if basis != "both" else "unspecified"},
        time_scope={"kind": "date", "date": day} if day else {"kind": "latest_available"},
    )
    return QueryPlan(original_question=q, action="execute", tasks=[task])


def _unavailable():
    return {
        "status": "unavailable",
        "reason": "ssi_parquet_unavailable",
        "answer": "Chưa đọc được kho giá SSI Parquet. Vui lòng thử lại sau.",
    }


def external_engine(dsn):
    url = make_url(dsn.get_secret_value())
    if url.drivername not in {"postgresql", "postgresql+psycopg"} or not url.database:
        raise ValueError("Invalid SSI database")
    return create_engine(
        url.set(drivername="postgresql+psycopg"),
        poolclass=NullPool,
        connect_args={
            "connect_timeout": 4,
            "options": "-c default_transaction_read_only=on -c statement_timeout=5000",
        },
    )


def read_external_quote(dsn, task, clock, format_price):
    """Read the dedicated SSI database without sharing the conversation session."""
    try:
        engine = external_engine(dsn)
        try:
            with Session(engine) as session:
                return read_quote(session, task, clock, format_price)
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError):
        # A separate source must never silently fall back to a different database.
        return _unavailable()


def read_quote(db, task, clock, format_price):
    ticker = task.entities[0].ticker
    day = task.time_scope.date
    basis = task.task_id.removeprefix("ssi_daily_")
    metric = task.metrics[0].split(".")[-1]
    cutoff = clock.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    query = text("""
        SELECT d.*, f.loaded_at
        FROM market_ssi.ssi_daily_latest d
        JOIN market_ssi.ssi_files f USING(sha256,ticker)
        WHERE d.ticker=:ticker AND f.loaded_at<=:clock AND d.session_date<=:cutoff
          AND d.session_date=coalesce(CAST(:day AS date),d.session_date)
        ORDER BY d.session_date DESC LIMIT 1
    """)
    try:
        with db.begin_nested():
            row = (
                db.execute(query, {"ticker": ticker, "day": day, "cutoff": cutoff, "clock": clock})
                .mappings()
                .first()
            )
    except SQLAlchemyError:
        return _unavailable()
    if not row:
        period = f" ngày {day:%d/%m/%Y}" if day else ""
        return {
            "status": "source_limited",
            "reason": "ssi_parquet_missing_session",
            "source_status": "insufficient",
            "answer": f"Kho SSI Parquet chưa có dữ liệu {ticker}{period} cho loại giá này.",
        }
    snapshot = "ssi-parquet-" + row["sha256"]
    claims = []
    lines = [f"**{ticker} · phiên {row['session_date']:%d/%m/%Y}**"]
    for key in BASIS if basis == "both" else [basis]:
        suffix, label = BASIS[key]
        column = metric + "_" + suffix
        amount = row[column]
        statement = f"Giá {LABELS[metric]} {label}: **{format_price(amount)} đồng/cổ phiếu**."
        lines.append(statement)
        claims.append(
            dict(
                id=task.task_id + "_" + key,
                ticker=ticker,
                metric=column,
                statement=statement,
                value=str(amount),
                unit="VND",
                adjustment_type=key,
                source="SSI FCData V3 Parquet",
                session_date=row["session_date"].isoformat(),
                available_at=row["loaded_at"].isoformat(),
                dataset_snapshot_id=snapshot,
            )
        )
    lines.append("Nguồn: SSI FCData V3 · Parquet ngày (1D).")
    return {
        "status": "complete",
        "answer": "\n\n".join(lines),
        "claims": claims,
        "dataset_snapshot_id": snapshot,
        "source_update": {"mode": "stored", "attempted": False},
    }
