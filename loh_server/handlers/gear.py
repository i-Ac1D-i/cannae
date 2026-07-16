"""Gear + character-progression handlers. Ports cannae handlers/autoEquipGear.ts,
upgradeGear.ts, getUserCharacterCombatPowerByPresetIdx.ts, useCharacterExpItem.ts.
"""
import time

from .. import gamelogic, master, store
from ..dispatch import handler
from ._shared import build_msg_user_character_wire

GEAR_SLOT_TYPE_BY_ENUM = {
    "GST_None": 0, "GST_Weapon": 1, "GST_Armor": 2, "GST_Glove": 3,
    "GST_Shoes": 4, "GST_Accessory1": 5, "GST_Accessory2": 6,
}

# FNV-1a 32 of "character.fram.water" — chapter.01.003 target.
_CH01_003_TARGET_CHARACTER_UID = 0x96FA0CA1
_CH01_003_MISSION_UID = 0xD7755464
_CH01_004_MISSION_UID = 0xD67552D1


@handler("autoEquipGearReq")  # registry key carries Req (cannae registry always appends it);
# the router's protocol_ids fallback for pid 502 yields "autoEquipGearReq". The wire field the
# handler reads below is the bare `autoEquipGear` (proto field 502 has no Req suffix).
def handle_auto_equip_gear(req: dict):
    access_token = req.get("token", "")
    inner = req.get("autoEquipGear") or {}
    user_character_id = int(inner.get("userCharacterId") or 0)
    candidate_ids = [int(x) for x in (inner.get("equipGearIds") or []) if int(x or 0) > 0]
    preset_idx = int(inner.get("presetIdx") or 0)

    user = store.find_by_access_token(access_token)
    if not user:
        print(f"autoEquipGearReq: unknown token {access_token[:16]}...")
        return {"protocolId": 502, "result": "ErrorPacketTokenInvalid", "autoEquipGearRsp": {}}

    character = store.find_character_by_id(user_character_id)
    if not character or character["user_id"] != user["user_id"]:
        print(f"autoEquipGearReq: character_id={user_character_id} not owned by {user['user_id']}")
        return {"protocolId": 502, "result": "ErrorInternalServerError", "autoEquipGearRsp": {}}

    slots = [character[f"gear_slot_id{i}"] for i in range(1, 7)]
    equipped_ids, unequipped_ids = [], []

    for gear_id in candidate_ids:
        gear = store.find_gear_by_id(gear_id)
        if not gear or gear["user_id"] != user["user_id"]:
            print(f"autoEquipGearReq: gear_id={gear_id} not owned by {user['user_id']}")
            continue
        m = master.get_gear_master(gear["gear_uid"])
        if not m:
            print(f"autoEquipGearReq: gear_uid=0x{gear['gear_uid']:x} master missing")
            continue
        slot_type = GEAR_SLOT_TYPE_BY_ENUM.get(m["gear_slot_type"], 0)
        if slot_type <= 0 or slot_type > 6:
            print(f"autoEquipGearReq: gear_uid=0x{gear['gear_uid']:x} slot={m['gear_slot_type']} not equipable")
            continue
        previous = slots[slot_type - 1]
        if previous != 0 and previous != gear_id:
            store.set_gear_equip(previous, 0, 0)
            unequipped_ids.append(previous)
        store.set_gear_equip(gear_id, user_character_id, slot_type)
        slots[slot_type - 1] = gear_id
        equipped_ids.append(gear_id)

    store.set_gear_slots(user_character_id, slots)

    equipped_rows = [store.build_msg_user_gear(g) for g in
                     (store.find_gear_by_id(i) for i in equipped_ids) if g]
    unequipped_rows = [store.build_msg_user_gear(g) for g in
                       (store.find_gear_by_id(i) for i in unequipped_ids) if g]

    updated = store.find_character_by_id(user_character_id)
    now = int(time.time())
    user_gear_preset = {
        "userCharacterId": str(user_character_id),
        "presetIdx": preset_idx,
        "gearSlotId1": str(updated["gear_slot_id1"]),
        "gearSlotId2": str(updated["gear_slot_id2"]),
        "gearSlotId3": str(updated["gear_slot_id3"]),
        "gearSlotId4": str(updated["gear_slot_id4"]),
        "gearSlotId5": str(updated["gear_slot_id5"]),
        "gearSlotId6": str(updated["gear_slot_id6"]),
        "weaponUid": updated["weapon_uid"],
        "memorialGearId": "0",
    }
    auto_equip_rsp = {
        "protocolId": 502,
        "autoEquipGearRsp": {
            "userCharacter": build_msg_user_character_wire(updated, now),
            "userEquippedGears": equipped_rows,
            "userUnequippedGears": unequipped_rows,
            "userGearPreset": user_gear_preset,
        },
    }

    # Mission 01.003 bumps only when equipping onto FramW. Clamped at goal.
    if updated["character_uid"] == _CH01_003_TARGET_CHARACTER_UID and equipped_ids:
        m = store.increment_mission_count(user["user_id"], _CH01_003_MISSION_UID, 1)
        if m:
            return [{"protocolId": 651, "updateQuestRsp": {"missions": [store.build_msg_user_mission(m)]}},
                    auto_equip_rsp]
    return auto_equip_rsp


