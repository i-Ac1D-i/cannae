"""HTTP + Gamebase-WebSocket routes. Ports cannae routes/conninfo.ts,
launching.ts, cdn/manifest.ts, cdn/cdnManager.ts, websocket.ts.

The /ws + /v1/api/conninfo + /launching/* handlers are the standalone
"Gamebase replacement": the client, after the APK patch redirects the launching
URL and Gamebase gateway to this host, talks only to us — nothing reaches NHN.
"""
import copy
import json
import time
from pathlib import Path

from aiohttp import web

from . import pb_codec, store
from .config import config

_ADVERTISED_URL = f"http://{config.advertised.host}:{config.server.http_port}"
_LOGS = Path(config.paths.logs_dir)
_LOGS.mkdir(parents=True, exist_ok=True)
_CDN_ROOT = Path(config.paths.cdn_dir) / "assets"
_CDN_META = Path(config.paths.cdn_dir) / "meta"
_MANIFEST_PATH = Path(config.paths.cdn_dir) / config.paths.cdn_manifest_file


def _log(name: str, line: str) -> None:
    with (_LOGS / name).open("a", encoding="utf-8") as f:
        f.write(line if line.endswith("\n") else line + "\n")


def _inbound_base(request: web.Request) -> str:
    return f"{request.scheme}://{request.host}"


# ── conninfo ────────────────────────────────────────────────────────────────
_CONNINFO_TEMPLATE = {
    "data": {"data_version": {"url": "https://gms-api.clovergames.io/v1/api/cdn/manifest", "version": 4540}},
    "data_protection": {"age": 13, "type": "CCPA"},
    "default_lang": "EN",
    "market_meta": {
        "board_server_url": "https://board.clovergames.io/v1/u-api/",
        "community_url": "https://blog.lordofheroes.com",
        "maintenance_end_time": "2026_03_10_16_00",
        "maintenance_gmt": "9",
        "maintenance_start_time": "2026_03_10_11_00",
    },
    "market_url": "https://play.google.com/store/apps/details?id=com.clovergames.lordofheroes",
    "meta": {"use_checksum_ignore": "true", "use_diff_patch": "true"},
    "msg": "",
    "privacy": {"html_url": "https://cdn.clovergames.io/production/policy/privacy/100/EN/a8b8f9f4-e371-4679-95db-e1d68e29d1f3/v4/privacy.html",
                "url": "https://cdn.clovergames.io/production/policy/privacy/100/EN/a8b8f9f4-e371-4679-95db-e1d68e29d1f3/v4/privacy.txt", "ver": 4},
    "privacy_policy": {"html_url": "https://cdn.clovergames.io/page/en/privacypolicy.html",
                       "url": "https://cdn.clovergames.io/page/en/privacypolicy.html", "ver": 1},
    "server_type": 9,
    "state": 0,
    "terms": {"html_url": "https://cdn.clovergames.io/production/policy/terms/100/EN/11b41a72-0f05-47c4-82d3-634d42d28d65/v6/tos.html",
              "url": "https://cdn.clovergames.io/production/policy/terms/100/EN/11b41a72-0f05-47c4-82d3-634d42d28d65/v6/tos.txt", "ver": 6},
    "transfer_privacy": {"html_url": "", "url": "", "ver": "1"},
    "update_url": "https://play.google.com/store/apps/details?id=com.clovergames.lordofheroes",
    "url": ["https://gms-api.clovergames.io"],
}


async def conninfo(request: web.Request) -> web.Response:
    _log("conninfo.log", f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] CONNINFO {request.method} "
                         f"{_inbound_base(request)}{request.rel_url} UA={request.headers.get('user-agent')}")
    api_base = _inbound_base(request)
    body = copy.deepcopy(_CONNINFO_TEMPLATE)
    body["data"]["data_version"]["url"] = f"{api_base}/v1/api/cdn/manifest"
    body["url"] = [api_base]
    return web.json_response(body)


# ── launching (HTTP fallback; the WS getLaunching is the primary path) ──────
_LAUNCHING_TEMPLATE = {
    "header": {"resultCode": 0, "resultMessage": "SUCCESS", "isSuccessful": True},
    "launching": {
        "status": {"code": 200, "message": "ok"},
        "app": {
            "accessInfo": {"serverAddress": "", "csInfo": ""},
            "relatedUrls": {"termsUrl": "https://cdn.clovergames.io/page/en/tos.html",
                            "csUrl": "", "punishRuleUrl": "", "personalInfoCollectionUrl": ""},
            "install": {"url": "https://play.google.com/store/apps/details?id=com.clovergames.lordofheroes"},
            "idP": {},
            "login": {"gamebaseUrl": _ADVERTISED_URL},
            "typeCode": "NORMAL",
        },
        "maintenance": None,
        "notice": None,
    },
    "tcProduct": [{"appKey": "", "strAppKey": "", "productId": 4, "lastUpdated": 0,
                   "serviceStatus": 2, "updateDate": "2024-01-01"}],
}


