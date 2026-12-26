import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select
from starlette.middleware.sessions import SessionMiddleware

from core.config import Settings
from database.database import Database
from database.models import Delivery, Route, Source
from schemas.domain import RouteInput, SourceInput
from services.checko_service import CheckoService
from services.demo import DemoChecko, DemoDestinations, DemoSheets
from services.destinations import Destinations
from services.google_sheets import GoogleSheets
from services.orchestrator import Orchestrator

TEMPLATES = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES))


async def seed(database):
    async with database.sessions() as session:
        if await session.scalar(select(func.count()).select_from(Source)):
            return
        source = Source(
            name="Демо · входящие лиды", sheet_id="demo-source", worksheet="Лиды"
        )
        session.add(source)
        await session.flush()
        for kind, name, checko in [
            ("google_sheet", "Google Sheets · выгрузка", False),
            ("bitrix", "Bitrix24 · сделки", True),
            ("recrutcrm", "RecrutCRM · входящие", False),
            ("callresult", "CallResult · обзвон", False),
        ]:
            config = {"sheet_id": "demo-output"} if kind == "google_sheet" else {}
            if kind == "bitrix":
                config = {"entity": "deal", "category_id": 0, "stage_id": "NEW"}
            session.add(
                Route(
                    source_id=source.id,
                    name=name,
                    kind=kind,
                    config=config,
                    checko=checko,
                )
            )
        await session.commit()


