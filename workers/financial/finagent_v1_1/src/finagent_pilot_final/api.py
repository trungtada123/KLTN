"""Experimental pilot preserves the bound question, PDF and review routes."""
from pathlib import Path
from finagent_pilot_context.api import create_app as create_context_app

ROOT = Path(__file__).resolve().parents[2]
VERSION = 'pilot-final-v1-reviewed'


def create_app(engines, credentials, **options):
    app = create_context_app(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    prior = next(route.endpoint for route in app.routes
                 if getattr(route, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [route for route in app.routes
                           if getattr(route, 'path', None) not in paths]

    async def status():
        return (await prior()) | {'version': VERSION, 'experimental_internal_pilot': True,
            'human_review_required': True, 'automatic_release_authorized': False,
            'primary_source_scope_v2': True, 'finite_input_citation_schema': True,
            'bounded_sourced_task_completion': True, 'production_verified': False}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