async def launching(request: web.Request) -> web.Response:
    _log("launching.log", f"[Launching] {time.strftime('%Y-%m-%dT%H:%M:%S')} {request.method} {request.rel_url}")
    api_base = _inbound_base(request)
    body = copy.deepcopy(_LAUNCHING_TEMPLATE)
    body["launching"]["app"]["accessInfo"]["serverAddress"] = api_base
    body["launching"]["app"]["login"]["gamebaseUrl"] = api_base
    return web.json_response(body)


# ── cdn manifest + static ───────────────────────────────────────────────────
_EXTERNAL_CDN_HOSTS = ["https://gms-api.clovergames.io", "https://cannae-cdn.clovergames.io"]
_manifest_cache: str | None = None


async def cdn_manifest(request: web.Request) -> web.Response:
    global _manifest_cache
    if _manifest_cache is None:
        _manifest_cache = _MANIFEST_PATH.read_text(encoding="utf-8")
    inbound = _inbound_base(request)
    body = _manifest_cache
    for host in _EXTERNAL_CDN_HOSTS:
        body = body.replace(host, inbound)
    return web.Response(text=body, content_type="application/json")


async def cdn_static(request: web.Request) -> web.StreamResponse:
    tail = request.match_info.get("tail", "")
    target = (_CDN_ROOT / tail).resolve()
    # path-traversal guard: resolved file must stay under assets/
    if _CDN_ROOT.resolve() not in target.parents and target != _CDN_ROOT.resolve():
        return web.Response(status=404, text="not found")
    if not target.is_file():
        print(f"[cdn] 404 miss: {tail}")
        return web.Response(status=404, text="not found")

    headers = {}
    base_name = Path(tail).name.split(".")[0]
    header_file = _CDN_META / f"{base_name}.headers.json"
    if header_file.is_file():
        try:
            for k, v in json.loads(header_file.read_text(encoding="utf-8")).items():
                if isinstance(v, str):
                    headers[k] = v
        except Exception as e:
            print(f"[cdn] failed to load headers for {base_name}: {e}")
    return web.FileResponse(target, headers=headers)


# ── POST /api (game binary protocol) ────────────────────────────────────────
async def api(request: web.Request) -> web.Response:
    from . import dispatch  # late import: handlers must be registered first
    body = await request.read()
    peer = request.transport.get_extra_info("peername") if request.transport else None
    session_id = f"{peer[0]}:{peer[1]}" if peer else (request.remote or "unknown")
    try:
        resp = dispatch.route_request(body, session_id)
        return web.Response(body=resp, content_type="application/octet-stream")
    except Exception as e:  # noqa: BLE001
        print(f"[{session_id}] Unhandled error: {e!r}")
        import traceback
        traceback.print_exc()
        return web.Response(status=500)


# ── Gamebase WebSocket (/ws) ────────────────────────────────────────────────
def _ws_log(msg: str) -> None:
    print(f"[WS] {msg}")
    _log("websocket.log", f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}")


