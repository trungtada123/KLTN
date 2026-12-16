"""Same bound dialogue/source routes with an explicit answer-seam identity."""
from pathlib import Path
from finagent_pilot_source_catalog_v5.api import create_app as create_c5

VERSION = 'pilot-a-source-scope-v2'
ROOT = Path(__file__).resolve().parents[2]


def create_app(engines, credentials, **options):
    app = create_c5(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    prior = next(route.endpoint for route in app.routes
                 if getattr(route, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [route for route in app.routes
                           if getattr(route, 'path', None) not in paths]

    async def status():
        return (await prior()) | {'version': VERSION, 'primary_source_scope_v2': True,
            'generation_pipeline': 'source_catalog_v5',
            'source_owned_primary_projection': True}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
