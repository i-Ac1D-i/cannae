"""aiohttp bootstrap: HTTP + WebSocket on one port. Ports cannae src/server.ts."""
from aiohttp import web

from . import chat_socketio, dispatch, routes, store
from .config import config


def build_app() -> web.Application:
    app = web.Application(middlewares=[web.normalize_path_middleware(append_slash=False, merge_slashes=True), routes._request_log_mw], client_max_size=10 * 1024 * 1024)
    routes.add_routes(app)
    chat_socketio.attach(app)
    return app


def main() -> None:
    store.init_db()        
    dispatch.load_handlers()  
    app = build_app()
    port = config.server.http_port
    print(f"Server listening on :{port} (HTTP+WS) | advertised {config.advertised.host}:{port}")
    web.run_app(app, host="0.0.0.0", port=port, print=None)


if __name__ == "__main__":
    main()
