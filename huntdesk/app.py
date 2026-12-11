"""The web app. Every handler is async so the single SQLite connection is only ever used from the
event loop's thread."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, File, Form, Query, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from huntdesk import __version__, backup, export, ioc_edits, lead_charts, news_charts, when
from huntdesk.ai import keystore, ledger, thorough
from huntdesk.ai.client import (
    AIClient,
    AIUnavailable,
    ClaudeAI,
    DetectionKind,
    ExtendKind,
    FakeAI,
    check_credentials,
)
from huntdesk.ai.leadgen import (
    EXTEND_PROGRESS,
    LEAD_STATUSES,
    MAX_ACTIVITY_CHARS,
    MAX_AT_ONCE,
    MAX_SIGMA_RULES,
    MAX_SOURCES,
    MAX_XQL_QUERIES,
    STATUS_LABELS,
    LeadWriter,
    NewSource,
    create_for_article,
    create_from_text,
    create_from_url,
    create_joint,
    mark_interrupted,
    now_iso,
    pairs,
    reset,
    source_for_article,
    source_for_text,
    source_for_url,
    sources_of,
    stored_text,
)
from huntdesk.ai.triage import TriageRunner, pending_articles
from huntdesk.config import Config, load_config
from huntdesk.db import connect, get_setting, migrate, set_setting, transaction
from huntdesk.feeds.add import MAX_NAME as MAX_FEED_NAME
from huntdesk.feeds.add import AddFeedError, add_feed
from huntdesk.feeds.extract import MAX_TEXT_CHARS
from huntdesk.feeds.opml import (
    DISABLED_MARKER,
    ImportResult,
    OpmlError,
    PendingImports,
    folder_label,
    import_opml,
    parse_opml,
)
from huntdesk.iocs import IOC_TYPES, TYPE_LABELS, IOCRow, to_csv
from huntdesk.netguard import BlockedAddress, FetchError, SafeFetcher
from huntdesk.pivots import pivot_links
from huntdesk.refresh import RefreshManager
from huntdesk.settings import PROFILE_MAX_CHARS, Settings, load_settings, save_settings
from huntdesk.textutil import natural_key
from huntdesk.themes import THEME_FAMILIES
from huntdesk.urls import canonical_article_url

HERE = Path(__file__).parent
PAGE_SIZES = (10, 25, 50)
RECENT_REFRESH_SECONDS = 120
SORTS = ("new", "score")
LEAD_TABS = {
    "overview": "Overview",
    "process": "Hunt process",
    "iocs": "IOCs",
    "sigma": "Sigma",
    "xql": "XQL",
}
LEADS_PER_PAGE = 10
MIN_PASTED_CHARS = 200

log = logging.getLogger("huntdesk")


def _setup_logging(config: Config) -> None:
    path = config.log_path
    path.touch(exist_ok=True)
    os.chmod(path, 0o600)
    handler = logging.FileHandler(path)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("huntdesk")
    if not any(isinstance(h, logging.FileHandler) for h in root.handlers):
        root.addHandler(handler)
    root.setLevel(logging.INFO)


@dataclass
class Services:
    config: Config
    conn: sqlite3.Connection
    fetcher: SafeFetcher
    refresher: RefreshManager
    triage: TriageRunner
    leads: LeadWriter
    ai_problem: str
    pending_imports: PendingImports = field(default_factory=PendingImports)
    ai: AIClient | None = None
    credential: Credential = field(default_factory=lambda: Credential(""))


@dataclass(frozen=True)
class Credential:
    """Which Claude credentials Hunt Desk is using. Never holds the key itself."""

    # "saved" (a key saved in Settings), "env" (ANTHROPIC_API_KEY), "signin" (`ant auth
    # login`), or "" (none).
    source: str
    ending: str = ""  # The saved key's last four characters.
    store_problem: str = ""  # Why the password store couldn't be read, if it couldn't.


@dataclass(frozen=True)
class Activity:
    busy: bool
    message: str
    link: str = ""
    link_text: str = ""


def _make_ai(cfg: Config) -> tuple[AIClient | None, str, Credential]:
    """The Claude client to use: a key saved in Settings first, then ANTHROPIC_API_KEY or the
    `ant auth login` sign-in."""
    store_problem = ""
    try:
        key = keystore.saved_key()
    except keystore.KeyStoreError as exc:
        key, store_problem = None, str(exc)
    if key:
        credential = Credential("saved", keystore.ending(key))
    elif os.environ.get("ANTHROPIC_API_KEY"):
        credential = Credential("env")
    else:
        credential = Credential("" if cfg.fake_ai else "signin")
    credential = replace(credential, store_problem=store_problem)
    if cfg.fake_ai:
        fake = FakeAI()
        # Browser tests slow the fake lead writer down so they can see a lead being written.
        fake.lead_delay = float(os.environ.get("HUNTDESK_FAKE_LEAD_SECONDS", "0") or 0)
        return fake, "", credential
    try:
        return ClaudeAI(key), "", credential
    except AIUnavailable as exc:
        return None, str(exc), Credential("", store_problem=store_problem)


async def _check_key(cfg: Config, key: str | None) -> str:
    """Whether Anthropic accepts the key (or, with no key, the sign-in). "" when it does."""
    if cfg.fake_ai:
        # Tests never call Anthropic: a key with "bad" in it stands for one it refuses.
        return "Anthropic didn't accept that key." if "bad" in (key or "") else ""
    return await check_credentials(key)


def _claude_busy(services: Services) -> str:
    if services.triage.state.running or services.leads.progress:
        return "Claude is busy right now. Change the key once it has finished."
    return ""


async def _switch_ai(services: Services) -> None:
    """Start using whatever credentials are now set. Only while Claude is idle."""
    old = services.ai
    ai, problem, credential = _make_ai(services.config)
    services.triage.use(ai)
    services.leads.use(ai)
    services.ai, services.ai_problem, services.credential = ai, problem, credential
    if isinstance(old, ClaudeAI):
        await old.aclose()


def _from_our_pages(request: Request) -> bool:
    """Whether a form post came from Hunt Desk's own pages, so another site can't post to it.

    Browsers say where a post came from in Origin (or, failing that, Referer). A post that
    says nothing is refused rather than trusted. Sec-Fetch-Site, when the browser sends it,
    must agree: "none" means the person did it themselves, never another site.
    """
    if request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}:
        return False
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin or origin == "null":
        return False
    return urlsplit(origin).netloc == request.headers.get("host")


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _setup_logging(cfg)
        conn = connect(cfg.db_path)
        os.chmod(cfg.db_path, 0o600)
        migrate(conn)
        mark_interrupted(conn)
        fetcher = SafeFetcher(cfg.fixture_dir)
        ai, ai_problem, credential = _make_ai(cfg)
        triage = TriageRunner(conn, ai)
        leads = LeadWriter(conn, fetcher, ai)

        def after_refresh(_summary: object) -> None:
            if load_settings(conn).auto_triage and pending_articles(conn, limit=1):
                triage.start()

        refresher = RefreshManager(conn, fetcher, after=after_refresh)
        app.state.services = Services(
            cfg, conn, fetcher, refresher, triage, leads, ai_problem, ai=ai, credential=credential
        )
        backups: asyncio.Task[None] | None = None
        if cfg.run_scheduler:
            refresher.start_timer()
            backups = asyncio.create_task(backup.run_daily(conn, backup.folder_for(cfg.data_dir)))
        try:
            yield
        finally:
            if backups is not None:
                backups.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await backups
            await refresher.stop()
            await triage.stop()
            await leads.stop()
            await fetcher.aclose()
            current = app.state.services.ai
            if isinstance(current, ClaudeAI):
                await current.aclose()
            conn.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["version"] = __version__
    templates.env.filters["ago"] = _ago
    templates.env.filters["day"] = _day
    templates.env.filters["fromjson"] = lambda v: json.loads(v) if v else []
    templates.env.filters["model_name"] = _model_name

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Only answer requests addressed to this app on this machine (stops DNS rebinding), and
        # only accept form posts from our own pages (stops other sites posting to it).
        host = (request.headers.get("host") or "").split(":")[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            return Response("Unknown host.", status_code=400)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and not _from_our_pages(request):
            return Response("Cross-site request refused.", status_code=403)
        began = time.monotonic()
        response = await call_next(request)
        took = time.monotonic() - began
        if took > 2:
            # Method and path only: the query string can hold what was searched for.
            log.warning("Slow request: %s %s took %.1fs", request.method, request.url.path, took)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        # same-origin: our own form posts carry a real Origin (so the check above works), while
        # outside sites never learn this app's address.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        return response

    def svc(request: Request) -> Services:
        services: Services = request.app.state.services
        return services

    def render(request: Request, name: str, **context: Any) -> HTMLResponse:
        services = svc(request)
        now = activity(services)
        context.setdefault("refresh", services.refresher.state)
        context.setdefault("busy", now.busy)
        context.setdefault("refresh_message", now.message)
        context.setdefault("ai_problem", services.ai_problem)
        return templates.TemplateResponse(request, name, context)

    @app.exception_handler(StarletteHTTPException)
    async def page_not_found(request: Request, exc: StarletteHTTPException) -> Response:
        # A mistyped address gets a proper page, not FastAPI's bare JSON. Other errors keep
        # the default handling.
        if exc.status_code == 404 and not request.url.path.startswith("/static/"):
            response = render(request, "not_found.html", what="page")
            response.status_code = 404
            return response
        return await http_exception_handler(request, exc)

    @app.get("/")
    async def home() -> RedirectResponse:
        return RedirectResponse("/news", status_code=303)

    # ---- News -----------------------------------------------------------------------------

    @app.get("/news", response_class=HTMLResponse)
    async def news(
        request: Request,
        q: str = "",
        dismissed: bool = False,
        page: int = Query(1, ge=1),
        per: int = 10,
        sort: str = "new",
        huntable: bool = False,
        feed: str = "",
        since: str = Query("", alias="from"),
        until: str = Query("", alias="to"),
        notice: str = "",
    ) -> HTMLResponse:
        conn = svc(request).conn
        per = per if per in PAGE_SIZES else PAGE_SIZES[0]
        sort = sort if sort in SORTS else SORTS[0]
        selection = news_charts.clean_selection(request.query_params)
        span = when.parse(since, until)
        feeds = sorted(
            conn.execute(
                "SELECT id, title FROM feeds WHERE id IN (SELECT DISTINCT feed_id FROM articles)"
            ).fetchall(),
            key=lambda r: natural_key(r["title"]),
        )
        feed_title = {r["id"]: r["title"] for r in feeds}
        feed_id = int(feed) if feed.isdigit() and int(feed) in feed_title else None
        where = ["a.dismissed = ?"]
        params: list[Any] = [1 if dismissed else 0]
        if huntable:
            where.append("t.huntable = 1")
        if feed_id is not None:
            where.append("a.feed_id = ?")
            params.append(feed_id)
        first, after = span.stamps()
        if first:
            where.append("a.published_at >= ?")
            params.append(first)
        if after:
            where.append("a.published_at < ?")
            params.append(after)
        if q.strip():
            where.append("(a.title LIKE ? OR a.summary LIKE ? OR f.title LIKE ?)")
            like = f"%{q.strip()}%"
            params += [like, like, like]
        clause = " AND ".join(where)
        joins = "JOIN feeds f ON f.id = a.feed_id LEFT JOIN triage t ON t.article_id = a.id"
        # Hunt value and platform are chart filters: they're applied below, so each chart can
        # still count the choices its own filter hides.
        facts = [
            news_charts.facts_from_row(r)
            for r in conn.execute(
                "SELECT a.id, a.published_at, t.status AS t_status, t.score, "  # noqa: S608
                f"t.platforms FROM articles a {joins} WHERE {clause}",
                params,
            )
        ]
        shown = news_charts.filter_and_sort(facts, selection, sort)
        total = len(shown)
        pages = max(1, math.ceil(total / per))
        page = min(page, pages)
        page_ids = [a.id for a in shown[(page - 1) * per : page * per]]
        by_id = {
            r["id"]: r
            for r in conn.execute(
                "SELECT a.*, f.title AS feed_title, t.status AS t_status, t.score, t.why, "  # noqa: S608
                "t.huntable, t.has_iocs, t.platforms, t.names, t.techniques "
                f"FROM articles a {joins} WHERE a.id IN ({','.join('?' * len(page_ids))})",
                page_ids,
            )
        }
        rows = [by_id[i] for i in page_ids if i in by_id]
        unscored = len(pending_articles(conn, limit=10_000))
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        lead_of = {
            r["article_id"]: r
            for r in conn.execute(
                "SELECT id, article_id, state FROM leads "  # noqa: S608
                f"WHERE article_id IN ({marks}) ORDER BY id",
                ids,
            )
        }
        # Articles that are also part of a lead written from several sources.
        in_lead = {
            r["article_id"]: r
            for r in conn.execute(
                "SELECT s.article_id, l.id, l.title FROM lead_sources s "  # noqa: S608
                "JOIN leads l ON l.id = s.lead_id "
                f"WHERE s.article_id IN ({marks}) "
                "AND (l.article_id IS NULL OR l.article_id != s.article_id) ORDER BY l.id",
                ids,
            )
        }
        feed_count = conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0]
        filters: dict[str, Any] = {
            "q": q,
            "from": span.start_text,
            "to": span.end_text,
            "huntable": huntable,
            "feed": feed_id or "",
            "dismissed": dismissed,
            "per": per,
            "sort": sort if sort != "new" else "",
            **selection,
        }

        # Links leave out the default page size, so they stay short.
        link_filters = {**filters, "per": per if per != PAGE_SIZES[0] else ""}

        def news_url(**changes: Any) -> str:
            return "/news?" + _query({**link_filters, **changes})

        def chart_url(chart: str, bar: str | None) -> str:
            return news_url(**{chart: bar or ""})

        chips = [
            (words, chart_url(chart, None)) for chart, words in news_charts.describe(selection)
        ]
        if span.active:
            chips.insert(
                0, (f"Published: {when.describe(span)}", news_url(**{"from": "", "to": ""}))
            )
        if feed_id is not None:
            chips.append((f"Feed: {feed_title[feed_id]}", news_url(feed="")))

        return render(
            request,
            "news.html",
            articles=rows,
            total=total,
            page=page,
            pages=pages,
            feeds=feeds,
            feed_count=feed_count,
            start=getting_started(svc(request), feed_count),
            filters=filters,
            feed_id=feed_id,
            filtered=bool(q.strip() or huntable or selection or span.active or feed_id),
            charts=news_charts.build_charts(facts, selection, chart_url),
            chips=chips,
            quick=[
                (label, news_url(**{"from": start, "to": "", "page": 1}))
                for label, start in when.quick_ranges(datetime.now(UTC))
            ],
            dismissed_url=news_url(dismissed=not dismissed, page=1),
            per_links=[
                (n, news_url(per=n if n != PAGE_SIZES[0] else "", page=1)) for n in PAGE_SIZES
            ],
            sort=sort,
            sort_url=lambda key: news_url(sort="" if key == "new" else key),
            page_url=lambda p: news_url(page=p),
            notice=notice,
            unscored=unscored,
            ai_ready=svc(request).triage.available,
            leads_ready=svc(request).leads.available,
            lead_of=lead_of,
            in_lead=in_lead,
            max_at_once=MAX_AT_ONCE,
            spent=ledger.spent_today(svc(request).conn),
            cap=load_settings(svc(request).conn).daily_cap_usd,
        )

    @app.post("/news/hide-start")
    async def hide_getting_started(request: Request) -> Response:
        services = svc(request)
        start = getting_started(
            services, services.conn.execute("SELECT COUNT(*) FROM feeds").fetchone()[0]
        )
        if start.can_hide:
            set_setting(services.conn, "start_hidden", "1")
        return RedirectResponse("/news", 303)

    @app.post("/news/dismiss", response_class=HTMLResponse, response_model=None)
    async def dismiss(
        request: Request,
        ids: list[int] = Form(default_factory=list),  # noqa: B008
        action: str = Form("dismiss"),
        confirmed: bool = Form(False),
        back: str = Form("/news"),
    ) -> Response:
        back = back if back.startswith("/news") else "/news"
        if not ids:
            return RedirectResponse(_with_notice(back, "Select at least one article first."), 303)
        restoring = action == "restore"
        if not restoring and not confirmed:
            titles = [
                row["title"]
                for row in svc(request).conn.execute(
                    f"SELECT title FROM articles WHERE id IN ({','.join('?' * len(ids))}) "  # noqa: S608
                    "ORDER BY published_at DESC LIMIT 5",
                    ids,
                )
            ]
            return render(
                request, "confirm_dismiss.html", ids=ids, titles=titles, count=len(ids), back=back
            )
        conn = svc(request).conn
        with transaction(conn):
            conn.executemany(
                "UPDATE articles SET dismissed = ? WHERE id = ?",
                [(0 if restoring else 1, i) for i in ids],
            )
        noun = "article" if len(ids) == 1 else "articles"
        message = (
            f"Restored {len(ids)} {noun}."
            if restoring
            else f"Dismissed {len(ids)} {noun}. “See dismissed articles” gets them back."
        )
        return RedirectResponse(_with_notice(back, message), 303)

    @app.post("/news/joint-lead", response_model=None)
    async def joint_lead(
        request: Request,
        ids: list[int] = Form(default_factory=list),  # noqa: B008
        back: str = Form("/news"),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        back = back if back.startswith("/news") else "/news"
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2:
            message = "Select at least two articles for a joint lead."
            return RedirectResponse(_with_notice(back, message), 303)
        if len(ids) > MAX_AT_ONCE:
            message = f"A joint lead can use up to {MAX_AT_ONCE} articles. Select fewer."
            return RedirectResponse(_with_notice(back, message), 303)
        if not services.leads.available:
            return RedirectResponse(_with_notice(back, services.ai_problem), 303)
        try:
            ledger.check_budget(conn, load_settings(conn).daily_cap_usd)
            created = create_joint(conn, ids)
        except ledger.SpendLimitReached as exc:
            return RedirectResponse(_with_notice(back, str(exc)), 303)
        except LookupError:
            message = "One of those articles no longer exists."
            return RedirectResponse(_with_notice(back, message), 303)
        if created.needs_writing:
            services.leads.start(created.lead_id)
        target = f"/leads/{created.lead_id}"
        if created.already_had and not created.needs_writing:
            target = _with_notice(
                target, "You already have a joint lead from these articles, so here it is."
            )
        return RedirectResponse(target, 303)

    @app.get("/news/add-to-lead", response_class=HTMLResponse, response_model=None)
    async def add_to_lead_page(
        request: Request,
        ids: list[int] = Query(default_factory=list),  # noqa: B008
        q: str = "",
        page: int = Query(1, ge=1),
        back: str = "/news",
        error: str = "",
    ) -> Response:
        conn = svc(request).conn
        back = back if back.startswith("/news") else "/news"
        ids = list(dict.fromkeys(ids))
        if not ids:
            return RedirectResponse(_with_notice(back, "Select at least one article first."), 303)
        if len(ids) > MAX_AT_ONCE:
            message = f"Add up to {MAX_AT_ONCE} articles at a time. Select fewer."
            return RedirectResponse(_with_notice(back, message), 303)
        marks = ",".join("?" * len(ids))
        articles = conn.execute(
            f"SELECT id, title FROM articles WHERE id IN ({marks}) ORDER BY published_at DESC",  # noqa: S608
            ids,
        ).fetchall()
        where, params = ["state = 'ready'"], []
        if q.strip():
            where.append("title LIKE ?")
            params.append(f"%{q.strip()}%")
        clause = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM leads WHERE {clause}", params).fetchone()[0]  # noqa: S608
        pages = max(1, math.ceil(total / LEADS_PER_PAGE))
        page = min(page, pages)
        leads = conn.execute(
            "SELECT l.id, l.title, l.created_at, "  # noqa: S608
            "(SELECT COUNT(*) FROM lead_sources s WHERE s.lead_id = l.id) AS sources "
            f"FROM leads l WHERE {clause} ORDER BY l.created_at DESC, l.id DESC "
            "LIMIT ? OFFSET ?",
            [*params, LEADS_PER_PAGE, (page - 1) * LEADS_PER_PAGE],
        ).fetchall()

        def page_url(p: int, search: str = q) -> str:
            query = [("ids", str(i)) for i in ids]
            query += [("q", search), ("page", str(p)), ("back", back)]
            return "/news/add-to-lead?" + urlencode([(k, v) for k, v in query if v])

        return render(
            request,
            "add_to_lead.html",
            articles=articles,
            ids=ids,
            leads=leads,
            q=q,
            total=total,
            page=page,
            pages=pages,
            page_url=page_url,
            clear_url=page_url(1, ""),
            back=back,
            error=error,
            max_sources=MAX_SOURCES,
            ai_ready=svc(request).leads.available,
        )

    @app.post("/news/add-to-lead", response_model=None)
    async def add_to_lead(
        request: Request,
        ids: list[int] = Form(default_factory=list),  # noqa: B008
        lead_id: int = Form(0),
        back: str = Form("/news"),
    ) -> Response:
        conn = svc(request).conn
        if not lead_id:
            again = "/news/add-to-lead?" + urlencode(
                [("ids", i) for i in ids]
                + [("back", back), ("error", "Choose the lead to add them to.")]
            )
            return RedirectResponse(again, 303)
        try:
            sources = [source_for_article(conn, i) for i in dict.fromkeys(ids)]
        except LookupError:
            return RedirectResponse(_with_notice(back, "That article no longer exists."), 303)
        return start_update(request, lead_id, sources)

    def start_update(request: Request, lead_id: int, sources: list[NewSource]) -> Response:
        """Hand new sources to Claude to update a finished lead, then show the lead."""
        services = svc(request)
        conn = services.conn
        lead = get_lead(request, lead_id)
        if lead is None:
            return not_found(request)
        target = f"/leads/{lead_id}"
        if not sources:
            return RedirectResponse(_with_notice(target, "Choose something to add first."), 303)
        if not services.leads.available:
            return RedirectResponse(_with_notice(target, services.ai_problem), 303)
        if lead["state"] != "ready":
            return RedirectResponse(_with_notice(target, "That lead isn't finished yet."), 303)
        have = {r["source_key"] for r in sources_of(conn, lead_id)}
        fresh = [n for n in sources if n.key not in have]
        if not fresh:
            message = "Those are already sources of this lead, so nothing changed."
            return RedirectResponse(_with_notice(target, message), 303)
        if len(have) + len(fresh) > MAX_SOURCES:
            room = MAX_SOURCES - len(have)
            message = (
                f"A lead can have up to {MAX_SOURCES} sources. This one has room for {room} more."
                if room
                else f"This lead already has {MAX_SOURCES} sources, the most it can."
            )
            return RedirectResponse(_with_notice(target, message), 303)
        try:
            ledger.check_budget(conn, load_settings(conn).daily_cap_usd)
        except ledger.SpendLimitReached as exc:
            return RedirectResponse(_with_notice(target, str(exc)), 303)
        if not services.leads.start_revise(lead_id, fresh):
            message = "Claude is already working on this lead. Try again when it's done."
            return RedirectResponse(_with_notice(target, message), 303)
        return RedirectResponse(target, 303)

    # ---- Feeds ----------------------------------------------------------------------------

    @app.get("/feeds", response_class=HTMLResponse)
    async def feeds_page(
        request: Request,
        page: int = Query(1, ge=1),
        q: str = "",
        failing: bool = False,
        notice: str = "",
    ) -> HTMLResponse:
        return feeds_view(request, page=page, q=q, failing=failing, notice=notice)

    def feeds_view(
        request: Request,
        *,
        page: int = 1,
        q: str = "",
        failing: bool = False,
        notice: str = "",
        add_error: str = "",
        add_url: str = "",
        add_name: str = "",
    ) -> HTMLResponse:
        conn = svc(request).conn
        rows = conn.execute(
            "SELECT f.*, (SELECT COUNT(*) FROM articles a WHERE a.feed_id = f.id) AS article_count "
            "FROM feeds f"
        ).fetchall()
        needle = q.strip().lower()
        if needle:
            rows = [r for r in rows if needle in r["title"].lower() or needle in r["xml_url"]]
        if failing:
            rows = [r for r in rows if r["last_status"] == "error"]
        rows.sort(key=lambda r: natural_key(r["title"]))
        per = 25
        pages = max(1, math.ceil(len(rows) / per))
        page = min(page, pages)
        counts = conn.execute(
            "SELECT COUNT(*) AS total, SUM(enabled) AS enabled, "
            "SUM(CASE WHEN last_status = 'error' THEN 1 ELSE 0 END) AS failing FROM feeds"
        ).fetchone()
        return render(
            request,
            "feeds.html",
            feeds=rows[(page - 1) * per : page * per],
            shown=len(rows),
            counts=counts,
            page=page,
            pages=pages,
            q=q,
            failing=failing,
            page_url=lambda p: "/feeds?" + _query({"q": q, "failing": failing, "page": p}),
            notice=notice,
            add_error=add_error,
            add_url=add_url,
            add_name=add_name,
            name_max=MAX_FEED_NAME,
        )

    @app.post("/feeds/add", response_model=None)
    async def feeds_add(request: Request, url: str = Form(""), name: str = Form("")) -> Response:
        services = svc(request)
        try:
            result = await add_feed(services.conn, services.fetcher, url[:2000], name)
        except AddFeedError as exc:
            response = feeds_view(
                request, add_error=str(exc), add_url=url[:2000], add_name=name[:MAX_FEED_NAME]
            )
            response.status_code = 400
            return response
        if not result.added:
            message = f"You already have \u201c{result.title}\u201d, so nothing was added."
        elif services.refresher.start(feed_ids=[result.feed_id]):
            message = f"Added \u201c{result.title}\u201d. Fetching its articles now."
        else:
            message = f"Added \u201c{result.title}\u201d. Its articles come in with the next check."
        return RedirectResponse(_with_notice("/feeds", message), 303)

    @app.post("/feeds/import", response_model=None)
    async def feeds_import(request: Request, opml: UploadFile = File(...)) -> Response:  # noqa: B008
        # Step 1: read the file, then let the user pick which of its folders to add.
        data = await opml.read(6 * 1024 * 1024)
        try:
            parsed = parse_opml(data)
        except OpmlError as exc:
            return RedirectResponse(_with_notice("/feeds", str(exc)), 303)
        if not parsed.feeds:
            return RedirectResponse(_with_notice("/feeds", "That file has no feeds in it."), 303)
        name = (opml.filename or "your feed list").rsplit("/", 1)[-1][:120]
        token = svc(request).pending_imports.put(parsed, name)
        return RedirectResponse(f"/feeds/import/{token}", 303)

    def import_choices(request: Request, token: str, error: str = "") -> Response:
        pending = svc(request).pending_imports.get(token)
        if pending is None:
            return RedirectResponse(_with_notice("/feeds", IMPORT_EXPIRED), 303)
        conn = svc(request).conn
        have = {
            r["xml_url"]: r["folder"] for r in conn.execute("SELECT xml_url, folder FROM feeds")
        }
        parsed = pending.parsed
        folders = parsed.folders
        # A first import ticks every folder. Later, only the folders you already have feeds
        # from are ticked, so importing the same file again doesn't bring in folders you left
        # out last time.
        used = {f.folder for f in parsed.feeds if f.xml_url in have}
        ticked = used or {f.name for f in folders}
        already = {
            folder.name: len({f.xml_url for f in parsed.chosen([folder.name]) if f.xml_url in have})
            for folder in folders
        }
        switch_off = get_setting(conn, "import_switch_off_marked", "")
        if not switch_off:
            marked_here = any(
                DISABLED_MARKER.lower() in title.lower() for title in _feed_titles(conn)
            )
            switch_off = "1" if marked_here else "0"
        response = render(
            request,
            "feeds_import.html",
            token=token,
            filename=pending.filename,
            parsed=parsed,
            folders=folders,
            ticked=ticked,
            already=already,
            remembered=bool(used),
            label=folder_label,
            marker=DISABLED_MARKER,
            switch_off=switch_off == "1",
            error=error,
        )
        if error:
            response.status_code = 400
        return response

    @app.get("/feeds/import/{token}", response_model=None)
    async def feeds_import_choose(request: Request, token: str) -> Response:
        return import_choices(request, token)

    @app.post("/feeds/import/{token}", response_model=None)
    async def feeds_import_finish(
        request: Request,
        token: str,
        folders: list[str] = Form([]),  # noqa: B008
        switch_off_marked: str = Form(""),
    ) -> Response:
        services = svc(request)
        pending = services.pending_imports.get(token)
        if pending is None:
            return RedirectResponse(_with_notice("/feeds", IMPORT_EXPIRED), 303)
        if not folders:
            return import_choices(request, token, error="Pick at least one folder to import.")
        switch_off = switch_off_marked == "1"
        result = import_opml(services.conn, pending.parsed, set(folders), switch_off)
        if pending.parsed.marked:
            set_setting(services.conn, "import_switch_off_marked", "1" if switch_off else "0")
        services.pending_imports.pop(token)
        if result.added:
            services.refresher.start()
        return RedirectResponse(_with_notice("/feeds", import_message(result)), 303)

    @app.post("/feeds/{feed_id}/toggle")
    async def feeds_toggle(request: Request, feed_id: int, back: str = Form("/feeds")) -> Response:
        conn = svc(request).conn
        conn.execute("UPDATE feeds SET enabled = 1 - enabled WHERE id = ?", (feed_id,))
        return RedirectResponse(back if back.startswith("/feeds") else "/feeds", 303)

    @app.post("/feeds/refresh")
    async def feeds_refresh(request: Request, back: str = Form("/news")) -> Response:
        started = svc(request).refresher.start()
        message = "Checking your feeds for new articles…" if started else "Already checking."
        safe_back = back if back.startswith(("/news", "/feeds")) else "/news"
        return RedirectResponse(_with_notice(safe_back, message), 303)

    @app.get("/status")
    async def status(request: Request) -> JSONResponse:
        now = activity(svc(request))
        return JSONResponse(
            {
                "running": now.busy,
                "message": now.message,
                "link": now.link,
                "link_text": now.link_text,
            }
        )

    # ---- Scoring --------------------------------------------------------------------------

    @app.post("/triage/run")
    async def triage_run(request: Request, back: str = Form("/news")) -> Response:
        services = svc(request)
        safe_back = back if back.startswith("/news") else "/news"
        if not services.triage.available:
            return RedirectResponse(_with_notice(safe_back, services.ai_problem), 303)
        started = services.triage.start()
        message = "Scoring articles with Claude…" if started else "Already scoring."
        return RedirectResponse(_with_notice(safe_back, message), 303)

    # ---- Leads ----------------------------------------------------------------------------

    @app.post("/news/{article_id}/lead", response_model=None)
    async def write_lead(request: Request, article_id: int, back: str = Form("/news")) -> Response:
        services = svc(request)
        conn = services.conn
        safe_back = back if back.startswith("/news") else "/news"
        if not services.leads.available:
            return RedirectResponse(_with_notice(safe_back, services.ai_problem), 303)
        if conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone() is None:
            return RedirectResponse(_with_notice(safe_back, "That article no longer exists."), 303)
        try:
            ledger.check_budget(conn, load_settings(conn).daily_cap_usd)
        except ledger.SpendLimitReached as exc:
            existing = conn.execute(
                "SELECT id FROM leads WHERE article_id = ? AND state IN ('writing', 'ready')",
                (article_id,),
            ).fetchone()
            if existing is None:
                return RedirectResponse(_with_notice(safe_back, str(exc)), 303)
        lead_id, needs_writing = create_for_article(conn, article_id)
        if needs_writing:
            services.leads.start(lead_id)
        return RedirectResponse(f"/leads/{lead_id}", 303)

    @app.get("/leads", response_class=HTMLResponse)
    async def leads_page(
        request: Request,
        q: str = "",
        status_param: str = Query("", alias="status"),
        sort: str = "written",
        page: int = Query(1, ge=1),
        since: str = Query("", alias="from"),
        until: str = Query("", alias="to"),
        notice: str = "",
    ) -> HTMLResponse:
        conn = svc(request).conn
        status_filter = status_param if status_param in LEAD_STATUSES else ""
        sort = sort if sort in lead_charts.SORTS else "written"
        selection = lead_charts.clean_selection(request.query_params)
        span = when.parse(since, until)
        where, params = ["1 = 1"], []
        if status_filter:
            where.append("leads.status = ?")
            params.append(status_filter)
        first, after = span.stamps()
        if first:
            where.append("leads.created_at >= ?")
            params.append(first)
        if after:
            where.append("leads.created_at < ?")
            params.append(after)
        if q.strip():
            like = f"%{q.strip()}%"
            where.append("(leads.title LIKE ? OR leads.source_title LIKE ? OR leads.body LIKE ?)")
            params += [like, like, like]
        clause = " AND ".join(where)
        # Just the few facts the charts, filters, and sorting need; the full rows are only read
        # for the page being shown.
        facts = [
            lead_charts.facts_from_row(r)
            for r in conn.execute(
                "SELECT leads.id, leads.created_at, "  # noqa: S608
                "(SELECT MAX(t.score) FROM lead_sources s JOIN triage t "
                "ON t.article_id = s.article_id AND t.status = 'scored' "
                "WHERE s.lead_id = leads.id) AS score, "
                "json_extract(leads.body, '$.draft.platforms') AS platforms, "
                "json_extract(leads.body, '$.draft.confidence') AS confidence "
                f"FROM leads WHERE {clause}",
                params,
            )
        ]
        shown = lead_charts.filter_and_sort(facts, selection, sort)
        total = len(shown)
        pages = max(1, math.ceil(total / LEADS_PER_PAGE))
        page = min(page, pages)
        page_ids = [f.id for f in shown[(page - 1) * LEADS_PER_PAGE : page * LEADS_PER_PAGE]]
        by_id = {
            r["id"]: r
            for r in conn.execute(
                f"SELECT * FROM leads WHERE id IN ({','.join('?' * len(page_ids))})",  # noqa: S608
                page_ids,
            )
        }
        rows = [by_id[i] for i in page_ids if i in by_id]
        counts = {
            r["status"]: r["n"]
            for r in conn.execute("SELECT status, COUNT(*) AS n FROM leads GROUP BY status")
        }
        source_counts = {
            r["lead_id"]: r["n"]
            for r in conn.execute(
                "SELECT lead_id, COUNT(*) AS n FROM lead_sources "  # noqa: S608
                f"WHERE lead_id IN ({','.join('?' * len(page_ids))}) GROUP BY lead_id",
                page_ids,
            )
        }
        cards = [(r, {**_lead_summary(r), "sources": source_counts.get(r["id"], 1)}) for r in rows]
        filters: dict[str, Any] = {
            "q": q,
            "from": span.start_text,
            "to": span.end_text,
            "status": status_filter,
            "sort": "" if sort == "written" else sort,
            **selection,
        }

        def leads_url(**changes: Any) -> str:
            return "/leads?" + _query({**filters, **changes})

        def chart_url(chart: str, bar: str | None) -> str:
            return leads_url(**{chart: bar or ""})

        chips = [
            (words, chart_url(chart, None)) for chart, words in lead_charts.describe(selection)
        ]
        if span.active:
            chips.insert(
                0, (f"Written: {when.describe(span)}", leads_url(**{"from": "", "to": ""}))
            )

        return render(
            request,
            "leads.html",
            cards=cards,
            total=total,
            all_count=sum(counts.values()),
            counts=counts,
            page=page,
            pages=pages,
            filters=filters,
            filtered=bool(q.strip() or status_filter or selection or span.active),
            charts=lead_charts.build_charts(facts, selection, chart_url),
            chips=chips,
            quick=[
                (label, leads_url(**{"from": start, "to": "", "page": 1}))
                for label, start in when.quick_ranges(datetime.now(UTC))
            ],
            selection=selection,
            sorts=lead_charts.SORTS,
            sort=sort,
            sort_url=lambda key: leads_url(sort="" if key == "written" else key),
            statuses=LEAD_STATUSES,
            status_labels=STATUS_LABELS,
            page_url=lambda p: leads_url(page=p),
            progress=svc(request).leads.progress,
            notice=notice,
        )

    @app.get("/leads/new", response_class=HTMLResponse)
    async def new_lead_page(request: Request) -> HTMLResponse:
        return render(
            request,
            "new_lead.html",
            form={"url": "", "text": "", "title": ""},
            error="",
            max_chars=MAX_TEXT_CHARS,
            ai_ready=svc(request).leads.available,
        )

    @app.post("/leads/new", response_class=HTMLResponse, response_model=None)
    async def new_lead(
        request: Request,
        url: str = Form(""),
        text: str = Form(""),
        title: str = Form(""),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        url, text, title = url.strip(), text.strip(), title.strip()

        def problem(message: str) -> HTMLResponse:
            response = render(
                request,
                "new_lead.html",
                form={"url": url, "text": text, "title": title},
                error=message,
                max_chars=MAX_TEXT_CHARS,
                ai_ready=services.leads.available,
            )
            response.status_code = 400
            return response

        if not services.leads.available:
            return problem(services.ai_problem)
        if not url and not text:
            return problem("Paste a link to the article, or paste its text.")
        if url:
            try:
                canonical_article_url(url)
            except ValueError:
                return problem("The link should start with http:// or https://.")
        if text and len(text) < MIN_PASTED_CHARS:
            return problem(
                "That text is too short to write a lead from. Paste the whole article or report."
            )
        if len(text) > MAX_TEXT_CHARS:
            return problem(
                f"That text is longer than Hunt Desk can send ({MAX_TEXT_CHARS:,} characters). "
                "Paste just the article, without comments or appendices."
            )
        if url and not text:
            try:
                await services.fetcher.check(url)
            except (BlockedAddress, FetchError) as exc:
                return problem(f"{exc} Check the link, or paste the article's text instead.")
        try:
            ledger.check_budget(conn, load_settings(conn).daily_cap_usd)
        except ledger.SpendLimitReached as exc:
            return problem(str(exc))
        created = create_from_text(conn, text, title, url) if text else create_from_url(conn, url)
        if created.needs_writing:
            services.leads.start(created.lead_id)
        target = f"/leads/{created.lead_id}"
        if created.already_had and not created.needs_writing:
            what = "text" if text else "page"
            target = _with_notice(
                target, f"You already have a lead for this {what}, so here it is."
            )
        return RedirectResponse(target, 303)

    @app.post("/leads/bulk", response_class=HTMLResponse, response_model=None)
    async def leads_bulk(
        request: Request,
        ids: list[int] = Form(default_factory=list),  # noqa: B008
        action: str = Form(""),
        confirmed: bool = Form(False),
        back: str = Form("/leads"),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        back = back if back.startswith("/leads") else "/leads"
        if not ids:
            return RedirectResponse(_with_notice(back, "Select at least one lead first."), 303)
        noun = "lead" if len(ids) == 1 else "leads"
        if action.startswith("status:") and action[7:] in LEAD_STATUSES:
            new_status = action[7:]
            with transaction(conn):
                conn.executemany(
                    "UPDATE leads SET status = ? WHERE id = ?", [(new_status, i) for i in ids]
                )
            message = f"Marked {len(ids)} {noun} as {STATUS_LABELS[new_status]}."
            return RedirectResponse(_with_notice(back, message), 303)
        if action == "export":
            return export_page(request, ids, back)
        if action != "delete":
            return RedirectResponse(_with_notice(back, "Choose what to do first."), 303)
        busy = [i for i in ids if i in services.leads.progress]
        if busy:
            message = "Claude is still writing one of those leads. Wait for it to finish first."
            return RedirectResponse(_with_notice(back, message), 303)
        if not confirmed:
            titles = [
                r["title"]
                for r in conn.execute(
                    f"SELECT title FROM leads WHERE id IN ({','.join('?' * len(ids))}) "  # noqa: S608
                    "ORDER BY created_at DESC LIMIT 5",
                    ids,
                )
            ]
            return render(
                request,
                "confirm_delete_leads.html",
                ids=ids,
                titles=titles,
                count=len(ids),
                back="/leads" if back.startswith("/leads/") else back,
                cancel=back,
            )
        with transaction(conn):
            conn.executemany("DELETE FROM leads WHERE id = ?", [(i,) for i in ids])
        target = "/leads" if back.startswith("/leads/") else back
        return RedirectResponse(_with_notice(target, f"Deleted {len(ids)} {noun}."), 303)

    def export_rows(request: Request, ids: list[int]) -> list[sqlite3.Row]:
        ids = list(dict.fromkeys(ids))[: export.MAX_LEADS]
        if not ids:
            return []
        return list(
            svc(request).conn.execute(
                "SELECT leads.*, feeds.title AS feed_title FROM leads "  # noqa: S608
                "LEFT JOIN articles ON articles.id = leads.article_id "
                "LEFT JOIN feeds ON feeds.id = articles.feed_id "
                f"WHERE leads.id IN ({','.join('?' * len(ids))}) "
                "ORDER BY leads.created_at DESC, leads.id DESC",
                ids,
            )
        )

    def export_page(
        request: Request, ids: list[int], back: str, error: str = "", status_code: int = 200
    ) -> HTMLResponse:
        rows = export_rows(request, ids)
        ready = [r for r in rows if r["state"] == "ready"]
        response = render(
            request,
            "export.html",
            leads=ready,
            skipped=len(rows) - len(ready),
            back=back if back.startswith("/leads") else "/leads",
            error=error,
            min_password=export.MIN_PASSWORD,
            max_password=export.MAX_PASSWORD,
        )
        response.status_code = status_code
        return response

    @app.post("/leads/export", response_model=None)
    async def leads_export(
        request: Request,
        ids: list[int] = Form(default_factory=list),  # noqa: B008
        password: str = Form(""),
        confirm: str = Form(""),
        back: str = Form("/leads"),
    ) -> Response:
        problem = ""
        if password != confirm:
            problem = "The two passwords don't match. Type them again."
        elif password and len(password) < export.MIN_PASSWORD:
            problem = f"Use a password of at least {export.MIN_PASSWORD} characters, or none."
        elif len(password) > export.MAX_PASSWORD:
            problem = f"Use a password of at most {export.MAX_PASSWORD} characters."
        if problem:
            return export_page(request, ids, back, problem, 400)
        rows = [r for r in export_rows(request, ids) if r["state"] == "ready"]
        if not rows:
            return export_page(request, ids, back, status_code=400)
        leads = [
            export.LeadExport(
                id=r["id"],
                title=r["title"],
                status=r["status"],
                source_url=r["source_url"],
                source_title=r["source_title"],
                created=_parse_iso(r["created_at"]).astimezone().date(),
                model_name=_model_name(r["model"] or ""),
                body=json.loads(r["body"] or "{}"),
                feed=r["feed_title"] or "",
                sources=[
                    {
                        "title": s["title"],
                        "url": s["url"],
                        "feed": s["feed_title"] or "",
                        "text_source": s["text_source"],
                        "note": s["note"],
                        "pasted": s["text"] if s["text_source"] == "pasted" else "",
                    }
                    for s in sources_of(svc(request).conn, r["id"])
                ],
            )
            for r in rows
        ]
        # Compressing (and encrypting) is CPU work; keep it off the event loop.
        data = await asyncio.to_thread(export.build_package, leads, password)
        log.info(
            "Exported %d lead(s), %d bytes, password: %s", len(leads), len(data), bool(password)
        )
        name = export.archive_name(leads, date.today())
        return Response(
            data,
            media_type="application/x-7z-compressed",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Cache-Control": "no-store",
            },
        )

    def get_lead(request: Request, lead_id: int) -> sqlite3.Row | None:
        row: sqlite3.Row | None = (
            svc(request).conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        )
        return row

    def not_found(request: Request) -> HTMLResponse:
        response = render(request, "not_found.html", what="lead")
        response.status_code = 404
        return response

    @app.get("/leads/{lead_id}", response_class=HTMLResponse)
    async def lead_page(
        request: Request,
        lead_id: int,
        tab: str = "overview",
        notice: str = "",
        edit: int = -1,
    ) -> HTMLResponse:
        lead = get_lead(request, lead_id)
        if lead is None:
            return not_found(request)
        tab = tab if tab in LEAD_TABS else "overview"
        body = json.loads(lead["body"] or "{}")
        draft = body.get("draft") or {}
        iocs = [IOCRow(**i) for i in body.get("iocs", [])]
        return render(
            request,
            "lead.html",
            lead=lead,
            body=body,
            d=draft,
            iocs=iocs,
            sources=sources_of(svc(request).conn, lead_id),
            max_sources=MAX_SOURCES,
            edit=edit if tab == "iocs" and 0 <= edit < len(iocs) else -1,
            ioc_types=IOC_TYPES,
            max_ioc_value=ioc_edits.MAX_VALUE,
            max_ioc_context=ioc_edits.MAX_CONTEXT,
            max_activity=MAX_ACTIVITY_CHARS,
            tab=tab,
            tabs=LEAD_TABS,
            counts={
                "iocs": len(iocs),
                "sigma": len(draft.get("sigma_rules", [])),
                "xql": len(draft.get("xql_queries", [])),
            },
            statuses=LEAD_STATUSES,
            status_labels=STATUS_LABELS,
            type_labels=TYPE_LABELS,
            pivots=pivot_links,
            progress=svc(request).leads.progress.get(lead_id, ""),
            ai_ready=svc(request).leads.available,
            notice=notice,
            pairs=pairs(draft),
            max_sigma=MAX_SIGMA_RULES,
            max_xql=MAX_XQL_QUERIES,
        )

    @app.post("/leads/{lead_id}/extend", response_model=None)
    async def lead_extend(
        request: Request,
        lead_id: int,
        kind: str = Form(...),
        index: int = Form(-1),
        activity: str = Form(""),
        thorough: bool = Form(False),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        xql_kinds = {"sigma_to_xql", "more_xql", "activity_xql", "review_xql"}
        tab = "xql" if kind in xql_kinds else "sigma"
        back = f"/leads/{lead_id}?tab={tab}"
        activity = activity.strip()
        if kind in {"activity_sigma", "activity_xql"}:
            if not activity:
                message = "Paste the activity first: indicators, command lines, or log lines."
                return RedirectResponse(_with_notice(back, message), 303)
            if len(activity) > MAX_ACTIVITY_CHARS:
                message = (
                    f"That's more than {MAX_ACTIVITY_CHARS:,} characters. Paste just the "
                    "activity you want to match."
                )
                return RedirectResponse(_with_notice(back, message), 303)
        else:
            activity = ""
        lead = get_lead(request, lead_id)
        if lead is None:
            return RedirectResponse("/leads", 303)
        if kind not in EXTEND_PROGRESS and kind not in {"review_sigma", "review_xql"}:
            return RedirectResponse(back, 303)
        if not services.leads.available:
            return RedirectResponse(_with_notice(back, services.ai_problem), 303)
        if lead["state"] != "ready":
            return RedirectResponse(_with_notice(back, "That lead isn't finished yet."), 303)
        try:
            ledger.check_budget(conn, load_settings(conn).daily_cap_usd)
        except ledger.SpendLimitReached as exc:
            return RedirectResponse(_with_notice(back, str(exc)), 303)
        which = cast(DetectionKind, tab)
        if kind in {"review_sigma", "review_xql"}:
            started = services.leads.start_review(lead_id, which)
        elif thorough and kind in {"more_sigma", "more_xql"}:
            started = services.leads.start_thorough(lead_id, which)
        else:
            started = services.leads.start_extend(
                lead_id, cast(ExtendKind, kind), index if index >= 0 else None, activity
            )
        if not started:
            message = "Claude is already working on this lead. Try again when it's done."
            return RedirectResponse(_with_notice(back, message), 303)
        return RedirectResponse(back, 303)

    @app.post("/leads/{lead_id}/proposal", response_model=None)
    async def lead_proposal(
        request: Request,
        lead_id: int,
        kind: str = Form(...),
        action: str = Form(...),
        confirmed: bool = Form(False),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        if kind not in {"sigma", "xql"} or action not in {"apply", "discard"}:
            return RedirectResponse(f"/leads/{lead_id}", 303)
        back = f"/leads/{lead_id}?tab={kind}"
        lead = get_lead(request, lead_id)
        if lead is None:
            return RedirectResponse("/leads", 303)
        if lead_id in services.leads.progress:
            message = "Claude is working on this lead. Try again when it's done."
            return RedirectResponse(_with_notice(back, message), 303)
        body = json.loads(lead["body"] or "{}")
        proposal = body.get("proposals", {}).get(kind)
        if proposal is None:
            message = "There are no proposed changes to apply."
            return RedirectResponse(_with_notice(back, message), 303)
        if action == "discard":
            with transaction(conn):
                del body["proposals"][kind]
                review = body.get("reviews", {}).get(kind)
                if review is not None:
                    review["discarded"] = True
                conn.execute("UPDATE leads SET body = ? WHERE id = ?", (json.dumps(body), lead_id))
            message = "Discarded the proposed changes. Your rules are as they were."
            if kind == "xql":
                message = "Discarded the proposed changes. Your queries are as they were."
            return RedirectResponse(_with_notice(back, message), 303)
        counts = thorough.proposal_counts(proposal)
        if not confirmed and (counts["fix"] or counts["drop"]):
            return render(
                request,
                "confirm_proposal.html",
                lead=lead,
                kind=kind,
                items=proposal["items"],
                counts=counts,
                back=back,
            )
        most = MAX_SIGMA_RULES if kind == "sigma" else MAX_XQL_QUERIES
        try:
            with transaction(conn):
                applied = thorough.apply_proposal(body, kind, most)
                conn.execute(
                    "UPDATE leads SET body = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(body), now_iso(), lead_id),
                )
        except thorough.StaleProposal as exc:
            conn.execute("UPDATE leads SET body = ? WHERE id = ?", (json.dumps(body), lead_id))
            return RedirectResponse(_with_notice(back, str(exc)), 303)
        return RedirectResponse(_with_notice(back, thorough.applied_message(kind, applied)), 303)

    @app.get("/leads/{lead_id}/add", response_class=HTMLResponse)
    async def lead_add_page(
        request: Request,
        lead_id: int,
        q: str = "",
        page: int = Query(1, ge=1),
        notice: str = "",
    ) -> HTMLResponse:
        conn = svc(request).conn
        lead = get_lead(request, lead_id)
        if lead is None:
            return not_found(request)
        have = sources_of(conn, lead_id)
        taken = [r["article_id"] for r in have if r["article_id"] is not None]
        # Articles that are already sources are left out. ("NOT IN ()" isn't valid SQL, and
        # "NOT IN (NULL)" would leave out everything.)
        where = ["a.id NOT IN ({})".format(",".join("?" * len(taken)))] if taken else ["1 = 1"]
        params: list[Any] = list(taken)
        if q.strip():
            like = f"%{q.strip()}%"
            where.append("(a.title LIKE ? OR a.summary LIKE ? OR f.title LIKE ?)")
            params = [*params, like, like, like]
        clause = " AND ".join(where)
        joins = "JOIN feeds f ON f.id = a.feed_id LEFT JOIN triage t ON t.article_id = a.id"
        total = conn.execute(
            f"SELECT COUNT(*) FROM articles a {joins} WHERE {clause}",  # noqa: S608
            params,
        ).fetchone()[0]
        pages = max(1, math.ceil(total / PAGE_SIZES[0]))
        page = min(page, pages)
        articles = conn.execute(
            "SELECT a.id, a.title, a.url, a.published_at, f.title AS feed_title, "  # noqa: S608
            f"t.score FROM articles a {joins} WHERE {clause} "
            "ORDER BY a.published_at DESC, a.id DESC LIMIT ? OFFSET ?",
            [*params, PAGE_SIZES[0], (page - 1) * PAGE_SIZES[0]],
        ).fetchall()
        return render(
            request,
            "add_sources.html",
            lead=lead,
            sources=have,
            articles=articles,
            q=q,
            total=total,
            page=page,
            pages=pages,
            page_url=lambda p: f"/leads/{lead_id}/add?" + _query({"q": q, "page": p}),
            room=MAX_SOURCES - len(have),
            max_sources=MAX_SOURCES,
            max_at_once=MAX_AT_ONCE,
            max_chars=MAX_TEXT_CHARS,
            lead_busy=lead_id in svc(request).leads.progress,
            ai_ready=svc(request).leads.available,
            notice=notice,
        )

    @app.post("/leads/{lead_id}/sources", response_model=None)
    async def lead_add_sources(
        request: Request,
        lead_id: int,
        article_ids: list[int] = Form(default_factory=list),  # noqa: B008
        url: str = Form(""),
        text: str = Form(""),
        title: str = Form(""),
    ) -> Response:
        services = svc(request)
        conn = services.conn
        back = f"/leads/{lead_id}/add"
        url, text = url.strip(), text.strip()
        article_ids = list(dict.fromkeys(article_ids))
        if len(article_ids) > MAX_AT_ONCE:
            message = f"Add up to {MAX_AT_ONCE} articles at a time."
            return RedirectResponse(_with_notice(back, message), 303)
        try:
            sources = [source_for_article(conn, i) for i in article_ids]
        except LookupError:
            return RedirectResponse(_with_notice(back, "That article no longer exists."), 303)
        if text:
            if len(text) < MIN_PASTED_CHARS:
                message = "That text is too short to learn from. Paste the whole article."
                return RedirectResponse(_with_notice(back, message), 303)
            if len(text) > MAX_TEXT_CHARS:
                message = f"That text is longer than {MAX_TEXT_CHARS:,} characters."
                return RedirectResponse(_with_notice(back, message), 303)
            sources.append(source_for_text(text, title, url))
        elif url:
            try:
                source = source_for_url(conn, url)
            except ValueError:
                message = "The link should start with http:// or https://."
                return RedirectResponse(_with_notice(back, message), 303)
            if source.article_id is None:
                try:
                    await services.fetcher.check(url)
                except (BlockedAddress, FetchError) as exc:
                    message = f"{exc} Check the link, or paste the article's text instead."
                    return RedirectResponse(_with_notice(back, message), 303)
            sources.append(source)
        if not sources:
            message = "Pick articles from the news, or paste a link or text."
            return RedirectResponse(_with_notice(back, message), 303)
        return start_update(request, lead_id, sources)

    def ioc_target(request: Request, lead_id: int) -> tuple[sqlite3.Row | None, str]:
        """The lead, if its indicators can be changed now; otherwise a reason why not."""
        services = svc(request)
        lead = get_lead(request, lead_id)
        if lead is None or lead["state"] != "ready":
            return None, "That lead isn't finished yet."
        if lead_id in services.leads.progress:
            return None, "Claude is working on this lead. Change indicators when it's done."
        return lead, ""

    def save_body(request: Request, lead_id: int, body: dict[str, Any]) -> None:
        svc(request).conn.execute(
            "UPDATE leads SET body = ?, updated_at = ? WHERE id = ?",
            (json.dumps(body), datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), lead_id),
        )

    @app.post("/leads/{lead_id}/iocs/add", response_model=None)
    async def ioc_add(
        request: Request,
        lead_id: int,
        kind: str = Form("auto"),
        value: str = Form(""),
        context: str = Form(""),
    ) -> Response:
        back = f"/leads/{lead_id}?tab=iocs"
        lead, why = ioc_target(request, lead_id)
        if lead is None:
            return RedirectResponse(_with_notice(back, why), 303)
        body = json.loads(lead["body"] or "{}")
        try:
            row = ioc_edits.add(body, kind, value, context, stored_text(svc(request).conn, lead_id))
        except ioc_edits.IOCProblem as exc:
            return RedirectResponse(_with_notice(back, str(exc)), 303)
        save_body(request, lead_id, body)
        label = TYPE_LABELS.get(row.type, row.type)
        return RedirectResponse(_with_notice(back, f"Added {row.defanged} ({label})."), 303)

    @app.post("/leads/{lead_id}/iocs/{index}/edit", response_model=None)
    async def ioc_edit(
        request: Request,
        lead_id: int,
        index: int,
        was: str = Form(""),
        kind: str = Form(""),
        value: str = Form(""),
        context: str = Form(""),
    ) -> Response:
        back = f"/leads/{lead_id}?tab=iocs"
        lead, why = ioc_target(request, lead_id)
        if lead is None:
            return RedirectResponse(_with_notice(back, why), 303)
        body = json.loads(lead["body"] or "{}")
        try:
            row = ioc_edits.edit(body, index, was, kind, value, context)
        except ioc_edits.IOCProblem as exc:
            return RedirectResponse(_with_notice(f"{back}&edit={index}", str(exc)), 303)
        save_body(request, lead_id, body)
        return RedirectResponse(_with_notice(back, f"Saved {row.defanged}."), 303)

    @app.post("/leads/{lead_id}/iocs/delete", response_class=HTMLResponse, response_model=None)
    async def ioc_delete(
        request: Request,
        lead_id: int,
        picks: list[str] = Form(default_factory=list),  # noqa: B008
        confirmed: bool = Form(False),
    ) -> Response:
        back = f"/leads/{lead_id}?tab=iocs"
        lead, why = ioc_target(request, lead_id)
        if lead is None:
            return RedirectResponse(_with_notice(back, why), 303)
        if not picks:
            return RedirectResponse(_with_notice(back, "Select at least one indicator."), 303)
        chosen: list[tuple[int, str]] = []
        for pick in picks:
            index, _, was = pick.partition(":")
            if index.isdigit():
                chosen.append((int(index), was))
        body = json.loads(lead["body"] or "{}")
        items = ioc_edits.rows(body)
        if not confirmed:
            shown = [items[i] for i, was in chosen if 0 <= i < len(items) and items[i].value == was]
            return render(
                request,
                "confirm_delete_iocs.html",
                lead=lead,
                picks=picks,
                shown=shown[:10],
                count=len(picks),
                back=back,
                type_labels=TYPE_LABELS,
            )
        try:
            gone = ioc_edits.delete(body, chosen)
        except ioc_edits.IOCProblem as exc:
            return RedirectResponse(_with_notice(back, str(exc)), 303)
        save_body(request, lead_id, body)
        noun = "indicator" if len(gone) == 1 else "indicators"
        return RedirectResponse(_with_notice(back, f"Deleted {len(gone)} {noun}."), 303)

    @app.get("/leads/{lead_id}/progress")
    async def lead_progress(request: Request, lead_id: int) -> JSONResponse:
        lead = get_lead(request, lead_id)
        if lead is None:
            return JSONResponse({"state": "missing", "message": ""}, status_code=404)
        progress = svc(request).leads.progress
        return JSONResponse(
            {
                "state": lead["state"],
                "busy": lead_id in progress,
                "message": progress.get(lead_id, ""),
            }
        )

    @app.get("/leads/{lead_id}/export", response_class=HTMLResponse)
    async def lead_export_page(request: Request, lead_id: int) -> HTMLResponse:
        if get_lead(request, lead_id) is None:
            return not_found(request)
        return export_page(request, [lead_id], f"/leads/{lead_id}")

    @app.post("/leads/{lead_id}/status", response_model=None)
    async def lead_status(request: Request, lead_id: int, status: str = Form(...)) -> Response:
        if status not in LEAD_STATUSES:
            return RedirectResponse(f"/leads/{lead_id}", 303)
        svc(request).conn.execute("UPDATE leads SET status = ? WHERE id = ?", (status, lead_id))
        message = f"Marked as {STATUS_LABELS[status]}."
        return RedirectResponse(_with_notice(f"/leads/{lead_id}", message), 303)

    @app.post("/leads/{lead_id}/retry", response_model=None)
    async def lead_retry(request: Request, lead_id: int) -> Response:
        services = svc(request)
        lead = get_lead(request, lead_id)
        if lead is None:
            return RedirectResponse("/leads", 303)
        if not services.leads.available:
            return RedirectResponse(_with_notice(f"/leads/{lead_id}", services.ai_problem), 303)
        if lead["state"] in {"failed", "declined"} and lead_id not in services.leads.progress:
            try:
                ledger.check_budget(services.conn, load_settings(services.conn).daily_cap_usd)
            except ledger.SpendLimitReached as exc:
                return RedirectResponse(_with_notice(f"/leads/{lead_id}", str(exc)), 303)
            reset(services.conn, lead_id)
            services.leads.start(lead_id)
        return RedirectResponse(f"/leads/{lead_id}", 303)

    def regenerate_problem(request: Request, lead: sqlite3.Row) -> str:
        """Why the lead can't be written again right now, or "" if it can."""
        services = svc(request)
        if not services.leads.available:
            return services.ai_problem
        if lead["state"] != "ready":
            return "That lead isn't finished yet."
        if lead["id"] in services.leads.progress:
            return "Claude is already working on this lead. Try again when it's done."
        try:
            ledger.check_budget(services.conn, load_settings(services.conn).daily_cap_usd)
        except ledger.SpendLimitReached as exc:
            return str(exc)
        return ""

    @app.get("/leads/{lead_id}/regenerate", response_class=HTMLResponse, response_model=None)
    async def lead_regenerate_page(request: Request, lead_id: int) -> Response:
        lead = get_lead(request, lead_id)
        if lead is None:
            return not_found(request)
        back = f"/leads/{lead_id}"
        problem = regenerate_problem(request, lead)
        if problem:
            return RedirectResponse(_with_notice(back, problem), 303)
        draft = (json.loads(lead["body"] or "{}")).get("draft") or {}
        return render(
            request,
            "confirm_regenerate.html",
            lead=lead,
            sources=len(sources_of(svc(request).conn, lead_id)),
            rules=len(draft.get("sigma_rules", [])),
            queries=len(draft.get("xql_queries", [])),
            back=back,
        )

    @app.post("/leads/{lead_id}/regenerate", response_model=None)
    async def lead_regenerate(request: Request, lead_id: int) -> Response:
        lead = get_lead(request, lead_id)
        if lead is None:
            return RedirectResponse("/leads", 303)
        back = f"/leads/{lead_id}"
        problem = regenerate_problem(request, lead)
        if not problem and not svc(request).leads.start_regenerate(lead_id):
            problem = "Claude is already working on this lead. Try again when it's done."
        return RedirectResponse(_with_notice(back, problem) if problem else back, 303)

    @app.get("/leads/{lead_id}/iocs.csv", response_model=None)
    async def lead_iocs_csv(request: Request, lead_id: int) -> Response:
        lead = get_lead(request, lead_id)
        if lead is None:
            return not_found(request)
        body = json.loads(lead["body"] or "{}")
        rows = [IOCRow(**i) for i in body.get("iocs", [])]
        return Response(
            to_csv(rows),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="lead-{lead_id}-iocs.csv"'},
        )

    @app.get("/leads/{lead_id}/{kind}/{index}", response_model=None)
    async def lead_file(request: Request, lead_id: int, kind: str, index: int) -> Response:
        lead = get_lead(request, lead_id)
        if lead is None or kind not in {"sigma", "xql"}:
            return not_found(request)
        draft = json.loads(lead["body"] or "{}").get("draft") or {}
        items = draft.get("sigma_rules" if kind == "sigma" else "xql_queries", [])
        if not 0 <= index < len(items):
            return not_found(request)
        text = items[index]["yaml" if kind == "sigma" else "query"]
        ext = "yml" if kind == "sigma" else "xql"
        name = f"lead-{lead_id}-{kind}-{index + 1}.{ext}"
        return Response(
            text,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    # ---- Settings -------------------------------------------------------------------------

    @app.get("/settings", response_class=HTMLResponse)
    async def settings_page(request: Request, notice: str = "") -> HTMLResponse:
        return settings_view(request, notice=notice)

    def settings_view(
        request: Request, notice: str = "", key_error: str = "", status: int = 200
    ) -> HTMLResponse:
        conn = svc(request).conn
        response = render(
            request,
            "settings.html",
            credential=svc(request).credential,
            key_error=key_error,
            s=load_settings(conn),
            spent=ledger.spent_today(conn),
            usage=ledger.usage_today(conn),
            notice=notice,
            profile_max=PROFILE_MAX_CHARS,
            backups=backup.list_backups(backup.folder_for(svc(request).config.data_dir)),
            backup_folder=backup.folder_for(svc(request).config.data_dir),
            backup_keep=backup.KEEP,
            theme_families=THEME_FAMILIES,
        )
        response.status_code = status
        return response

    @app.post("/settings/key", response_model=None)
    async def settings_key_save(request: Request, api_key: str = Form("")) -> Response:
        services = svc(request)
        busy = _claude_busy(services)
        if busy:
            return settings_view(request, key_error=busy, status=409)
        try:
            key = keystore.clean_key(api_key[:1000])
        except ValueError as exc:
            return settings_view(request, key_error=str(exc), status=400)
        problem = await _check_key(services.config, key)
        if problem:
            return settings_view(request, key_error=problem, status=400)
        try:
            keystore.save_key(key)
        except keystore.KeyStoreError as exc:
            return settings_view(request, key_error=str(exc), status=500)
        await _switch_ai(services)
        log.info("Saved a new Claude API key.")
        message = f"Saved. Hunt Desk now uses your key ending in {keystore.ending(key)}."
        return RedirectResponse(_with_notice("/settings", message), 303)

    @app.post("/settings/key/test")
    async def settings_key_test(request: Request) -> Response:
        services = svc(request)
        credential = services.credential
        if not credential.source:
            message = "There\u2019s no key to test yet. Paste one above."
        else:
            try:
                key = keystore.saved_key() if credential.source == "saved" else None
                problem = await _check_key(services.config, key)
            except keystore.KeyStoreError as exc:
                problem = str(exc)
            what = "the key" if credential.source != "signin" else "your sign-in"
            message = problem or f"It works: Anthropic accepted {what}."
        return RedirectResponse(_with_notice("/settings", message), 303)

    @app.post("/settings/key/remove")
    async def settings_key_remove(request: Request) -> Response:
        services = svc(request)
        busy = _claude_busy(services)
        if busy:
            return RedirectResponse(_with_notice("/settings", busy), 303)
        try:
            keystore.forget_key()
        except keystore.KeyStoreError as exc:
            return RedirectResponse(_with_notice("/settings", str(exc)), 303)
        await _switch_ai(services)
        log.info("Removed the saved Claude API key.")
        now = {
            "env": " Hunt Desk now uses ANTHROPIC_API_KEY.",
            "signin": " Hunt Desk now uses your `ant auth login` sign-in.",
        }.get(services.credential.source, " Scoring and lead writing are off until you add a key.")
        return RedirectResponse(_with_notice("/settings", "Removed the saved key." + now), 303)

    @app.post("/settings/backup")
    async def settings_backup(request: Request) -> Response:
        services = svc(request)
        made = backup.make_backup(services.conn, backup.folder_for(services.config.data_dir))
        log.info("Backed up the database by hand (%d KB)", made.path.stat().st_size // 1024)
        message = f"Backed up. Hunt Desk keeps the newest {backup.KEEP} copies."
        return RedirectResponse(_with_notice("/settings", message), 303)

    @app.post("/settings")
    async def settings_save(
        request: Request,
        profile: str = Form(""),
        auto_triage: bool = Form(False),
        refresh_minutes: int = Form(60),
        window_days: int = Form(30),
        daily_cap_usd: float = Form(5.0),
    ) -> Response:
        save_settings(
            svc(request).conn,
            Settings(
                profile=profile,
                auto_triage=auto_triage,
                refresh_minutes=refresh_minutes,
                window_days=window_days,
                daily_cap_usd=daily_cap_usd,
            ),
        )
        return RedirectResponse(_with_notice("/settings", "Settings saved."), 303)

    return app


IMPORT_EXPIRED = "That import has expired. Choose the file again."


def _feed_titles(conn: sqlite3.Connection) -> list[str]:
    return [r["title"] for r in conn.execute("SELECT title FROM feeds")]


@dataclass(frozen=True)
class GettingStarted:
    """The first-run checklist on News: which of the three setup steps are done."""

    claude: bool
    feeds: bool
    profile: bool
    hidden: bool

    @property
    def can_hide(self) -> bool:
        # Describing your environment is optional, so the list can go once the rest is done.
        return self.claude and self.feeds

    @property
    def show(self) -> bool:
        return not (self.claude and self.feeds and self.profile) and not (
            self.hidden and self.can_hide
        )


def getting_started(services: Services, feed_count: int) -> GettingStarted:
    return GettingStarted(
        claude=services.ai is not None,
        feeds=feed_count > 0,
        profile=bool(load_settings(services.conn).profile.strip()),
        hidden=get_setting(services.conn, "start_hidden", "") == "1",
    )


def import_message(result: ImportResult) -> str:
    def feeds(n: int) -> str:
        return f"{n} feed" if n == 1 else f"{n} feeds"

    def were(n: int) -> str:
        return "was" if n == 1 else "were"

    parts = [f"Added {feeds(result.added)}." if result.added else "No new feeds to add."]
    if result.added_disabled:
        parts.append(
            f"{feeds(result.added_disabled)} with “{DISABLED_MARKER}” in "
            f"{'its' if result.added_disabled == 1 else 'their'} name "
            f"{were(result.added_disabled)} added switched off."
        )
    if result.already_there:
        parts.append(
            f"{feeds(result.already_there)} {were(result.already_there)} already here "
            "and left as they are."
        )
    if result.left_out_total:
        folders = ", ".join(
            f"{folder_label(name)} ({count})" for name, count in result.left_out_by_folder.items()
        )
        parts.append(
            f"Left out {feeds(result.left_out_total)} in folders you didn\u2019t pick: {folders}."
        )
    if result.unreadable:
        parts.append(
            f"Skipped {feeds(result.unreadable)} whose address Hunt Desk couldn\u2019t read."
        )
    if result.added:
        parts.append("Fetching articles now.")
    return " ".join(parts)


def activity(services: Services) -> Activity:
    """What's happening in the background right now, in one plain sentence."""
    refresh = services.refresher.state
    triage = services.triage.state
    writing = len(services.leads.progress)
    if writing == 1:
        only = next(iter(services.leads.progress.values()))
        if only in EXTEND_PROGRESS.values():
            return Activity(True, only)
    if writing:
        noun = "lead" if writing == 1 else f"{writing} leads"
        return Activity(True, f"Claude is writing {'a ' if writing == 1 else ''}{noun}…")
    if refresh.running:
        return Activity(True, "Checking your feeds for new articles…")
    if triage.running:
        if triage.total:
            return Activity(
                True, f"Scoring new articles with Claude… {triage.done} of {triage.total}"
            )
        return Activity(True, "Scoring new articles with Claude…")
    now = datetime.now(UTC)

    def recent(moment: datetime | None) -> bool:
        return moment is not None and (now - moment).total_seconds() < RECENT_REFRESH_SECONDS

    finished = services.leads.recent()
    if finished:
        last = finished[-1]
        return Activity(
            False,
            last.message,
            f"/leads/{last.lead_id}",
            "Open it" if last.ok else "Open the lead",
        )
    parts = []
    if recent(refresh.finished_at):
        parts.append(_status_message(False, refresh.last))
    if recent(triage.finished_at) and triage.message:
        parts.append(triage.message)
    message = " ".join(p for p in parts if p)
    return Activity(
        False, message, "/news" if message else "", "Show the latest news" if message else ""
    )


def _lead_summary(row: sqlite3.Row) -> dict[str, Any]:
    body = json.loads(row["body"] or "{}")
    draft = body.get("draft") or {}
    return {
        "platforms": draft.get("platforms", []),
        "names": draft.get("names", []),
        "hypothesis": draft.get("hypothesis", ""),
        "iocs": len(body.get("iocs", [])),
        "sigma": len(draft.get("sigma_rules", [])),
        "xql": len(draft.get("xql_queries", [])),
    }


def _status_message(running: bool, last: Any) -> str:
    if running:
        return "Checking your feeds for new articles…"
    if last is None:
        return ""
    noun = "article" if last.new_articles == 1 else "articles"
    text = f"Done. {last.new_articles} new {noun} from {last.feeds_checked} feeds."
    if last.feeds_failed:
        text += f" {last.feeds_failed} feeds couldn't be read; see Feeds for details."
    return text


def _query(params: dict[str, Any]) -> str:
    clean = {
        k: ("1" if v is True else v)
        for k, v in params.items()
        if v not in (None, "", False) and not (k == "page" and v == 1)
    }
    return urlencode(clean)


def _with_notice(url: str, message: str) -> str:
    joiner = "&" if "?" in url else "?"
    return f"{url}{joiner}{urlencode({'notice': message})}"


def _parse_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _ago(value: str | None) -> str:
    if not value:
        return "never"
    seconds = (datetime.now(UTC) - _parse_iso(value)).total_seconds()
    if seconds < 90:
        return "just now"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    return "just now"


MODEL_NAMES = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-opus-5": "Claude Opus 5",
    "claude-opus-4-8": "Claude Opus 4.8",
    "claude-haiku-5-5": "Claude Haiku 5.5",
}


def _model_name(model: str) -> str:
    return MODEL_NAMES.get(model, model)


def _day(value: str) -> str:
    moment = _parse_iso(value)
    return f"{moment:%b} {moment.day}, {moment.year}"