@handler("equipGearReq")
def handle_equip_gear(req: dict):
    """Equip a single gear into its slot (unequip whatever was there). The
    one-gear form of autoEquipGear (proto RspEquipGear 501)."""
    access_token = req.get("token", "")
    inner = req.get("equipGearReq") or {}
    user_character_id = int(inner.get("userCharacterId") or 0)
    gear_id = int(inner.get("gearId") or 0)
    preset_idx = int(inner.get("presetIdx") or 0)

    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 501, "result": "ErrorPacketTokenInvalid", "equipGearRsp": {}}

    character = store.find_character_by_id(user_character_id)
    if not character or character["user_id"] != user["user_id"]:
        return {"protocolId": 501, "result": "ErrorInternalServerError", "equipGearRsp": {}}
    gear = store.find_gear_by_id(gear_id)
    if not gear or gear["user_id"] != user["user_id"]:
        return {"protocolId": 501, "result": "ErrorInternalServerError", "equipGearRsp": {}}

    m = master.get_gear_master(gear["gear_uid"])
    slot_type = GEAR_SLOT_TYPE_BY_ENUM.get(m["gear_slot_type"], 0) if m else 0
    if slot_type <= 0 or slot_type > 6:
        return {"protocolId": 501, "result": "ErrorInternalServerError", "equipGearRsp": {}}

    slots = [character[f"gear_slot_id{i}"] for i in range(1, 7)]
    unequipped = None
    prev = slots[slot_type - 1]
    if prev and prev != gear_id:
        store.set_gear_equip(prev, 0, 0)
        unequipped = prev
    store.set_gear_equip(gear_id, user_character_id, slot_type)
    slots[slot_type - 1] = gear_id
    store.set_gear_slots(user_character_id, slots)

    updated = store.find_character_by_id(user_character_id)
    now = int(time.time())
    rsp = {
        "userCharacter": build_msg_user_character_wire(updated, now),
        "userGearEquipped": store.build_msg_user_gear(store.find_gear_by_id(gear_id)),
        "userGearPreset": {
            "userCharacterId": str(user_character_id), "presetIdx": preset_idx,
            **{f"gearSlotId{i}": str(updated[f"gear_slot_id{i}"]) for i in range(1, 7)},
            "weaponUid": updated["weapon_uid"], "memorialGearId": "0",
        },
    }
    if unequipped is not None:
        rsp["userGearUnequipped"] = store.build_msg_user_gear(store.find_gear_by_id(unequipped))
    equip_rsp = {"protocolId": 501, "equipGearRsp": rsp}

    # chapter.01.003 also completes via a manual equip on FramW (clamped at goal).
    if updated["character_uid"] == _CH01_003_TARGET_CHARACTER_UID:
        mrow = store.increment_mission_count(user["user_id"], _CH01_003_MISSION_UID, 1)
        if mrow:
            return [{"protocolId": 651, "updateQuestRsp": {"missions": [store.build_msg_user_mission(mrow)]}},
                    equip_rsp]
    return equip_rsp


