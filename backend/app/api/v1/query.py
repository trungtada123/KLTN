from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.contexts.query.application.service import QueryService

router = APIRouter(prefix="/query", tags=["query"])
service = QueryService()


class QueryContext(BaseModel):
    ticker: str | None = Field(default=None, min_length=1, max_length=16)
    period: str | None = None
    as_of: datetime | None = None
    portfolio_id: str | None = None


class QueryOptions(BaseModel):
    include_trace: bool = True
    top_k: int = Field(default=8, ge=1, le=50)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    context: QueryContext = Field(default_factory=QueryContext)
    dataset_snapshot_id: str | None = None
    options: QueryOptions = Field(default_factory=QueryOptions)
    channel: str = Field(default="web", pattern="^(web|telegram)$")


class QueryResponse(BaseModel):
    trace_id: str
    status: str
    answer: str
    claims: list[dict[str, object]]
    warnings: list[str]
    dataset_snapshot_id: str


@router.post("", response_model=QueryResponse)
def query(request: QueryRequest) -> QueryResponse:
    return QueryResponse.model_validate(service.answer(request))
