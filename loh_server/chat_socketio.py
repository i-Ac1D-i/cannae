"""Chat transport — LOGGING STUB, not a real implementation.

userLoginRsp.serverConfig.chatServer points the client at
`/chat/socket.io/`; ChatNetworkManager (Cannae.Chat namespace, Best HTTP
SocketManager) connects here on a wire completely separate from the
protobuf /api channel. Confirmed via a live capture:

    GET /chat/socket.io/?EIO=4&transport=websocket   (direct-to-websocket,
        no prior polling handshake — Best HTTP skips that step)
    <client, immediately after the Engine.IO OPEN, no Socket.IO CONNECT
     packet ("0…") in between>
    2["join", "{\"gameCode\":\"cannae\",\"roomType\":\"channel\",
       \"langCode\":\"FR\",\"channel\":0,\"userId\":\"1471073937\",
       \"userName\":\"blizz_test\",\"userMeta\":\"{...nested JSON string...}\"}"]

Best HTTP's Socket.IO client never sends the spec's namespace-CONNECT packet
(type "0") before emitting events — it treats the Engine.IO transport being
open as ready-to-go. python-socketio's AsyncServer enforces spec-compliant
CONNECT-before-EVENT and rejects this ("sid is not connected to namespace
/"), so this uses python-engineio's AsyncServer directly (one layer lower,
no Socket.IO namespace bookkeeping) and hand-parses the Socket.IO packet
framing (`<type>[<json array>]`, no namespace prefix — matches what's
actually on the wire above) instead of fighting python-socketio's client
assumptions.

Every parsed event still gets logged (nested JSON-string args get one extra
decode pass for readability) so anything not yet handled is visible on the
next capture.

"join" now gets a real response, built from dump.cs's actual field-level
class declarations (not guessed names) — Cannae.Chat.ReqJoin matches the
captured request byte-for-byte (gameCode/roomType/langCode/channel/userId/
userName/userMeta), and RspRoomInfo{roomId,roomType,langCode,channel} /
RspUserInfo{userId,userName,userLv,meta} are the response DTOs
ChatDataManager.UpdateRoomInfo(roomType, RspRoomInfo, RspUserInfo) takes —
3 positional params, mirroring Socket.IO's multi-arg emit and the
`object[] args` shape OnChatJoin(Socket, Packet, object[]) receives them in.
The *envelope* (event name "join" reused for the reply, 3 bare positional
args, no wrapper object) is the one part inferred rather than read directly
— dump.cs has no method bodies, so this is the best-evidence hypothesis to
test next, not a confirmed shape. Read the next capture for the client's
reaction (accepted vs. NRE vs. silently ignored) before assuming it's right.
"""
import json

import engineio

eio = engineio.AsyncServer(async_mode="aiohttp", logger=True, cors_allowed_origins="*")

# Socket.IO packet types (protocol v5, matches EIO=4).
_CONNECT, _DISCONNECT, _EVENT, _ACK, _CONNECT_ERROR = "0", "1", "2", "3", "4"


def attach(app) -> None:
    eio.attach(app, engineio_path="chat/socket.io")


def _try_json(value, _depth=0):
    """Recursive best-effort JSON decode for log readability — the client
    nests JSON-as-a-string inside JSON-as-a-string several levels deep
    (join's userMeta is itself a JSON string whose masterMeta is *another*
    JSON string). Depth-capped so a plain non-JSON string can't loop forever."""
    if _depth > 8:
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, TypeError):
            return value
        return _try_json(decoded, _depth + 1)
    if isinstance(value, dict):
        return {k: _try_json(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [_try_json(v, _depth + 1) for v in value]
    return value


@eio.on("connect")
async def connect(sid, environ):
    print(f"[chat.io] CONNECT sid={sid}")
    print(f"[chat.io]   query_string={environ.get('QUERY_STRING')!r}")


@eio.on("disconnect")
async def disconnect(sid):
    print(f"[chat.io] DISCONNECT sid={sid}")


@eio.on("message")
async def message(sid, data):
    if not isinstance(data, str) or not data or not data[0].isdigit():
        print(f"[chat.io] RAW sid={sid} data={data!r}")
        return

    packet_type, rest = data[0], data[1:]
    # Optional namespace prefix ("/nsp,") between the type digit and the
    # payload — absent in every packet observed from this client so far.
    if rest.startswith("/"):
        _, _, rest = rest.partition(",")

    label = {_CONNECT: "CONNECT", _DISCONNECT: "DISCONNECT", _EVENT: "EVENT",
              _ACK: "ACK", _CONNECT_ERROR: "CONNECT_ERROR"}.get(packet_type, f"TYPE({packet_type})")

    if not rest:
        print(f"[chat.io] {label} sid={sid} (no payload)")
        return

    try:
        payload = json.loads(rest)
    except (ValueError, TypeError):
        print(f"[chat.io] {label} sid={sid} <unparsed>: {rest!r}")
        return

    if packet_type == _EVENT and isinstance(payload, list) and payload:
        event_name, args = payload[0], payload[1:]
        decoded_args = [_try_json(a) for a in args]
        print(f"[chat.io] {label} {event_name!r} sid={sid} args={json.dumps(decoded_args, ensure_ascii=False)}")
        if event_name == "join" and decoded_args and isinstance(decoded_args[0], dict):
            await _handle_join(sid, decoded_args[0])
    else:
        print(f"[chat.io] {label} sid={sid} payload={json.dumps(payload, ensure_ascii=False)}")


async def _handle_join(sid: str, req: dict) -> None:
    """req matches Cannae.Chat.ReqJoin verbatim: gameCode, roomType, langCode,
    channel, userId, userName, userMeta (userMeta itself a JSON string —
    already unwrapped to a dict by the recursive decode above)."""
    room_type = req.get("roomType", "channel")
    channel = req.get("channel", 0)
    room_id = f"{room_type}_{channel}"
    user_meta = req.get("userMeta") or {}
    if isinstance(user_meta, str):  # decode failed upstream; fall back raw
        user_meta = {}

    room_info = {
        "roomId": room_id,
        "roomType": room_type,
        "langCode": req.get("langCode", "EN"),
        "channel": channel,
    }
    user_info = {
        "userId": int(req.get("userId", 0)),
        "userName": req.get("userName", ""),
        "userLv": int(user_meta.get("level", 1)),
        "meta": json.dumps(user_meta, ensure_ascii=False),
    }
    packet = "2" + json.dumps(["join", room_type, room_info, user_info], ensure_ascii=False)
    print(f"[chat.io] -> sending join response sid={sid}: {packet}")
    await eio.send(sid, packet)