def _gear_sell_price(gear: dict) -> int:
    """V1 heuristic sell value (master has no plain sell-price column; live LOH's
    curve is private). Monotonic in rare + level so higher gear sells for more."""
    return gear["rare"] * 1000 + gear["lev"] * 500


@handler("sellGearReq")
def handle_sell_gear(req: dict):
    """Delete owned, unlocked, unequipped gears and credit gold (proto RspSellGear 506)."""
    access_token = req.get("token", "")
    ids = [int(x) for x in ((req.get("sellGearReq") or {}).get("gearIds") or [])]

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        return {"protocolId": 506, "result": "ErrorPacketTokenInvalid", "sellGearRsp": {}}
    user = gamelogic.apply_energy_charge(user_raw)

    deleted, gold_gain = [], 0
    for gid in ids:
        g = store.find_gear_by_id(gid)
        if not g or g["user_id"] != user["user_id"]:
            continue
        if g["lock_yn"] == 1 or g["equip_to_user_character_id"] != 0:
            continue  # never sell locked or equipped gear
        gold_gain += _gear_sell_price(g)
        store.delete_gear(gid)
        deleted.append(gid)

    if gold_gain:
        user = {**user, "gold": user["gold"] + gold_gain}
        store.update_resources(user["gold"], user["cash_gem"], user["free_gem"],
                               user["fame"], user["cube"], user["summon_stone"], user["user_id"])

    return {
        "protocolId": 506,
        "sellGearRsp": {
            "user": store.build_msg_user(user),
            "deleteGearIds": [str(x) for x in deleted],
            "resultGold": gold_gain,
        },
    }


@handler("upgradeGearReq")
def handle_upgrade_gear(req: dict):
    access_token = req.get("token", "")
    gear_id = int((req.get("upgradeGearReq") or {}).get("gearId") or 0)

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"upgradeGearReq: unknown token {access_token[:16]}...")
        return {"protocolId": 505, "result": "ErrorPacketTokenInvalid", "upgradeGearRsp": {}}

    gear = store.find_gear_by_id(gear_id)
    if not gear or gear["user_id"] != user_raw["user_id"]:
        print(f"upgradeGearReq: gear_id={gear_id} not owned by {user_raw['user_id']}")
        return {"protocolId": 505, "result": "ErrorInternalServerError", "upgradeGearRsp": {}}

    upgrade = master.get_gear_upgrade(gear["rare"], gear["lev"])
    if not upgrade:
        print(f"upgradeGearReq: no master upgrade row for rare={gear['rare']} lev={gear['lev']}")
        return {"protocolId": 505, "result": "ErrorInternalServerError", "upgradeGearRsp": {}}

    user = gamelogic.apply_energy_charge(user_raw)
    if user["gold"] < upgrade["gold_cost"]:
        print(f"upgradeGearReq: insufficient gold ({user['gold']} < {upgrade['gold_cost']})")
        return {"protocolId": 505, "result": "ErrorInternalServerError",
                "upgradeGearRsp": {"user": store.build_msg_user(user),
                                   "userGear": store.build_msg_user_gear(gear), "success": False}}

    # V1: chapter-1 rare-1 success_prob is always 1.0, so the bump is unconditional.
    user = {**user, "gold": user["gold"] - upgrade["gold_cost"]}
    store.update_resources(user["gold"], user["cash_gem"], user["free_gem"],
                           user["fame"], user["cube"], user["summon_stone"], user["user_id"])
    store.set_gear_lev(gear_id, gear["lev"] + 1)
    upgraded = store.find_gear_by_id(gear_id)

    upgrade_rsp = {
        "protocolId": 505,
        "upgradeGearRsp": {
            "user": store.build_msg_user(user),
            "userGear": store.build_msg_user_gear(upgraded),
            "success": True,
        },
    }
    m = store.increment_mission_count(user["user_id"], _CH01_004_MISSION_UID, 1)
    if not m:
        return upgrade_rsp
    return [{"protocolId": 651, "updateQuestRsp": {"missions": [store.build_msg_user_mission(m)]}},
            upgrade_rsp]


