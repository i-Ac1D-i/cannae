"""POST /api dispatch: registry + router + response builder.
Ports cannae core/registry.ts + router.ts + builder.ts.

Wire flow: decode Request -> find the populated *Req field -> handler ->
one or more {xxxRsp, protocolId} responses -> wrap in MultipleResponse.
"""
import importlib
import json
import pkgutil
import time
from pathlib import Path

from . import captures, pb_codec, session
from .config import config

# ── protocol_ids maps ───────────────────────────────────────────────────────
_PROTOCOL_IDS = json.loads((Path(__file__).resolve().parent / "protocol_ids.json").read_text("utf-8"))
_BY_NAME = _PROTOCOL_IDS.get("byName", {})
.
PROTOCOL_ID_TO_REQ_NAME: dict[int, str] = {}
# reqName -> {rspName, protocolId}, for the error/echo path.
REQ_TO_RSP: dict[str, dict] = {}
for _rsp_name, _meta in _BY_NAME.items():
    _pid = _meta.get("protocolId")
    _req = _meta.get("reqName")
    if isinstance(_pid, int) and isinstance(_req, str):
        PROTOCOL_ID_TO_REQ_NAME.setdefault(_pid, _req)
        REQ_TO_RSP[_req] = {"rspName": _rsp_name, "protocolId": _pid}

PROTOCOL_ID_TO_REQ_NAME.setdefault(215, "getLeadershipPointInfo")
REQ_TO_RSP.setdefault("getLeadershipPointInfo", {
    "rspName": "getLeadershipPointInfo",
    "protocolId": 215,
})
# getDeletedUserGiftHistoryReq rides on protocolId=534 but the rsp slot is 354.
PROTOCOL_ID_TO_REQ_NAME.setdefault(534, "getDeletedUserGiftHistoryReq")

# ── logging ─────────────────────────────────────────────────────────────────
_TRACE_LOG = Path(config.paths.logs_dir) / "api_trace.log"
_TRACE_LOG.parent.mkdir(parents=True, exist_ok=True)


def _trace(line: str) -> None:
    with _TRACE_LOG.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")


# ── handler registry ────────────────────────────────────────────────────────
_registry: dict[str, callable] = {}


def handler(req_field: str):
    """Decorator: register `fn` as the handler for a *Req field name."""
    def deco(fn):
        _registry[req_field] = fn
        return fn
    return deco


def get_handler(req_field: str):
    return _registry.get(req_field)


def load_handlers() -> None:
    """Import every module under loh_server.handlers so their @handler
    decorators populate the registry."""
    from . import handlers as handlers_pkg
    for mod in pkgutil.iter_modules(handlers_pkg.__path__):
        importlib.import_module(f"loh_server.handlers.{mod.name}")
    print(f"\n[dispatch] {len(_registry)} handlers registered: "
          f"{', '.join(sorted(_registry))}\n")


# ── response builder (builder.ts) ───────────────────────────────────────────
def build_multiple_response(request: dict, responses: list[dict], session_id: str) -> bytes:
    session.validate_and_rotate(session_id, (request.get("ticket") or {}).get("ticket"))
    seq = request.get("seqNo", 0)
    proto_ver = request.get("protocolVersion")

    payload = {
        "responses": [
            {"protocolVersion": proto_ver, "reqSeqNo": seq, "result": "ResultOk", **r}
            for r in responses
        ],
        "reqSeqNo": seq,
        "nextTicketNo": session.next_ticket(session_id),
    }
    return pb_codec.encode_multiple_response(payload)


def _fallback_response(request: dict, req_field: str | None, protocol_id, session_id: str) -> bytes:
    """No explicit handler: try a capture replay for allowlisted display
    protocols, else the empty-*Rsp envelope. A replay that fails to re-encode
    (e.g. a capture carrying a renamed combat enum value) degrades to empty."""
    rsp_pid = None
    if req_field and req_field in REQ_TO_RSP:
        rsp_pid = REQ_TO_RSP[req_field]["protocolId"]
    elif isinstance(protocol_id, int):
        rsp_pid = protocol_id
    rep = captures.get_replayable(rsp_pid)
    if rep is not None:
        try:
            out = build_multiple_response(request, [rep], session_id)
            msg = f"[{session_id}] REPLAY {req_field or protocol_id} -> rsp.protocolId={rsp_pid}"
            print(msg)
            _trace(msg)
            return out
        except Exception as e:  # noqa: BLE001
            print(f"[{session_id}] replay encode failed rsp={rsp_pid}: {e}; empty envelope")
    return build_error_response(request, session_id)


def build_error_response(request: dict, session_id: str) -> bytes:
    """Two failure modes (unknown *Req / no handler). The response must still
    carry the matching inner *Rsp slot (even empty) — the client reflects the
    rsp field on every response and NREs if it's null."""
    req_field = next((k for k in (request or {}) if k.endswith("Req") or k.startswith("req")), None)
    meta = REQ_TO_RSP.get(req_field) if req_field else None

    if not meta:
        return build_multiple_response(
            request, [{"protocolId": (request or {}).get("protocolId", 0), "result": "ResultOk"}],
            session_id)

    body = {"protocolId": meta["protocolId"], "result": "ResultOk", meta["rspName"]: {}}
    return build_multiple_response(request, [body], session_id)


# ── router (router.ts) ──────────────────────────────────────────────────────
def route_request(raw: bytes, session_id: str) -> bytes:
    decoded = pb_codec.decode_request(raw)
    protocol_id = decoded.get("protocolId")
    seq_no = decoded.get("seqNo")

    req_field = next((k for k in decoded if k.endswith("Req") or k.startswith("req")), None)
    if not req_field and isinstance(protocol_id, int):
        req_field = PROTOCOL_ID_TO_REQ_NAME.get(protocol_id)

    if not req_field:
        msg = (f"[{session_id}] No *Req field found — protocolId={protocol_id} "
               f"seqNo={seq_no} keys={','.join(decoded)}")
        print(msg)
        _trace(msg)
        return _fallback_response(decoded, None, protocol_id, session_id)

    fn = get_handler(req_field)
    if not fn:
        msg = f"[{session_id}] NO_HANDLER {req_field} protocolId={protocol_id} seqNo={seq_no}"
        print(msg)
        _trace(msg)
        return _fallback_response(decoded, req_field, protocol_id, session_id)

    result = fn(decoded)
    responses = result if isinstance(result, list) else [result]
    resp_ids = ",".join(str(r.get("protocolId", "MISSING")) for r in responses)
    msg = (f"[{session_id}] {req_field} protocolId={protocol_id} seqNo={seq_no} "
           f"-> rsp.protocolId=[{resp_ids}]")
    print(msg)
    _trace(msg)
    return build_multiple_response(decoded, responses, session_id)
