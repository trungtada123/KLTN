"""C2 routes with corrected source-row temporal semantics and source catalog."""
from pathlib import Path
from finagent_pilot_context.api import create_app as create_context_app

VERSION = 'pilot-a-source-catalog-v4'
ROOT = Path(__file__).resolve().parents[2]


def create_app(engines, credentials, **options):
    from finagent_query_cashflow_semantics import AIQuestionInterpreterCashflowSemantics
    previous = options['interpreter']
    options['interpreter'] = AIQuestionInterpreterCashflowSemantics(previous.provider)
    app = create_context_app(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    prior = next(r.endpoint for r in app.routes if getattr(r, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [r for r in app.routes if getattr(r, 'path', None) not in paths]

    async def status():
        return (await prior()) | {'version': VERSION, 'source_grounded_query_semantics': True,
                                  'whole_table_catalog': True, 'canonical_primary_render': False}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