@handler("getUserCharacterCombatPowerByPresetIdxReq")
def handle_get_combat_power_by_preset(req: dict):
    access_token = req.get("token", "")
    inner = req.get("getUserCharacterCombatPowerByPresetIdxReq") or {}
    user_character_id = int(inner.get("userCharacterId") or 0)
    preset_idx = int(inner.get("presetIdx") or 0)
    candidate_ids = [str(x) for x in (inner.get("equipGearIds") or [])]

    user = store.find_by_access_token(access_token)
    if not user:
        print(f"getUserCharacterCombatPowerByPresetIdxReq: unknown token {access_token[:16]}...")
        return {"protocolId": 513, "result": "ErrorPacketTokenInvalid",
                "getUserCharacterCombatPowerByPresetIdxRsp": {}}

    character = store.find_character_by_id(user_character_id)
    if not character or character["user_id"] != user["user_id"]:
        print(f"getUserCharacterCombatPowerByPresetIdxReq: character_id={user_character_id} not owned")
        return {"protocolId": 513, "result": "ErrorInternalServerError",
                "getUserCharacterCombatPowerByPresetIdxRsp": {}}

    gears = [g for g in (store.find_gear_by_id(int(s or 0)) for s in candidate_ids)
             if g and g["user_id"] == user["user_id"]]
    combat_power = gamelogic.compute_combat_power(character, gears)

    return {
        "protocolId": 513,
        "getUserCharacterCombatPowerByPresetIdxRsp": {
            "userCharacterId": str(user_character_id),
            "presetIdx": preset_idx,
            "equipGearIds": candidate_ids,
            "combatPower": combat_power,
        },
    }


@handler("useCharacterExpItemReq")
def handle_use_character_exp_item(req: dict):
    access_token = req.get("token", "")
    inner = req.get("useCharacterExpItemReq") or {}
    user_character_id = int(inner.get("userCharacterId") or 0)
    use_exp_items = [{"itemUid": store.u32(e.get("itemUid") or 0), "amount": int(e.get("amount") or 0)}
                     for e in (inner.get("useExpItems") or [])]

    user = store.find_by_access_token(access_token)
    if not user:
        print(f"useCharacterExpItemReq: unknown token {access_token[:16]}...")
        return {"protocolId": 406, "result": "ErrorPacketTokenInvalid", "useCharacterExpItemRsp": {}}

    character = store.find_character_by_id(user_character_id)
    if not character or character["user_id"] != user["user_id"]:
        print(f"useCharacterExpItemReq: character_id={user_character_id} not owned")
        return {"protocolId": 406, "result": "ErrorInternalServerError", "useCharacterExpItemRsp": {}}

    xp_gain = 0
    consumed = []
    for e in use_exp_items:
        item_uid, amount = e["itemUid"], e["amount"]
        if amount <= 0:
            continue
        m = master.get_item_master(item_uid)
        if not m:
            print(f"useCharacterExpItemReq: item_uid=0x{item_uid:x} master missing")
            continue
        if m["type"] != "GDT_ExpItem":
            print(f"useCharacterExpItemReq: item_uid=0x{item_uid:x} type={m['type']} not ExpItem")
            continue
        owned = store.find_item(user["user_id"], item_uid)
        if not owned or owned["item_count"] < amount:
            print(f"useCharacterExpItemReq: item_uid=0x{item_uid:x} insufficient")
            continue
        store.consume_item(user["user_id"], item_uid, amount)
        xp_gain += m["value"] * amount
        consumed.append(item_uid)

    store.apply_exp_gain(user_character_id, xp_gain)
    updated = store.find_character_by_id(user_character_id)
    now = int(time.time())

    user_items = [store.build_msg_user_item(row) for row in
                  (store.find_item(user["user_id"], uid) for uid in consumed) if row]

    return {
        "protocolId": 406,
        "useCharacterExpItemRsp": {
            "userCharacter": build_msg_user_character_wire(updated, now),
            "userItems": user_items,
        },
    }
