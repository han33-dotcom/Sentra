"""Local demo of the HSE pages with SYNTHETIC data only: no sign-in, no database, no real participants.

    python -m sentra.hse.serve              # http://127.0.0.1:8030/hse/insights
    python -m sentra.hse.serve --reset      # start again from fresh demo data

Binds to 127.0.0.1 only. The store is `.private/hse-demo.sqlite3`; the board is generated in memory by
`demo.synthetic_board` (the real processing steps on made-up readings).
"""
import argparse
from datetime import date
from pathlib import Path
import secrets

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from . import demo
from .explain import Explainer
from .store import Store
from ..webapp import hse

WEB = Path(__file__).resolve().parents[1] / 'webapp'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def create_demo_app(path, *, today=None, reset=False):
    today = today or date.today()
    path = Path(path)
    if reset and path.exists():
        path.unlink()
    fresh = not path.exists()
    store = Store(path)
    if fresh:
        demo.seed(store, today)
    board = demo.synthetic_board(today)
    templates = Jinja2Templates(directory=WEB / 'templates')
    templates.env.globals['version'] = 'demo'
    app = FastAPI(title='Sentra HSE demo', docs_url=None, redoc_url=None, openapi_url=None)

    def gate(request):
        if 'csrf' not in request.session:
            request.session['csrf'] = secrets.token_urlsafe(32)
        return {'email': 'demo@sentra.local', 'is_team': True, 'can_edit': True, 'csrf': request.session['csrf'],
                'label': 'Demo · HSE manager', 'home': None, 'signout': False}, None

    hse.register(app, templates, gate=gate, board=lambda request, viewer: board, store=store,
                 explainer=Explainer(store), today=lambda: today, synthetic=True,
                 follow_ups=lambda request, viewer: (demo.FOLLOW_UPS, lambda code, existing: None))

    @app.get('/')
    def root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse('/hse/insights', status_code=303)

    app.mount('/static', StaticFiles(directory=WEB / 'static'), name='static')
    app.add_middleware(SessionMiddleware, secret_key=secrets.token_urlsafe(32), session_cookie='sentra_demo')

    @app.middleware('http')
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update({'Content-Security-Policy': CSP, 'X-Content-Type-Options': 'nosniff',
                                 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'same-origin'})
        return response

    return app


def main():
    parser = argparse.ArgumentParser(description='Sentra HSE pages with synthetic demo data (local only).')
    parser.add_argument('--port', type=int, default=8030)
    parser.add_argument('--db', default='.private/hse-demo.sqlite3')
    parser.add_argument('--reset', action='store_true')
    args = parser.parse_args()
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    import uvicorn
    uvicorn.run(create_demo_app(args.db, reset=args.reset), host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
