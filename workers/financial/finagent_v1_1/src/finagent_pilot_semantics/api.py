"""Keep C2 routes and source handling; change the interpreter dependency only."""
from finagent_pilot_context.api import create_app as create_context_app

VERSION = 'pilot-a-statement-context-query-v3'


def create_app(engines, credentials, **options):
    from finagent_query_source_semantics import AIQuestionInterpreterConfirm
    previous = options['interpreter']
    options['interpreter'] = AIQuestionInterpreterConfirm(previous.provider)
    app = create_context_app(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    prior = next(r.endpoint for r in app.routes if getattr(r, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [r for r in app.routes if getattr(r, 'path', None) not in paths]

    async def status():
        return (await prior()) | {'version': VERSION, 'source_grounded_query_semantics': True}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
