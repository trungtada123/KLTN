"""Reviewed internal pilot with the existing V10 interface and auth routes."""
from finagent_pilot_final.api import create_app as create_previous_app

VERSION = 'pilot-source-input-repair-v1'


def create_app(engines, credentials, **options):
    app = create_previous_app(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    previous = next(route.endpoint for route in app.routes if getattr(route, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [route for route in app.routes if getattr(route, 'path', None) not in paths]

    async def status():
        return (await previous()) | {'version': VERSION, 'source_owned_table_fragment_recovery': True,
            'separately_proven_explicit_required_source_context': True,
            'explicit_user_requirement_retention': True, 'experimental_internal_pilot': True,
            'human_review_required': True, 'automatic_release_authorized': False,
            'production_verified': False}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
