"""Sentra viewer web app (#212): Google sign-in and the same per-request access rules as the Streamlit viewer.

Run with `uvicorn sentra.webapp.app:create_app --factory --proxy-headers`. Every request re-resolves
access with `sentra.access.resolve`: team operators from SENTRA_WEB_TEAM_EMAILS, organization users from
`org.org_users` and current consent. Signed-out, unknown and refused accounts receive no private content.
Data pages arrive task by task (#216-#220); until then each page shows its heading only. The team data
explorer (#216) is in `explorer.py`; the Wellness board and Reviewer (#217) are in `embedded.py`;
Organization overview, Profiles and Trends (#218) in `orgpages.py`; the main dashboard (#232) in `dashboard.py`.
Registered emails can also sign in with a password (#250, `passwords.py`); access is resolved the same way.
`app.state.data` is the viewer database/Storage connection (#214), or None without SENTRA_WEB_VIEWER_CONFIG.
"""
import os
from pathlib import Path
import secrets
from urllib.parse import parse_qs, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from ..access import resolve
from ..errors import SentraError
from ..follow_ups import STAGE_TITLE, current_stage
from ..viewer_data import verified_email
from . import dashboard, embedded, explorer, followups, hse, names, orgpages, passwords, reportpage, sites
from .pages import BY_SLUG, DETAIL, HOME, MAIN, PAGES, RAW
from .data import WebData
from .settings import WebSettings, load_settings

HERE = Path(__file__).resolve().parent
SESSION_SECONDS = 8 * 3600  # one working shift; the signed cookie is refused after this
MAX_FORM_BYTES = 8192
IMPORT_BYTES = 2 * 1024 * 1024 + 16384  # HSE spreadsheet import: the file limit plus the form around it
UNAVAILABLE = 'The viewer is temporarily unavailable. Please try again later.'
WRONG = 'That email and password did not match an authorized account.'
LOCKED = 'Too many attempts. Please wait 15 minutes, or sign in with Google.'
NOT_CONNECTED = 'Organization sign-in is not connected yet. Ask the operator to finish the viewer database connection.'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'self' https://accounts.google.com; "
       "frame-ancestors 'none'")


def not_connected(email):
    """Organization rows need the viewer database connection (#214); until then refuse safely."""
    raise SentraError(NOT_CONNECTED)


def google_client(settings):
    from authlib.integrations.starlette_client import OAuth
    oauth = OAuth()
    oauth.register('google', client_id=settings.google_client_id, client_secret=settings.google_client_secret,
                   server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
                   client_kwargs={'scope': 'openid email'})
    return oauth.google


async def renamed(response, rename):
    """The same HTML response with participant codes in its visible text shown by display name (names.py)."""
    body = b''.join([chunk async for chunk in response.body_iterator]) if hasattr(response, 'body_iterator')         else response.body
    text = rename(body.decode('utf-8')).encode('utf-8')
    new = Response(text, status_code=response.status_code)
    new.raw_headers = [(k, v) for k, v in response.raw_headers if k.lower() != b'content-length'] +         [(b'content-length', str(len(text)).encode())]
    return new


