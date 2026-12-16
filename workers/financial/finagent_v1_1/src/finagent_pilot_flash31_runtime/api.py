"""Existing API/auth/UI with isolated, truthful model metadata and journals."""
from types import CodeType, FunctionType

from finagent_pilot_sourceaware import api as sourceaware
from finagent_pilot_context import api as context
from finagent_pilot_final import api as final
from finagent_pilot_input_repair import api as repair

from .model import MODEL_ID

VERSION = 'pilot-source-input-repair-flash31-v1'
_OLD_MODEL = 'gemini-3.5-flash-lite'


def _model_constants(code):
    """Also bind nested route/emit closures; do not rewrite arbitrary output."""
    return code.replace(co_consts=tuple(
        _model_constants(item) if isinstance(item, CodeType) else
        MODEL_ID if item == _OLD_MODEL else item
        for item in code.co_consts))


def _bind(function, **overrides):
    result = FunctionType(_model_constants(function.__code__),
        {**function.__globals__, **overrides}, function.__name__,
        function.__defaults__, function.__closure__)
    result.__kwdefaults__ = function.__kwdefaults__
    return result


_source_app = _bind(sourceaware.create_app)
_context_app = _bind(context.create_app, create_scoped_routes=_source_app)
_final_app = _bind(final.create_app, create_context_app=_context_app)
_repair_app = _bind(repair.create_app, create_previous_app=_final_app)


def create_app(engines, credentials, **options):
    interpreter = options.get('interpreter')
    if interpreter is not None and getattr(interpreter, 'interpreter_model', None) != MODEL_ID:
        raise ValueError('Flash31 API requires the model-pinned interpreter')
    app = _repair_app(engines, credentials, **options)
    paths = {'/v1/query/status', '/v1/clarification/status', '/v1/ai-interpretation/status'}
    previous = next(route.endpoint for route in app.routes
        if getattr(route, 'path', None) == '/v1/query/status')
    app.router.routes[:] = [route for route in app.routes
        if getattr(route, 'path', None) not in paths]

    async def status():
        return (await previous()) | {'version': VERSION,
            'model': MODEL_ID, 'interpreter_model': MODEL_ID,
            'human_review_required': True, 'production_verified': False,
            'automatic_release_authorized': False}

    for path in sorted(paths):
        app.add_api_route(path, status, methods=['GET'])
    return app