def _parse_payload(raw):
    if not isinstance(raw, str):
        return raw or {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _success_header(tx_id: str) -> dict:
    return {"header": {"isSuccessful": True, "resultCode": 0, "resultMessage": "Success", "transactionId": tx_id}}


def _status_response(tx_id: str) -> dict:
    return {**_success_header(tx_id), "launching": {"status": {"code": 200, "message": "ok"}}}


def _launching_response(tx_id: str) -> dict:
    return {
        **_success_header(tx_id),
        "launching": {
            "status": {"code": 200, "message": "ok"},
            "app": {
                "accessInfo": {"serverAddress": _ADVERTISED_URL, "csInfo": ""},
                "install": {"url": "market://details?id=com.clovergames.lordofheroes"},
                "login": {"gamebaseUrl": _ADVERTISED_URL},
                "relatedUrls": {"termsUrl": "https://cdn.clovergames.io/page/en/tos.html",
                                "csUrl": "", "punishRuleUrl": "", "personalInfoCollectionUrl": ""},
                "idP": {"guest": {"clientId": "loh-guest"}, "google": {"clientId": "loh-google"},
                        "facebook": {"clientId": "loh-facebook"}, "appleid": {"clientId": "loh-appleid"}},
                "typeCode": "REAL",
                "language": {"defaultLanguage": "en"},
                "customerService": {}, "termsService": {},
            },
            "tcgbClient": {"stability": {"appKey": "dummy"},
                           "forceRemoteSettings": {"log": {"appKeyIndicator": "dummy", "appKeyLog": "dummy"}}},
            "maintenance": None, "notice": None,
        },
        "tcProduct": {"gamebase": {"appKey": "dummy", "strAppKey": "dummy"},
                      "iap": {"appKey": "dummy", "strAppKey": "dummy"},
                      "push": {"appKey": "dummy"}},
        "tcIap": [{"id": "GG", "name": "Google Play", "storeCode": "GG"}],
    }


def _member_block(user: dict, idp_code: str, idp_user_key: str, create_sec: int, now_sec: int) -> dict:
    return {
        "member": {
            "userId": user["user_id"], "appId": "com.clovergames.lordofheroes", "valid": "Y",
            "regDate": create_sec, "lastLoginDate": now_sec,
            "accessToken": user["access_token"], "accessTokenSecret": user["access_token_secret"],
            "authList": [{"idPCode": idp_code, "userId": idp_user_key,
                          "authKey": user["access_token_secret"], "authSystem": "gamebase", "regDate": create_sec}],
        },
        "token": {"accessToken": user["access_token"], "accessTokenSecret": user["access_token_secret"]},
        "tokenInfo": {"accessToken": user["access_token"], "accessTokenSecret": user["access_token_secret"],
                      "idPCode": idp_code, "regDate": create_sec},
    }


def _idp_login_response(tx_id: str, req: dict) -> dict:
    payload = _parse_payload(req.get("payload"))
    idp_code = (payload.get("idPInfo") or {}).get("idPCode") or "guest"
    idp_user_key = ((payload.get("member") or {}).get("uuid")
                    or (payload.get("member") or {}).get("deviceKey") or "unknown-guest")
    if idp_user_key == "unknown-guest":
        _ws_log("WARNING: no stable idp key in idPLogin payload; all guests share one row")

    now = store.now_ms()
    user = store.find_by_idp(idp_code, idp_user_key)
    if not user and idp_code == "guest" and config.dev.reuse_latest_guest_on_uuid_mismatch:
        user = store.find_most_recent_guest()
        if user:
            store.set_idp_user_key(user["user_id"], idp_user_key)
            user["idp_user_key"] = idp_user_key
            _ws_log(f"idPLogin: adopted guest user_id={user['user_id']} (uuid mismatch); key rewritten")
    if not user:
        user = store.create_user(idp_code, idp_user_key)
        _ws_log(f"idPLogin: created user_id={user['user_id']} idp={idp_code} key={idp_user_key}")
    else:
        store.touch_last_login(user["user_id"], now)
        _ws_log(f"idPLogin: returning user_id={user['user_id']} idp={idp_code} key={idp_user_key}")

    # Gamebase regDate/lastLoginDate are epoch SECONDS (client passes them to a
    # unix-seconds helper; ms overflows DateTime and hangs the loader).
    return {**_success_header(tx_id),
            **_member_block(user, idp_code, idp_user_key, user["create_date"] // 1000, now // 1000)}


def _token_login_response(tx_id: str, req: dict) -> dict:
    payload = _parse_payload(req.get("payload"))
    access_token = ((payload.get("tokenInfo") or {}).get("accessToken")
                    or (payload.get("token") or {}).get("accessToken")
                    or (payload.get("member") or {}).get("accessToken")
                    or payload.get("accessToken"))
    if not access_token:
        _ws_log("tokenLogin: no accessToken in request")
        return {"header": {"isSuccessful": False, "resultCode": 3201,
                           "resultMessage": "tokenLogin failed: missing token", "transactionId": tx_id}}

    user = store.find_by_access_token(access_token)
    if not user:
        _ws_log(f"tokenLogin: unknown token {access_token[:16]}...")
        return {"header": {"isSuccessful": False, "resultCode": 3201,
                           "resultMessage": "tokenLogin failed: token unknown", "transactionId": tx_id}}

    now = store.now_ms()
    store.touch_last_login(user["user_id"], now)
    _ws_log(f"tokenLogin: returning user_id={user['user_id']}")
    return {**_success_header(tx_id),
            **_member_block(user, user["idp_code"], user["idp_user_key"],
                            user["create_date"] // 1000, now // 1000)}


def handle_ws_frame(raw: str) -> dict:
    try:
        msg = json.loads(raw)
    except Exception:
        _ws_log(f"Invalid JSON: {raw[:200]}")
        return {}
    api_id = msg.get("apiId", "unknown")
    tx_id = (msg.get("headers") or {}).get("X-TCGB-Transaction-Id", "")
    _ws_log(f"apiId={api_id} txId={tx_id}")

    if api_id == "getLaunching":
        return _launching_response(tx_id)
    if api_id == "getLaunchingStatus":
        return _status_response(tx_id)
    if api_id == "idPLogin":
        return _idp_login_response(tx_id, msg)
    if api_id == "tokenLogin":
        return _token_login_response(tx_id, msg)
    if api_id == "heartbeat":
        return _success_header(tx_id)
    if api_id == "getGamebaseProducts":
        return {
            **_success_header(tx_id),
            "message": [],
            "products": [],
            "tcProduct": [],
        }
    if api_id in ("setUserMeta", "getUserMeta", "removeUserMeta"):
        return {**_success_header(tx_id), "metaData": {}}
    _ws_log(f"Unknown apiId: {api_id}")
    return _success_header(tx_id)


async def ws_gamebase(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    _ws_log(f"Connection from {request.remote}")
    async for msg in ws:
        if msg.type == web.WSMsgType.TEXT:
            response = handle_ws_frame(msg.data)
            out = json.dumps(response)
            api_id = "?"
            try:
                api_id = json.loads(msg.data).get("apiId", "?")
            except Exception:
                pass
            _ws_log(f"Responding ({len(out)} bytes) for apiId={api_id}")
            await ws.send_str(out)
        elif msg.type == web.WSMsgType.ERROR:
            _ws_log(f"WS error: {ws.exception()}")
    _ws_log("Disconnected")
    return ws


# ── board / notice / promotion HTTP stubs ───────────────────────────────────
# RequestNoticeManager (GMPL banners, shop promos, title images, Avalon Times)
# GETs board endpoints. 404 HTML -> Json deserialize null -> NullReferenceException
# in CallCallback. Empty-but-valid envelope stops the NRE so the lobby stays up.
_EMPTY_BOARD_POSTS = {
    "result": "ok",
    "code": 0,
    "data": {
        "count": 0,
        "data": {"posts": []},
    },
}


async def board_api(request: web.Request) -> web.Response:
    tail = request.match_info.get("tail", request.path)
    print(f"[board] {request.method} {request.rel_url} (empty posts envelope)")
    return web.json_response(_EMPTY_BOARD_POSTS)


async def empty_json_list(request: web.Request) -> web.Response:
    """Catch-all for unknown GMS/notice GETs redirected to us by the APK patch."""
    return web.json_response(_EMPTY_BOARD_POSTS)


# ── route registration ──────────────────────────────────────────────────────
@web.middleware
async def _request_log_mw(request: web.Request, handler):
    _log("all_requests.log",
         f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {request.method} {request.rel_url} from {request.remote}")

    print(f"\n{'='*70}")
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {request.method} {request.rel_url} from {request.remote}")
    for k, v in request.headers.items():
        print(f"    {k}: {v}")
    if request.can_read_body:
        body = await request.read()
        if body and request.path == "/api":
            try:
                decoded = pb_codec.decode_request(body)
                print(f"    body[{len(body)}] proto: {json.dumps(decoded, ensure_ascii=False)}")
            except Exception as e:
                print(f"    body[{len(body)}] <protobuf decode failed: {e!r}> hex: {body[:256].hex()}")
        elif body:
            try:
                text = body.decode('utf-8')
                try:
                    text = json.dumps(json.loads(text), ensure_ascii=False)
                except json.JSONDecodeError:
                    pass
                print(f"    body[{len(body)}]: {text[:2000]}")
            except UnicodeDecodeError:
                print(f"    body[{len(body)}] hex: {body[:256].hex()}")

    resp = await handler(request)
    print(f"    -> {getattr(resp, 'status', '?')}")
    if request.path == "/api" and getattr(resp, "body", None):
        try:
            decoded = pb_codec.decode_multiple_response(resp.body)
            print(f"    resp proto: {json.dumps(decoded, ensure_ascii=False)}")
        except Exception as e:
            print(f"    resp <protobuf decode failed: {e!r}>")
    return resp


def add_routes(app: web.Application) -> None:
    # /v1/api/... and the /v1//v1/api/... double-prefix variant (metadata URL patching).
    app.router.add_get("/v1/api/conninfo", conninfo)
    app.router.add_get("/v1//v1/api/conninfo", conninfo)
    app.router.add_get("/v1/api/cdn/manifest", cdn_manifest)
    app.router.add_get("/v1//v1/api/cdn/manifest", cdn_manifest)
    app.router.add_get("/launching/{tail:.*}", launching)
    app.router.add_get("/cdn/{tail:.*}", cdn_static)
    # Board / notice API (userLogin serverConfig.boardServer + RequestNoticeManager)
    app.router.add_route("*", "/board/{tail:.*}", board_api)
    app.router.add_get("/posts", board_api)
    app.router.add_get("/topposts", board_api)
    app.router.add_get("/v1/u-api/{tail:.*}", board_api)
    app.router.add_get("/v1/api/notice/{tail:.*}", empty_json_list)
    app.router.add_get("/v1/api/promotion/{tail:.*}", empty_json_list)
    app.router.add_post("/api", api)
    app.router.add_get("/ws", ws_gamebase)
