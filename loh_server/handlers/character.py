"""Character progression: awaken (402), promote (404), skill upgrade (405).
Real generated handlers — consume the master-defined materials + currency, apply
the change, return the refreshed MsgUserCharacter + MsgUser + consumed items.
"""
import time

from .. import master, store
from ..dispatch import handler
from ._shared import build_msg_user_character_wire

_CURRENCY_COL = {
    "GDT_Fame": "fame", "GDT_Gold": "gold", "GDT_CashGem": "cash_gem",
    "GDT_FreeGem": "free_gem", "GDT_Cube": "cube", "GDT_SummonStone": "summon_stone",
}
_INSUFFICIENT = {
    "GDT_Fame": "ErrorUserFameInsufficient", "GDT_Gold": "ErrorUserGoldInsufficient",
    "GDT_CashGem": "ErrorUserGemInsufficient", "GDT_FreeGem": "ErrorUserGemInsufficient",
    "GDT_Cube": "ErrorUserCubeInsufficient",
}
_SKILL_SLOT_COL = {
    "USST_Skill1": "skill1_lev", "USST_Skill2": "skill2_lev", "USST_Skill3": "skill3_lev",
    "USST_Passive1": "passive1_lev", "USST_Passive2": "passive2_lev",
}


def _check_and_consume(user: dict, required_items: list[dict], price: dict):
    """Verify the user can pay `price` (currency) + owns every required item, then
    consume both. Returns (ok, error_code_or_None, consumed_item_rows)."""
    col = _CURRENCY_COL.get(price["type"], "gold")
    amount = price["price"]
    if user[col] < amount:
        return False, _INSUFFICIENT.get(price["type"], "ErrorUserGoldInsufficient"), []
    for it in required_items:
        owned = store.find_item(user["user_id"], it["uid"])
        if (owned["item_count"] if owned else 0) < it["amount"]:
            return False, "ErrorDataInvalid", []  # missing materials

    if amount:
        cur = {c: user[c] for c in ("gold", "cash_gem", "free_gem", "fame", "cube", "summon_stone")}
        cur[col] -= amount
        store.update_resources(cur["gold"], cur["cash_gem"], cur["free_gem"],
                               cur["fame"], cur["cube"], cur["summon_stone"], user["user_id"])
    consumed = []
    for it in required_items:
        row = store.consume_item(user["user_id"], it["uid"], it["amount"])
        if row:
            consumed.append(row)
    return True, None, consumed


def _resolve(req: dict, req_field: str, pid: int):
    """Common prologue: auth + owned-character lookup. Returns (user, character)
    or (error_response_dict, None)."""
    token = req.get("token", "")
    ucid = int((req.get(req_field) or {}).get("userCharacterId") or 0)
    user = store.find_by_access_token(token)
    if not user:
        return {"protocolId": pid, "result": "ErrorPacketTokenInvalid", f"{req_field[:-3]}Rsp": {}}, None
    character = store.find_character_by_id(ucid)
    if not character or character["user_id"] != user["user_id"]:
        return {"protocolId": pid, "result": "ErrorInternalServerError", f"{req_field[:-3]}Rsp": {}}, None
    return user, character


@handler("userCharacterAwakenReq")
def handle_awaken(req: dict):
    r = _resolve(req, "userCharacterAwakenReq", 402)
    if r[1] is None:
        return r[0]
    user, character = r
    mc = master.get_character_master(character["character_uid"])
    if not mc:
        return {"protocolId": 402, "result": "ErrorDataInvalid", "userCharacterAwakenRsp": {}}
    cost = master.get_awaken_cost(mc["element"], mc["class_type"], character["awaken"])
    if not cost:  # no row for this step -> already max awaken
        return {"protocolId": 402, "result": "ErrorDataInvalid", "userCharacterAwakenRsp": {}}
    ok, err, consumed = _check_and_consume(user, cost["items"], cost["price"])
    if not ok:
        return {"protocolId": 402, "result": err, "userCharacterAwakenRsp": {}}

    store.set_character_awaken(character["character_id"], character["awaken"] + 1)
    now = int(time.time())
    return {"protocolId": 402, "userCharacterAwakenRsp": {
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "userCharacter": build_msg_user_character_wire(store.find_character_by_id(character["character_id"]), now),
        "userItems": [store.build_msg_user_item(x) for x in consumed],
    }}


