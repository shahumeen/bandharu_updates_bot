"""aiohttp server for the Telegram Mini App.

It runs inside the python-telegram-bot event loop: ``post_init`` starts it and
``post_shutdown`` stops it (both wired up in main.py), so the bot, the
notification jobs and the web app share one process and one database.

Environment:
  WEBAPP_URL   Public HTTPS URL where this server is reachable (e.g. https://myapp.herokuapp.com/).
               When set, the bot's menu button opens the Mini App.
  PORT         Port to listen on (Heroku sets this). Default 8080.
  WEBAPP_HOST  Interface to bind. Default 0.0.0.0.
  WEBAPP_ENABLED  Set to "0" to disable the web server entirely.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

from aiohttp import web

from webapp import data
from webapp.auth import InitDataError, validate_init_data

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
INIT_DATA_HEADER = "X-Telegram-Init-Data"

BOT_TOKEN_KEY = web.AppKey("bot_token", str)
# Typed request key on aiohttp >= 3.14, plain string on older versions
TG_USER_KEY = web.RequestKey("tg_user", dict) if hasattr(web, "RequestKey") else "tg_user"
RUNNER_KEY = "webapp_runner"


def _json(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, dumps=lambda o: json.dumps(o, default=str))


def _error(status: int, code: str) -> web.Response:
    return _json({"error": code}, status=status)


@web.middleware
async def auth_middleware(request: web.Request, handler):
    """Require valid Telegram initData on every /api/ route."""
    if not request.path.startswith("/api/"):
        return await handler(request)
    try:
        fields = validate_init_data(
            request.headers.get(INIT_DATA_HEADER, ""), request.app[BOT_TOKEN_KEY]
        )
    except InitDataError as exc:
        return _error(401, f"unauthorized: {exc}")
    tg_user = fields.get("user")
    if not isinstance(tg_user, dict) or "id" not in tg_user:
        return _error(401, "unauthorized: no user")
    request[TG_USER_KEY] = tg_user
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception:
        log.exception("Mini App API error on %s", request.path)
        return _error(500, "internal_error")


def _int_param(request: web.Request, name: str) -> int:
    try:
        return int(request.match_info[name])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text='{"error":"bad_id"}', content_type="application/json")


async def _run(fn, *args):
    return await asyncio.to_thread(fn, *args)


# -------------------------
# Handlers
# -------------------------
async def index(_request: web.Request) -> web.FileResponse:
    resp = web.FileResponse(STATIC_DIR / "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def health(_request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def me(request: web.Request) -> web.Response:
    return _json(await _run(data.get_me, request[TG_USER_KEY]))


async def update_settings(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except ValueError:
        return _error(400, "bad_json")
    if not isinstance(payload, dict):
        return _error(400, "bad_json")
    return _json(await _run(data.update_settings, request[TG_USER_KEY], payload))


async def add_subscription(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
        kind = payload["type"]
        obj_id = int(payload["id"])
    except (ValueError, KeyError, TypeError):
        return _error(400, "bad_request")
    result = await _run(data.subscribe, request[TG_USER_KEY], kind, obj_id)
    return _json(result, status=200 if result.get("ok") else 400)


async def remove_subscription(request: web.Request) -> web.Response:
    kind = request.match_info["kind"]
    obj_id = _int_param(request, "obj_id")
    result = await _run(data.unsubscribe, request[TG_USER_KEY], kind, obj_id)
    return _json(result, status=200 if result.get("ok") else 400)


async def overview(_request: web.Request) -> web.Response:
    return _json(await _run(data.get_overview))


async def feed(request: web.Request) -> web.Response:
    scope = request.query.get("scope", "mine")
    try:
        limit = int(request.query.get("limit", "50"))
    except ValueError:
        limit = 50
    return _json(await _run(data.get_feed, request[TG_USER_KEY], scope, limit))


async def search(request: web.Request) -> web.Response:
    return _json(await _run(data.search, request.query.get("q", "")))


async def vessel(request: web.Request) -> web.Response:
    result = await _run(data.get_vessel, request[TG_USER_KEY], _int_param(request, "obj_id"))
    return _json(result) if result else _error(404, "not_found")


async def vessel_stats(request: web.Request) -> web.Response:
    result = await _run(data.vessel_stats, _int_param(request, "obj_id"))
    return _json(result) if result is not None else _error(404, "not_found")


async def port(request: web.Request) -> web.Response:
    result = await _run(data.get_port, request[TG_USER_KEY], _int_param(request, "obj_id"))
    return _json(result) if result else _error(404, "not_found")


async def port_stats(request: web.Request) -> web.Response:
    result = await _run(data.port_stats, _int_param(request, "obj_id"))
    return _json(result) if result is not None else _error(404, "not_found")


async def channels(_request: web.Request) -> web.Response:
    return _json(await _run(data.list_channels))


async def popular(_request: web.Request) -> web.Response:
    return _json(await _run(data.get_popular))


async def map_data(request: web.Request) -> web.Response:
    return _json(await _run(data.get_map, request.query.get("range", "today")))


def create_app(bot_token: str) -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    app[BOT_TOKEN_KEY] = bot_token
    app.router.add_get("/", index)
    app.router.add_get("/healthz", health)
    app.router.add_static("/static/", STATIC_DIR, append_version=True)

    app.router.add_get("/api/me", me)
    app.router.add_post("/api/me/settings", update_settings)
    app.router.add_post("/api/subscriptions", add_subscription)
    app.router.add_delete(r"/api/subscriptions/{kind:port|vessel}/{obj_id:\d+}", remove_subscription)
    app.router.add_get("/api/overview", overview)
    app.router.add_get("/api/feed", feed)
    app.router.add_get("/api/search", search)
    app.router.add_get(r"/api/vessels/{obj_id:\d+}", vessel)
    app.router.add_get(r"/api/vessels/{obj_id:\d+}/stats", vessel_stats)
    app.router.add_get(r"/api/ports/{obj_id:\d+}", port)
    app.router.add_get(r"/api/ports/{obj_id:\d+}/stats", port_stats)
    app.router.add_get("/api/channels", channels)
    app.router.add_get("/api/popular", popular)
    app.router.add_get("/api/map", map_data)
    return app


# -------------------------
# PTB lifecycle hooks
# -------------------------
def webapp_url() -> str | None:
    url = (os.getenv("WEBAPP_URL") or "").strip()
    return url or None


async def start_webapp(application) -> None:
    """PTB post_init hook: start the HTTP server and set the bot's menu button."""
    if os.getenv("WEBAPP_ENABLED", "1") == "0":
        print("Mini App web server disabled (WEBAPP_ENABLED=0)", flush=True)
        return

    host = os.getenv("WEBAPP_HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8080"))
    runner = web.AppRunner(create_app(application.bot.token), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    application.bot_data[RUNNER_KEY] = runner
    print(f"Mini App web server listening on {host}:{port}", flush=True)

    url = webapp_url()
    if not url:
        print("WEBAPP_URL not set: menu button not configured", flush=True)
        return
    try:
        from telegram import MenuButtonWebApp, WebAppInfo

        await application.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Open App", web_app=WebAppInfo(url=url))
        )
        print(f"Menu button set to Mini App at {url}", flush=True)
    except Exception as exc:  # never block bot startup on this
        print(f"Could not set Mini App menu button: {exc}", flush=True)


async def stop_webapp(application) -> None:
    """PTB post_shutdown hook."""
    runner = application.bot_data.pop(RUNNER_KEY, None)
    if runner is not None:
        await runner.cleanup()
