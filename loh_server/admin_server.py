"""Standalone admin panel (separate process, port 8083) over the shared
db/loh.db. Grants land through the same stores the game uses.

Delivery model — the game only ships the full roster/inventory in the login
response (proto 203), so a direct row insert is invisible until the player
relogs. Character/item grants therefore default to the **mailbox** (user_gifts):
the client fetches gifts live (proto 351) and claiming them (352/353) runs the
shared gamelogic.grant_reward pipeline, so the reward shows up in-game with no
relog. `mode="direct"` keeps the old straight-to-table behaviour for callers
who want it applied on next login.
"""
import json
import logging
from pathlib import Path

from aiohttp import web

from . import store
from . import pb_codec  # noqa: F401  # side effect: puts pb/ on sys.path

import cannae_gamedata_pb2 as _gd  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("admin_server")

ADMIN_DIR = Path(__file__).parent / "admin"
ADMIN_DIR.mkdir(exist_ok=True)

_GDT_CHARACTER = _gd.GlobalDataType.Value("GDT_Character")  # 152
_GDT_EXP_ITEM = _gd.GlobalDataType.Value("GDT_ExpItem")     # 101 (item fallback)

# user-row resource field -> GlobalDataType, so resource grants can also ride the
# mailbox (grant_reward folds each back into the right column on claim).
_RESOURCE_GDT = {
    "gold":         _gd.GlobalDataType.Value("GDT_Gold"),
    "cash_gem":     _gd.GlobalDataType.Value("GDT_CashGem"),
    "free_gem":     _gd.GlobalDataType.Value("GDT_FreeGem"),
    "fame":         _gd.GlobalDataType.Value("GDT_Fame"),
    "cube":         _gd.GlobalDataType.Value("GDT_Cube"),
    "summon_stone": _gd.GlobalDataType.Value("GDT_SummonStone"),
    "energy":       _gd.GlobalDataType.Value("GDT_Energy"),
}


# ── master catalogs (static data — built once, then cached) ──────────────────
_char_catalog: list | None = None
_item_catalog: list | None = None


def _characters_catalog() -> list:
    global _char_catalog
    if _char_catalog is None:
        from . import master
        rows = master._qall(
            'SELECT "f1:uid_u32" AS uid, "f23:name_en" AS name, '
            '"f6:element_enum" AS element, "f7:class_type_enum" AS class_type '
            'FROM character__f101_Character')
        out = []
        for r in rows:
            uid = int(r["uid"], 16) if isinstance(r["uid"], str) else r["uid"]
            name = r["name"] or "Unknown"
            elem = (r["element"] or "").replace("ET_", "")
            cls = (r["class_type"] or "").replace("CT_", "")
            out.append({"uid": uid, "name": f"[{elem} {cls}] {name}".strip()})
        _char_catalog = out
    return _char_catalog


def _items_catalog() -> list:
    global _item_catalog
    if _item_catalog is None:
        from . import master
        rows = master._qall(
            'SELECT "f1:uid_u32" AS uid, "f2:name_en" AS name, "f4:type_enum" AS type '
            'FROM item__f51_Item')
        out = []
        for r in rows:
            uid = int(r["uid"], 16) if isinstance(r["uid"], str) else r["uid"]
            out.append({"uid": uid, "name": r["name"] or f"Item {uid}", "type": r["type"] or ""})
        _item_catalog = out
    return _item_catalog


def _item_gdt_int(item_uid: int) -> int:
    """The item's own GlobalDataType (drives the mailbox icon + claim routing).
    Falls back to GDT_ExpItem, which grant_reward also routes to add_item."""
    for it in _items_catalog():
        if it["uid"] == item_uid:
            if it["type"]:
                try:
                    return _gd.GlobalDataType.Value(it["type"])
                except ValueError:
                    pass
            break
    return _GDT_EXP_ITEM


# ── static / user list ───────────────────────────────────────────────────────
async def serve_index(request: web.Request) -> web.Response:
    index_file = ADMIN_DIR / "index.html"
    if not index_file.exists():
        return web.Response(text="Admin UI not built yet", status=404)
    return web.FileResponse(index_file)


async def api_get_users(request: web.Request) -> web.Response:
    users = store._all(
        "SELECT user_id, name, gold, cash_gem, free_gem, fame, cube, summon_stone, "
        "energy, create_date, last_login_date, idp_code FROM users ORDER BY last_login_date DESC")
    return web.json_response({"users": [dict(u) for u in users]})


async def api_user_detail(request: web.Request) -> web.Response:
    """Owned characters + items + pending mailbox gifts, name-resolved. Lets the
    admin confirm a grant landed (a mailbox grant shows up under `gifts`)."""
    user_id = request.match_info["user_id"]
    if not store.find_by_user_id(user_id):
        return web.Response(status=404, text="User not found")

    cmap = {c["uid"]: c["name"] for c in _characters_catalog()}
    imap = {i["uid"]: i["name"] for i in _items_catalog()}

    characters = [{
        "character_uid": store.u32(c["character_uid"]),
        "name": cmap.get(store.u32(c["character_uid"]), f"#{store.u32(c['character_uid'])}"),
        "grade": c["grade"], "lev": c["lev"],
    } for c in store.list_characters_by_user(user_id)]

    items = [{
        "item_uid": store.u32(it["item_uid"]),
        "name": imap.get(store.u32(it["item_uid"]), f"#{store.u32(it['item_uid'])}"),
        "count": it["item_count"],
    } for it in store.list_items_by_user(user_id)]

    gifts = []
    for g in store.list_gifts_by_user(user_id):
        uid = store.u32(g["gift_uid"])
        gifts.append({
            "gdt": g["gift_gdt"],
            "gdt_name": _gdt_name(g["gift_gdt"]),
            "uid": uid,
            "amount": g["gift_amount"],
            "name": cmap.get(uid) or imap.get(uid) or "",
        })

    return web.json_response({"characters": characters, "items": items, "gifts": gifts})