@handler("userCharacterPromoteReq")
def handle_promote(req: dict):
    r = _resolve(req, "userCharacterPromoteReq", 404)
    if r[1] is None:
        return r[0]
    user, character = r
    mc = master.get_character_master(character["character_uid"])
    if not mc:
        return {"protocolId": 404, "result": "ErrorDataInvalid", "userCharacterPromoteRsp": {}}
    cost = master.get_promote_cost(mc["class_type"], character["grade"])
    if not cost:  # already max grade
        return {"protocolId": 404, "result": "ErrorDataInvalid", "userCharacterPromoteRsp": {}}
    ok, err, consumed = _check_and_consume(user, cost["items"], cost["price"])
    if not ok:
        return {"protocolId": 404, "result": err, "userCharacterPromoteRsp": {}}

    store.set_character_grade(character["character_id"], character["grade"] + 1)
    now = int(time.time())
    return {"protocolId": 404, "userCharacterPromoteRsp": {
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "userCharacter": build_msg_user_character_wire(store.find_character_by_id(character["character_id"]), now),
        "userItems": [store.build_msg_user_item(x) for x in consumed],
    }}


@handler("userCharacterUpgradeSkillLevelReq")
def handle_upgrade_skill(req: dict):
    r = _resolve(req, "userCharacterUpgradeSkillLevelReq", 405)
    if r[1] is None:
        return r[0]
    user, character = r
    inner = req.get("userCharacterUpgradeSkillLevelReq") or {}
    slot = inner.get("skillSlotType", "")
    item_uid = store.u32(inner.get("useItemUid") or 0)
    count = max(1, int(inner.get("upgradeCount") or 1))
    col = _SKILL_SLOT_COL.get(slot)
    if not col:
        return {"protocolId": 405, "result": "ErrorDataInvalid", "userCharacterUpgradeSkillLevelRsp": {}}

    mc = master.get_character_master(character["character_uid"])
    gold = (master.get_skill_upgrade_cost(mc["element"])["price"] if mc else 0) * count
    ok, err, consumed = _check_and_consume(
        user, [{"uid": item_uid, "amount": count}], {"type": "GDT_Gold", "price": gold})
    if not ok:
        return {"protocolId": 405, "result": err, "userCharacterUpgradeSkillLevelRsp": {}}

    store.set_character_skill(character["character_id"], col, character[col] + count)
    now = int(time.time())
    item_row = consumed[0] if consumed else None
    rsp = {
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "userCharacter": build_msg_user_character_wire(store.find_character_by_id(character["character_id"]), now),
    }
    if item_row:
        rsp["userItem"] = store.build_msg_user_item(item_row)
    return {"protocolId": 405, "userCharacterUpgradeSkillLevelRsp": rsp}


# ── setCharacterSlot (304) ──────────────────────────────────────────────────
@handler("setCharacterSlotReq")
def handle_set_character_slot(req: dict):
    access_token = req.get("token", "")
    inner = req.get("setCharacterSlotReq") or {}
    slot_data = inner.get("characterSlotData") or {}
    slot_type = slot_data.get("slotType")

    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 304, "result": "ErrorPacketTokenInvalid"}

    if slot_type and isinstance(slot_data.get("slots"), list):
        store.upsert_slots(user["user_id"], slot_type, slot_data["slots"])
        if slot_type == "CST_ArenaDefense":
            # Optional: Also update user_arena with the simplified team
            import json
            team_json = json.dumps(slot_data["slots"])
            store.set_arena_defense(user["user_id"], team_json)

    return {
        "protocolId": 304,
        "setCharacterSlotRsp": {
            "characterSlotData": slot_data
        }
    }
