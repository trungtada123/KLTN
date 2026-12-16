"""Reuse V10 route semantics with the confirmed-source context bridge."""
from pathlib import Path

from finagent_pilot_sourceaware.api import create_app as create_scoped_routes


VERSION = 'pilot-a-statement-isolated-v1'
ROOT = Path(__file__).resolve().parents[2]
_STATUS = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}


def create_app(engines, credentials, **options):
    # The sourceaware route implementation differs from V10 by the answer
    # ContextVar bridge and its static/status names. Its interpreter is a
    # dependency supplied by the caller, not the V11 interpreter.
    options.setdefault('static_root', ROOT / 'static/pilot_a_v10')
    app = create_scoped_routes(engines, credentials, **options)
    status = next(route.endpoint for route in app.routes if getattr(route, 'path', None) == '/v1/query/status')
    asset_path = '/assets/pilot_a_v11/{name:path}'
    assets = next(route.endpoint for route in app.routes if getattr(route, 'path', None) == asset_path)
    app.router.routes[:] = [route for route in app.routes
                            if getattr(route, 'path', None) not in _STATUS | {asset_path}]
    app.add_api_route('/assets/pilot_a_v10/{name:path}', assets, methods=['GET'], include_in_schema=False)

    async def isolated_status():
        return (await status()) | {'version': VERSION, 'retrieval_modified': True,
                                   'experiment_only': True}

    for path in sorted(_STATUS):
        app.add_api_route(path, isolated_status, methods=['GET'])
    return app