def _gdt_name(i) -> str:
    try:
        return _gd.GlobalDataType.Name(int(i))
    except Exception:
        return str(i)


# ── grants ───────────────────────────────────────────────────────────────────
async def api_grant_resource(request: web.Request) -> web.Response:
    user_id = request.match_info["user_id"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.Response(status=400, text="Invalid JSON")

    user = store.find_by_user_id(user_id)
    if not user:
        return web.Response(status=404, text="User not found")

    mode = body.get("mode", "mailbox")
    amounts = {f: int(body.get(f, 0)) for f in _RESOURCE_GDT}

    if mode == "direct":
        # Straight to the row — supports negative deltas (nerf/remove).
        store.update_resources(
            user["gold"] + amounts["gold"], user["cash_gem"] + amounts["cash_gem"],
            user["free_gem"] + amounts["free_gem"], user["fame"] + amounts["fame"],
            user["cube"] + amounts["cube"], user["summon_stone"] + amounts["summon_stone"],
            user_id)
        if amounts["energy"] != 0:
            store.add_energy(user_id, amounts["energy"])
        return web.json_response({"status": "ok", "delivery": "direct"})

    # mailbox (default): one claimable gift per positive amount (you can't mail a
    # negative — use direct mode to subtract).
    made = 0
    for field, gdt in _RESOURCE_GDT.items():
        if amounts[field] > 0:
            store.add_gift(user_id, gdt, 0, amounts[field])
            made += 1
    return web.json_response({"status": "ok", "delivery": "mailbox", "gifts": made})


async def api_grant_item(request: web.Request) -> web.Response:
    user_id = request.match_info["user_id"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.Response(status=400, text="Invalid JSON")

    item_uid = int(body.get("item_uid", 0))
    delta = int(body.get("delta", 0))
    mode = body.get("mode", "mailbox")

    if item_uid <= 0 or delta == 0:
        return web.Response(status=400, text="Invalid item_uid or delta")
    if not store.find_by_user_id(user_id):
        return web.Response(status=404, text="User not found")

    if mode == "direct":
        store.add_item(user_id, item_uid, delta)
        return web.json_response({"status": "ok", "delivery": "direct"})

    store.add_gift(user_id, _item_gdt_int(item_uid), item_uid, delta)
    return web.json_response({"status": "ok", "delivery": "mailbox"})


async def api_grant_character(request: web.Request) -> web.Response:
    user_id = request.match_info["user_id"]
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return web.Response(status=400, text="Invalid JSON")

    character_uid = int(body.get("character_uid", 0))
    mode = body.get("mode", "mailbox")
    if character_uid <= 0:
        return web.Response(status=400, text="Invalid character_uid")
    if not store.find_by_user_id(user_id):
        return web.Response(status=404, text="User not found")

    if mode == "direct":
        if store.find_character_by_uid(user_id, character_uid):
            return web.json_response({"status": "ok", "delivery": "direct", "note": "already owned"})
        store.insert_character(user_id, character_uid, grade=5)
        return web.json_response({"status": "ok", "delivery": "direct"})

    store.add_gift(user_id, _GDT_CHARACTER, character_uid, 1)
    return web.json_response({"status": "ok", "delivery": "mailbox"})


async def api_delete_user(request: web.Request) -> web.Response:
    user_id = request.match_info["user_id"]

    with store._conn:
        tables = [
            "user_characters", "user_missions", "user_gears", "user_items",
            "user_story_clears", "user_character_slot_data", "user_weapons",
            "user_summon_counts", "user_gifts", "user_purchase_records"
        ]
        for tbl in tables:
            store._conn.execute(f"DELETE FROM {tbl} WHERE user_id = ?", (user_id,))
        store._conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))

    return web.json_response({"status": "ok"})


async def api_master_characters(request: web.Request) -> web.Response:
    return web.json_response({"characters": _characters_catalog()})


async def api_master_items(request: web.Request) -> web.Response:
    return web.json_response({"items": [{"uid": i["uid"], "name": i["name"]} for i in _items_catalog()]})


def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", serve_index)
    app.router.add_get("/api/users", api_get_users)
    app.router.add_get("/api/users/{user_id}/detail", api_user_detail)
    app.router.add_post("/api/users/{user_id}/grant_resource", api_grant_resource)
    app.router.add_post("/api/users/{user_id}/grant_item", api_grant_item)
    app.router.add_post("/api/users/{user_id}/grant_character", api_grant_character)
    app.router.add_delete("/api/users/{user_id}", api_delete_user)
    app.router.add_get("/api/master/characters", api_master_characters)
    app.router.add_get("/api/master/items", api_master_items)
    return app


def main() -> None:
    store.init_db()
    app = build_app()
    port = 8083
    logger.info(f"Admin server listening on port {port}")
    web.run_app(app, host="0.0.0.0", port=port, print=None)


if __name__ == "__main__":
    main()