def create_app(settings: WebSettings | None = None, *, org_rows=None, google=None, data=None, hse_store=None,
               hse_demo=None):
    settings = settings or load_settings()
    if data is None and settings.viewer_config:
        data = WebData.from_file(settings.viewer_config, settings.team_emails)
    org_rows = org_rows or (data.org_rows if data is not None else not_connected)
    google = google or google_client(settings)
    templates = Jinja2Templates(directory=HERE / 'templates')
    rename = names.renamer(dict(settings.display_names))  # display only: p1..p10 in visible page text
    templates.env.globals['version'] = settings.commit  # a deploy changes style/script addresses, so no stale cache
    app = FastAPI(title='Sentra viewer', docs_url=None, redoc_url=None, openapi_url=None)
    app.state.data = data
    if data is not None:
        data.hidden_orgs = settings.hidden_orgs
    throttle = passwords.Throttle()

    def message(request, text, status, title='Sentra'):
        return templates.TemplateResponse(request, 'message.html', {'title': title, 'message': text},
                                          status_code=status)

    def decide(request):
        """(access, None) for a signed-in, permitted user; (None, response) otherwise. Never cached."""
        email = request.session.get('email')
        if not email:
            return None, RedirectResponse('/', status_code=303)
        try:
            if email in settings.team_emails:
                return resolve(email, team_emails=settings.team_emails), None
            users, consents = org_rows(email)
        except SentraError as error:
            return None, message(request, str(error), 503)
        try:
            return resolve(email, team_emails=settings.team_emails, org_users=users, consents=consents), None
        except SentraError as error:
            request.session.clear()  # a removed role or membership ends the session
            return None, message(request, str(error), 403)

    def shell(request, access, current, **values):
        viewer = 'Team view' if access.is_team else f'{access.org_id} · {access.role}'
        return {'pages': PAGES, 'main_pages': MAIN, 'raw_pages': RAW, 'detail_slugs': DETAIL, 'page': current, 'viewer': viewer,
                'layout': 'navy.html' if current in MAIN else 'page.html', 'csrf': request.session['csrf'],
                'explorer_slugs': explorer.VIEWS, 'nav_query': '', 'hse_nav': store is not None and hse_nav(access),
                **values}

    def page(request, current):
        access, refused = decide(request)
        if refused:
            return refused
        if current.slug in explorer.VIEWS:
            return explorer_page(request, access, current)
        if current.slug in embedded.SLUGS:
            return embedded_page(request, access, current)
        if current.slug in orgpages.SLUGS:
            return org_page(request, access, current)
        if current.slug in sites.SLUGS:
            return org_page(request, access, current, sites.PAGES, 'sites.html')
        if current.slug in dashboard.SLUGS:
            return org_page(request, access, current, dashboard.PAGES, 'dashboard.html')
        if current.slug in followups.SLUGS:
            return org_page(request, access, current, followups.PAGES, 'follow_ups.html')
        if current.slug in reportpage.SLUGS:
            return org_page(request, access, current, reportpage.PAGES, 'reports.html')
        return templates.TemplateResponse(request, 'placeholder.html', shell(request, access, current))

    def explorer_refusal(request, access, current):
        """(None) for a team operator with a connection, else the response to send."""
        if not access.is_team:
            return templates.TemplateResponse(request, 'placeholder.html', shell(request, access, current,
                                              notice=explorer.TEAM_ONLY), status_code=403)
        if data is None:
            return templates.TemplateResponse(request, 'placeholder.html', shell(request, access, current,
                                              notice=NOT_CONNECTED), status_code=503)
        return None

    def catalog_and_choice(reader, access, query, refresh=False):
        email = access.email
        if refresh:
            data.forget(email)
        catalog = data.kept((email, 'catalog'), reader.catalog, refresh=refresh)
        if not catalog:
            return catalog, None
        choice = explorer.Choice(catalog, query, explorer.beirut_today())
        choice.filter_metrics(data.kept((email, 'metrics', choice.participant, choice.provider, choice.dataset),
                                        lambda: reader.metrics(explorer.metric_scope(choice))))
        return catalog, choice

    def explorer_page(request, access, current):
        refused = explorer_refusal(request, access, current)
        if refused:
            return refused
        query = dict(request.query_params)
        values, status = {'choice': None}, 200
        try:
            with data.reader(access) as reader:
                catalog, choice = catalog_and_choice(reader, access, query, refresh=query.get('refresh') == '1')
                values['choice'] = choice
                if choice is None:
                    values['empty_catalog'] = True
                    return templates.TemplateResponse(request, 'explorer.html', shell(request, access, current, **values))
                values['nav_query'] = '?' + urlencode(choice.params(chart=None))
                try:
                    selection = choice.selection()
                except SentraError as error:
                    selection = None
                    values['selection_error' if str(error) != explorer.BOTH_DATES else 'selection_info'] = str(error)
                latest = choice.latest
                if selection and choice.load:
                    overview, fresh = data.kept((access.email, 'overview', selection),
                                                lambda: explorer.load_overview(reader, selection, choice.datasets))
                    latest = explorer.latest_available_day(fresh, choice.participant, choice.provider)
                    values['readable'] = explorer.readable(selection, overview, current.title, choice.chart)
                    if choice.context:
                        values['context'] = explorer.record_context(overview['records'])
                values['freshness'] = explorer.freshness(latest, choice.today)
                if selection and choice.audit:
                    result = data.kept((access.email, 'audit', selection), lambda: explorer.load_audit(reader, selection))
                    values['audit'] = explorer.audit(selection, result)
                values['selection'] = selection
        except SentraError as error:
            values.update(error=str(error), readable=None, audit=None, context=None)
            status = 400
        except Exception:
            values.update(error=explorer.STOPPED, readable=None, audit=None, context=None)
            status = 503
        return templates.TemplateResponse(request, 'explorer.html', shell(request, access, current, **values),
                                          status_code=status)

    def embedded_values(request, access, current):
        refresh = request.query_params.get('refresh') == '1'
        with data.reader(access) as reader:
            if current.slug == 'wellness-board':
                return embedded.board(data, reader, access, refresh)[1]
            return embedded.reviewer(data, reader, access, refresh)[1]

    def embedded_page(request, access, current):
        """Wellness board or Reviewer: captions here, the page itself in a frame sized to its content."""
        if data is None:
            return templates.TemplateResponse(request, 'placeholder.html', shell(request, access, current,
                                              notice=NOT_CONNECTED), status_code=503)
        values, status = {}, 200
        try:
            values = embedded_values(request, access, current)
        except SentraError as error:
            values, status = {'error': str(error)}, 400
        except Exception:
            values, status = {'error': explorer.STOPPED}, 503
        return templates.TemplateResponse(request, 'embedded.html', shell(request, access, current, **values),
                                          status_code=status)

    def org_page(request, access, current, pages=orgpages.PAGES, template='org.html', error=None, status=200):
        """Organization overview, Profiles or Trends (#218), or the dashboard (#232), for every signed-in role."""
        if data is None:
            return templates.TemplateResponse(request, 'placeholder.html', shell(request, access, current,
                                              notice=NOT_CONNECTED), status_code=503)
        query = dict(request.query_params)
        query['person'] = request.query_params.getlist('person')  # Reports: several individual sections
        values = {}
        try:
            with data.reader(access) as reader:
                values = pages[current.slug](data, reader, access, query, refresh=query.get('refresh') == '1')
            if error:
                values['error'] = error
        except SentraError as error:
            values, status = {'error': str(error)}, 400
        except Exception:
            values, status = {'error': explorer.STOPPED}, 503
        return templates.TemplateResponse(request, template, shell(request, access, current, **values),
                                          status_code=status)

    @app.post('/p/follow-ups/record')
    async def follow_up_record(request: Request):
        return await follow_up_write(request, None)

    @app.post('/p/follow-ups/{follow_up_id}/update')
    async def follow_up_update(request: Request, follow_up_id: int):
        return await follow_up_write(request, follow_up_id)

    @app.post('/p/follow-ups/{follow_up_id}/stage')
    async def follow_up_stage(request: Request, follow_up_id: int):
        return await follow_up_write(request, follow_up_id, stage=True)

    async def follow_up_write(request, follow_up_id, stage=False):
        """Record or update a follow-up (#219): CSRF, fresh access decision, then the follow-up role."""
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode('utf-8', 'replace')).items()}
        access, refused = decide(request)
        if refused:
            return refused
        if not secrets.compare_digest(form.get('csrf', ''), request.session.get('csrf', '')):
            return message(request, 'Please save from the Sentra page.', 403)
        current = BY_SLUG['follow-ups']
        if data is None:
            return org_page(request, access, current, followups.PAGES, 'follow_ups.html')
        try:
            if follow_up_id is None:
                followups.record(data, access, form)
            else:
                with data.reader(access) as reader:
                    (followups.set_stage if stage else followups.update)(data, reader, access, follow_up_id, form)
        except SentraError as error:
            return org_page(request, access, current, followups.PAGES, 'follow_ups.html', error=str(error), status=400)
        except Exception:
            return org_page(request, access, current, followups.PAGES, 'follow_ups.html', error=explorer.STOPPED,
                            status=503)
        saved = 'recorded' if follow_up_id is None else 'moved' if stage else 'updated'
        return RedirectResponse(f'/p/follow-ups?saved={saved}#follow-up-{follow_up_id}' if stage else
                                f'/p/follow-ups?saved={saved}', status_code=303)

    @app.post('/p/reports/download')
    async def report_download(request: Request):
        """The report as Markdown or PDF (#220), rebuilt from the current access decision."""
        fields = parse_qs((await request.body()).decode('utf-8', 'replace'))
        form = {k: v[0] for k, v in fields.items()}
        form['person'] = fields.get('person', [])
        access, refused = decide(request)
        if refused:
            return refused
        if not secrets.compare_digest(form.get('csrf', ''), request.session.get('csrf', '')):
            return message(request, 'Please download from the Sentra page.', 403)
        if form.get('kind') not in reportpage.KINDS:
            return message(request, 'Page not found.', 404)
        if data is None:
            return message(request, NOT_CONNECTED, 503)
        try:
            with data.reader(access) as reader:
                payload, name, mime = reportpage.download(data, reader, access, form, form['kind'], rename)
        except SentraError as error:
            return message(request, str(error), 400)
        except Exception:
            return message(request, explorer.STOPPED, 503)
        return Response(payload, media_type=mime, headers={'Content-Disposition': f'attachment; filename="{name}"'})

    @app.get('/p/{slug}/view', response_class=HTMLResponse)
    def embedded_view(request: Request, slug: str):
        """The rendered board or reviewer document, only inside the Sentra page (frame-ancestors 'self')."""
        if slug not in embedded.SLUGS:
            return message(request, 'Page not found.', 404)
        access, refused = decide(request)
        if refused:
            return refused
        if data is None:
            return message(request, NOT_CONNECTED, 503)
        try:
            with data.reader(access) as reader:
                page, policy = embedded.document(slug, data, reader, access, rename and rename.shown)
        except SentraError as error:
            return message(request, str(error), 400)
        except Exception:
            return message(request, explorer.STOPPED, 503)
        return HTMLResponse(page, headers={'Content-Security-Policy': policy, 'X-Frame-Options': 'SAMEORIGIN'})

    @app.get('/health')
    def health():
        return {'status': 'ok', 'commit': settings.commit}

    def signin(request, error=None, status=200, email=''):
        token = request.session.get('login_csrf') or secrets.token_urlsafe(32)
        request.session['login_csrf'] = token
        return templates.TemplateResponse(request, 'signin.html', {
            'passwords': bool(settings.passwords_file), 'csrf': token, 'error': error, 'email': email},
            status_code=status)

    @app.get('/', response_class=HTMLResponse)
    def home(request: Request):
        if not request.session.get('email'):
            return signin(request)
        return page(request, HOME)

    @app.post('/login/password')
    async def password_login(request: Request):
        """#250: email + password. The password proves identity only; access is resolved as after Google."""
        if not settings.passwords_file:
            return message(request, 'Password sign-in is not enabled.', 404)
        form = parse_qs((await request.body()).decode('utf-8', 'replace'))
        field = lambda name: (form.get(name) or [''])[0]  # noqa: E731
        expected = request.session.get('login_csrf', '')
        if not expected or not secrets.compare_digest(field('csrf'), expected):
            request.session.clear()
            return signin(request, 'Please sign in from the Sentra page.', 403)
        typed = field('email')[:254]
        email_key = 'email:' + (passwords.normal(typed) or typed.strip().lower())
        address_key = 'address:' + (request.client.host if request.client else 'unknown')
        if throttle.locked(email_key, address_key):
            return signin(request, LOCKED, 429, typed)
        email = await run_in_threadpool(passwords.check, settings.passwords_file, typed, field('password'))
        if email is not None:
            request.session.clear()
            request.session.update(email=email, csrf=secrets.token_urlsafe(32))
            access, refused = decide(request)
            if not refused:
                throttle.clear(email_key)
                return RedirectResponse('/', status_code=303)
        throttle.failed(email_key, address_key)
        request.session.clear()
        return signin(request, WRONG, 401, typed)

    @app.get('/p/{slug}', response_class=HTMLResponse)
    def private_page(request: Request, slug: str):
        current = BY_SLUG.get(slug)
        if current is None:
            return message(request, 'Page not found.', 404)
        return page(request, current)

    @app.post('/p/{slug}/download')
    async def download(request: Request, slug: str):
        """A readable CSV, filtered CSV or original response for the submitted selection; all or nothing."""
        current = BY_SLUG.get(slug)
        if current is None or slug not in explorer.VIEWS:
            return message(request, 'Page not found.', 404)
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode('utf-8', 'replace')).items()}
        access, refused = decide(request)
        if refused:
            return refused
        if not secrets.compare_digest(form.get('csrf', ''), request.session.get('csrf', '')):
            return message(request, 'Please download from the Sentra page.', 403)
        refused = explorer_refusal(request, access, current)
        if refused:
            return refused
        try:
            with data.reader(access) as reader:
                scope = f"{form.get('participant')}:{form.get('provider')}"
                catalog, choice = catalog_and_choice(reader, access, {**form, 'scope': scope})
                if (choice is None or choice.scope != scope or choice.dataset != form.get('dataset')
                        or (form.get('metric') or explorer.ALL_FIELDS) != choice.metric):
                    raise SentraError('Choose one participant, provider and dataset, and a date range of 1–31 days.')
                selection = choice.selection()
                kind = form.get('kind')
                if kind == 'readable':
                    overview, _ = data.kept((access.email, 'overview', selection),
                                            lambda: explorer.load_overview(reader, selection, choice.datasets))
                    payload, name = explorer.readable_file(selection, overview)
                elif kind == 'filtered':
                    payload, name = explorer.filtered_file(reader, selection)
                elif kind == 'original':
                    payload, name = explorer.original_file(reader, selection, form.get('response', ''))
                else:
                    return message(request, 'Page not found.', 404)
        except SentraError as error:
            return message(request, str(error), 400)
        except Exception:
            return message(request, explorer.STOPPED, 503)
        mime = 'application/gzip' if name.endswith('.gz') else 'text/csv'
        return Response(payload, media_type=mime, headers={'Content-Disposition': f'attachment; filename="{name}"'})

    @app.get('/login')
    async def login(request: Request):
        request.session.clear()
        return await google.authorize_redirect(request, settings.origin + '/auth/callback')

    @app.get('/auth/callback')
    async def callback(request: Request):
        try:
            token = await google.authorize_access_token(request)
            # Authlib has checked the ID token's signature, audience and nonce; Sentra's own checks follow.
            email = verified_email({**dict(token['userinfo']), 'is_logged_in': True})
        except SentraError as error:
            request.session.clear()
            return message(request, str(error), 403)
        except Exception:
            request.session.clear()
            return message(request, 'Sign-in did not complete. Please sign in again.', 403)
        request.session.clear()
        request.session.update(email=email, csrf=secrets.token_urlsafe(32))
        access, refused = decide(request)
        if refused:
            request.session.clear()
            return refused
        return RedirectResponse('/', status_code=303)

    @app.post('/logout')
    async def logout(request: Request):
        form = parse_qs((await request.body()).decode('utf-8', 'replace'))
        expected = request.session.get('csrf', '')
        if not expected or not secrets.compare_digest((form.get('csrf') or [''])[0], expected):
            return message(request, 'Please sign out from the Sentra page.', 403)
        if data is not None and request.session.get('email'):
            data.forget(request.session['email'])
        request.session.clear()
        return RedirectResponse('/', status_code=303)

    # Wellbeing Insights, HSE Logs and Health Data (docs/hse-insights.md). HSE records are not tied to an
    # organization yet, so the pages are for team operators; with synthetic demo data officers may open them too.
    store, demo_board = hse_setup(hse_store, hse_demo)

    def hse_nav(access):
        """The HSE pages in the main menu, for the people allowed to open them."""
        return access.is_team or (demo_board is not None and access.role == 'officer')

    def hse_gate(request):
        access, refused = decide(request)
        if refused:
            return None, refused
        if not hse_nav(access):
            return None, message(request, 'Wellbeing Insights are for Sentra team operators for now.', 403)
        return {'email': access.email, 'is_team': access.is_team, 'can_edit': True, 'csrf': request.session['csrf'],
                'label': 'Team view' if access.is_team else f'{access.org_id} · {access.role}', 'home': '/p/sites',
                'signout': True, 'access': access, 'main_nav': [(p.title, f'/p/{p.slug}') for p in MAIN if p.slug not in DETAIL],
                'detail_nav': [(p.title, f'/p/{p.slug}') for p in MAIN if p.slug in DETAIL]}, None

    def hse_board(request, viewer):
        if demo_board is not None:
            return demo_board
        if data is None:
            return {'people': []}
        with data.reader(viewer['access']) as reader:
            board = data.board(reader, viewer['access'])
        if store is not None:  # every participant this user may see is a worker, by code, at their device's site
            store.add_participants([(p['id'], sites.site_of(p)['id']) for p in board.get('people', ())
                                    if p.get('id') and sites.site_of(p)])
        return board

    def hse_follow_ups(request, viewer):
        """Open and ongoing follow-ups this user may read, by participant, and where to record or see one."""
        access, active = viewer['access'], {}
        if data is not None:
            try:
                with data.reader(access) as reader:
                    for item in followups.load(reader, access, 'open', followups.hidden(data)):  # newest first: keep the latest per person
                        if item['participant_id']:
                            active.setdefault(item['participant_id'], {
                                'status': item['status'], 'assignee': item['assignee'],
                                'label': STAGE_TITLE[current_stage(item)]})
            except SentraError:
                active = {}

        def link(code, existing):
            return '/p/follow-ups?show=open' if existing else f'/p/follow-ups?{urlencode({"about": code})}#record'
        return active, link

    def hse_open_follow_up(request, viewer, code, note):
        """One click on an insight card: a team operator opens a follow-up (migration 021)."""
        access, refused = decide(request)  # a fresh access decision before writing, as the Follow-ups form
        if refused or not access.is_team:
            raise SentraError('Only Sentra team operators open follow-ups from Wellbeing Insights.')
        try:
            followups.team_open(data, access, code, note)
        except SentraError:
            raise  # its own reason, shown as is
        except Exception:
            raise SentraError(explorer.STOPPED) from None
        return '/p/follow-ups?show=open&saved=recorded'

    hse.register(app, templates, gate=hse_gate, board=hse_board, store=store, explainer=hse_explainer(store),
                 today=explorer.beirut_today, synthetic=demo_board is not None, follow_ups=hse_follow_ups,
                 open_follow_up=hse_open_follow_up if demo_board is None else None)

    app.mount('/static', StaticFiles(directory=HERE / 'static'), name='static')

    # Added after the routes and before the boundary, so the boundary wraps the session layer.
    app.add_middleware(SessionMiddleware, secret_key=settings.session_secret, session_cookie='sentra_session',
                       max_age=SESSION_SECONDS, same_site='lax', https_only=settings.secure)

    @app.middleware('http')
    async def boundary(request: Request, call_next):
        try:
            if request.url.path == '/health':  # container health checks; carries nothing private
                response = await call_next(request)
            elif request.headers.get('host') != settings.host or (settings.secure and request.url.scheme != 'https'):
                response = JSONResponse({'message': 'Use the Sentra viewer address.'}, status_code=400)
            elif request.method not in ('GET', 'HEAD') and request.headers.get('origin') != settings.origin:
                response = JSONResponse({'message': 'Please submit from the Sentra page.'}, status_code=403)
            elif request.method not in ('GET', 'HEAD') and not await small_body(
                    request, IMPORT_BYTES if request.url.path.endswith('/import') and request.url.path.startswith('/hse/') else MAX_FORM_BYTES):
                response = JSONResponse({'message': 'Request is too large.'}, status_code=413)
            else:
                response = await call_next(request)
        except Exception:
            response = HTMLResponse(templates.get_template('message.html').render(title='Sentra', message=UNAVAILABLE),
                                    status_code=503)
        if rename and response.headers.get('content-type', '').startswith('text/html'):
            response = await renamed(response, rename)
        # Only the embedded board/reviewer documents set their own policy and framing (`embedded.view_policy`).
        own = (request.url.path.endswith('/view') and 'Content-Security-Policy' in response.headers
               and response.headers.get('X-Frame-Options') == 'SAMEORIGIN')
        # 'same-origin', not 'no-referrer': under 'no-referrer' Chromium sends `Origin: null` on a plain
        # form post, which the same-origin check above refuses (sign-out, downloads, follow-ups, sign-in).
        # Other sites still get no referrer.
        response.headers.update({
            'Content-Security-Policy': response.headers['Content-Security-Policy'] if own else CSP,
            'Referrer-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff',
            'X-Frame-Options': 'SAMEORIGIN' if own else 'DENY',
            'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
            'Cross-Origin-Opener-Policy': 'same-origin',
            'Cache-Control': 'public, max-age=3600' if request.url.path.startswith('/static/') else 'no-store',
        })
        if settings.secure:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    return app


