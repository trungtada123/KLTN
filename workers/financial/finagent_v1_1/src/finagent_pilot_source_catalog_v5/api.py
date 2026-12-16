"""C4 source-aware dialogue routes, with a distinct frozen C5 identity."""
from pathlib import Path
from finagent_pilot_source_catalog.api import create_app as create_c4

VERSION = 'pilot-a-source-catalog-v5'
ROOT = Path(__file__).resolve().parents[2]


def create_app(engines, credentials, **options):
    app = create_c4(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    prior = next(route.endpoint for route in app.routes
                 if getattr(route, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [route for route in app.routes
                           if getattr(route, 'path', None) not in paths]

    async def status():
        return (await prior()) | {'version': VERSION,
            'scoped_statement_label_catalog': True, 'finite_input_citation_schema': True,
            'canonical_primary_render': False}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