def create_app(settings=None):
    settings = (settings or Settings()).validate_runtime()
    database = Database(settings.database_url)
    sheets = (
        DemoSheets()
        if settings.demo_mode
        else GoogleSheets(settings.google_credentials_file)
    )
    destinations = (
        DemoDestinations(sheets)
        if settings.demo_mode
        else Destinations(settings, sheets)
    )
    checko = (
        DemoChecko() if settings.demo_mode else CheckoService(settings.checko_api_key)
    )
    runner = Orchestrator(database, sheets, destinations, checko)

    async def timer(app):
        while True:
            await asyncio.sleep(settings.scheduler_interval_seconds)
            if app.state.scheduler_enabled:
                try:
                    await runner.run()
                except Exception:
                    # No tracebacks containing request payloads or credential-bearing URLs.
                    from core.logger import logger

                    logger.error("Scheduled processing failed; inspect delivery states")

    @asynccontextmanager
    async def lifespan(app):
        await database.initialize()
        await runner.recover()
        if settings.demo_mode:
            await seed(database)
        task = asyncio.create_task(timer(app))
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await database.close()

    app = FastAPI(
        title="GTC Lead Router",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        https_only=settings.secure_cookies,
        same_site="strict",
        max_age=28800,
    )
    app.state.database, app.state.runner = database, runner
    app.state.scheduler_enabled = False
    app.state.settings = settings

    @app.middleware("http")
    async def browser_security(request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return Response(status_code=403)
            if request.headers.get("sec-fetch-site") == "cross-site":
                return Response(status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    async def require_admin(request: Request):
        if not request.session.get("admin"):
            raise HTTPException(401, "Sign in required")

    @app.get("/health")
    async def health():
        async with database.sessions() as session:
            await session.execute(select(1))
        return {"status": "ok", "mode": "demo" if settings.demo_mode else "live"}

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        return templates.TemplateResponse(
            request=request, name="login.html", context={"demo": settings.demo_mode}
        )

    @app.post("/login")
    async def login(request: Request):
        body = await request.json()
        if not secrets.compare_digest(
            str(body.get("password", "")).encode(), settings.admin_password.encode()
        ):
            raise HTTPException(401, "Неверный пароль")
        request.session.clear()
        request.session["admin"] = True
        return {"ok": True}

    @app.post("/logout")
    async def logout(request: Request):
        request.session.clear()
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(request: Request):
        if not request.session.get("admin"):
            return RedirectResponse("/login", status_code=303)
        return templates.TemplateResponse(
            request=request, name="dashboard.html", context={"demo": settings.demo_mode}
        )

    @app.get("/assets/theme.css")
    async def theme():
        return Response((TEMPLATES / "theme.css").read_text(), media_type="text/css")

    @app.get("/api/state", dependencies=[Depends(require_admin)])
    async def state():
        async with database.sessions() as session:
            sources = (await session.scalars(select(Source).order_by(Source.id))).all()
            routes = (await session.scalars(select(Route).order_by(Route.id))).all()
            deliveries = (
                await session.scalars(
                    select(Delivery)
                    .order_by(Delivery.updated_at.desc(), Delivery.id.desc())
                    .limit(100)
                )
            ).all()
            counts = dict(
                (
                    await session.execute(
                        select(Delivery.status, func.count()).group_by(Delivery.status)
                    )
                ).all()
            )
            return {
                "sources": [
                    {
                        "id": s.id,
                        "name": s.name,
                        "sheet_id": s.sheet_id,
                        "worksheet": s.worksheet,
                        "active": s.active,
                    }
                    for s in sources
                ],
                "routes": [
                    {
                        "id": r.id,
                        "source_id": r.source_id,
                        "name": r.name,
                        "kind": r.kind,
                        "active": r.active,
                        "checko": r.checko,
                        "config": r.config,
                    }
                    for r in routes
                ],
                "deliveries": [
                    {
                        "id": d.id,
                        "route_id": d.route_id,
                        "phone": d.phone_mask,
                        "status": d.status,
                        "attempts": d.attempts,
                        "error": d.error,
                    }
                    for d in deliveries
                ],
                "counts": counts,
                "last_run": runner.last_run,
                "busy": runner.lock.locked(),
                "scheduler": app.state.scheduler_enabled,
                "demo": settings.demo_mode,
            }

    @app.post("/api/run", dependencies=[Depends(require_admin)])
    async def run():
        return await runner.run()

    @app.post("/api/scheduler", dependencies=[Depends(require_admin)])
    async def scheduler(request: Request):
        body = await request.json()
        if not isinstance(body.get("enabled"), bool):
            raise HTTPException(422, "enabled must be boolean")
        app.state.scheduler_enabled = body["enabled"]
        return {"enabled": app.state.scheduler_enabled}

    async def exclusive_edit():
        if runner.lock.locked():
            raise HTTPException(409, "Wait until the current run finishes")
        await runner.lock.acquire()
        try:
            yield
        finally:
            runner.lock.release()

    @app.post(
        "/api/sources", dependencies=[Depends(require_admin), Depends(exclusive_edit)]
    )
    async def save_source(data: SourceInput):
        async with database.sessions() as session:
            item = Source(**data.model_dump())
            session.add(item)
            await session.commit()
            return {"id": item.id}

    @app.post(
        "/api/routes", dependencies=[Depends(require_admin), Depends(exclusive_edit)]
    )
    async def save_route(data: RouteInput):
        async with database.sessions() as session:
            if not await session.get(Source, data.source_id):
                raise HTTPException(404, "Source not found")
            source = await session.get(Source, data.source_id)
            if (
                data.kind == "google_sheet"
                and data.config["sheet_id"] == source.sheet_id
                and data.config.get("worksheet", "Лиды") == source.worksheet
            ):
                raise HTTPException(
                    422, "Source and destination worksheets must differ"
                )
            route = Route(**data.model_dump())
            session.add(route)
            await session.commit()
            return {"id": route.id}

    @app.post(
        "/api/routes/{route_id}/toggle",
        dependencies=[Depends(require_admin), Depends(exclusive_edit)],
    )
    async def toggle_route(route_id: int):
        async with database.sessions() as session:
            route = await session.get(Route, route_id)
            if not route:
                raise HTTPException(404, "Route not found")
            route.active = not route.active
            await session.commit()
            return {"active": route.active}

    @app.post(
        "/api/deliveries/{delivery_id}/resolve",
        dependencies=[Depends(require_admin), Depends(exclusive_edit)],
    )
    async def resolve(delivery_id: int, request: Request):
        action = (await request.json()).get("action")
        if action not in {"confirmed_sent", "confirmed_absent"}:
            raise HTTPException(422, "Confirm the destination outcome first")
        async with database.sessions() as session:
            item = await session.get(Delivery, delivery_id)
            if item is None or item.status != "uncertain":
                raise HTTPException(409, "Only uncertain deliveries can be reconciled")
            item.status = "sent" if action == "confirmed_sent" else "failed"
            item.error = "manually_reconciled"
            await session.commit()
            return {"status": item.status}

    @app.post(
        "/api/demo/reset",
        dependencies=[Depends(require_admin), Depends(exclusive_edit)],
    )
    async def reset():
        if not settings.demo_mode:
            raise HTTPException(404)
        async with database.sessions() as session:
            for model in (Delivery, Route, Source):
                await session.execute(delete(model))
            await session.commit()
        sheets.__init__()
        destinations.__init__(sheets)
        runner.last_run = None
        await seed(database)
        return {"ok": True}

    return app