def hse_setup(store=None, demo=None):
    """(HSE store or None, synthetic board or None) from SENTRA_WEB_HSE_DB and SENTRA_WEB_HSE_DEMO."""
    from ..hse.store import Store
    demo = os.environ.get('SENTRA_WEB_HSE_DEMO') == '1' if demo is None else demo
    if store is None and os.environ.get('SENTRA_WEB_HSE_DB'):
        store = Store(os.environ['SENTRA_WEB_HSE_DB'])
    if store is None or not demo:
        if store is not None:  # the real sites (sites.SITES, shared ids) so participants have somewhere to go
            names = {s['id']: s['name'] for s in store.sites()}
            for site in sites.SITES:
                if site['id'] not in names:
                    store.add_site(site['id'], site['name'])
                elif names[site['id']] != site['name']:  # renamed sites (2026-12-07: Site A, Site B)
                    store.rename_site(site['id'], site['name'])
        return store, None
    from ..hse import demo as hse_demo  # pandas, as the processing layer; only for synthetic demo data
    today = explorer.beirut_today()
    if not store.workers():
        hse_demo.seed(store, today)
    return store, hse_demo.synthetic_board(today)


def hse_explainer(store):
    from ..hse.explain import Explainer
    return Explainer(store)


async def small_body(request, limit=MAX_FORM_BYTES):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            return False
    request._body = bytes(body)  # Starlette serves this cached body to the route
    return True
