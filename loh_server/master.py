"""Read-only master-table accessors. Ports cannae src/db/master.ts.

Same SQLite snapshot the client downloads via /cdn/* at cold launch; gameplay
handlers read it directly to resolve substage / monster / reward / gear / item /
character definitions. `f*:*_u32` columns are stored as HEX STRINGS (e.g.
"0x6A8DC690"), so selectors convert both ways and callers pass/read plain ints.
"""
import json
import sqlite3
import struct
import time

from .config import config
from .constants import fnv1a32

_master = sqlite3.connect(f"file:{config.paths.master_db}?mode=ro", uri=True,
                          check_same_thread=False)
_master.row_factory = sqlite3.Row
_master.execute("PRAGMA query_only = ON")


def _to_hex(uid: int) -> str:
    return "0x" + format(int(uid) & 0xFFFFFFFF, "08X")


def _parse_hex(v) -> int:
    if isinstance(v, str):
        if v[:2] in ("0x", "0X"):
            try:
                return int(v, 16) & 0xFFFFFFFF
            except ValueError:
                return 0
        try:
            return int(float(v)) & 0xFFFFFFFF
        except ValueError:
            return 0
    if isinstance(v, (int, float)):
        return int(v) & 0xFFFFFFFF
    return 0


def _parse_float_hex(hex_v) -> float:
    if not isinstance(hex_v, str):
        return 0.0
    trimmed = hex_v[2:] if hex_v[:2] in ("0x", "0X") else hex_v
    try:
        n = int(trimmed, 16) & 0xFFFFFFFF
    except ValueError:
        return 0.0
    return struct.unpack(">f", struct.pack(">I", n))[0]


def _num(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0


def _q1(sql: str, params=()) -> sqlite3.Row | None:
    return _master.execute(sql, params).fetchone()


def _qall(sql: str, params=()) -> list[sqlite3.Row]:
    return _master.execute(sql, params).fetchall()


# ── substage / rounds / monsters ────────────────────────────────────────────
def get_sub_stage(uid: int) -> dict | None:
    row = _q1("""
        SELECT "f1:uid_u32" AS uid, "f2:stage_uid_u32" AS stage_uid,
               "f3:substage_index_vi" AS substage_index, "f8:difficulty_vi" AS difficulty,
               "f31:required_energy_vi" AS required_energy, "f14:reward_gold_vi" AS reward_gold,
               "f13:monster_exp_vi" AS monster_exp
        FROM stage__f153_SubStage WHERE "f1:uid_u32" = ?""", (_to_hex(uid),))
    if row is None:
        return None
    return {
        "uid": _parse_hex(row["uid"]),
        "stage_uid": _parse_hex(row["stage_uid"]),
        "substage_index": _num(row["substage_index"]),
        "difficulty": _num(row["difficulty"]),
        "required_energy": _num(row["required_energy"]),
        "reward_gold": _num(row["reward_gold"]),
        "monster_exp": _num(row["monster_exp"]),
    }


def get_sub_stage_rounds(substage_uid: int) -> list[dict]:
    rows = _qall("""
        SELECT "f1:uid_u32" AS uid, "f3:round_vi" AS round_index,
               "f4:monster_count_vi" AS monster_count, "f6:monster_group_u32" AS monster_group_uid,
               "f7:required_monster_u32" AS required_monster_uid
        FROM stage__f154_SubStageRound WHERE "f2:substage_uid_u32" = ?
        ORDER BY CAST("f3:round_vi" AS INTEGER) ASC""", (_to_hex(substage_uid),))
    return [{
        "uid": _parse_hex(r["uid"]),
        "round_index": _num(r["round_index"]),
        "monster_count": _num(r["monster_count"]),
        "monster_group_uid": _parse_hex(r["monster_group_uid"]),
        "required_monster_uid": _parse_hex(r["required_monster_uid"]),
    } for r in rows]


# Story / dungeon / special content store StageMonsterGroup in different tables.
_STAGE_MONSTER_GROUP_TABLES = (
    ("stage__f156_StageMonsterGroup", "stage__f156_StageMonsterGroup_f2_StageMonster"),
    ("stage__f160_StageMonsterGroup", "stage__f160_StageMonsterGroup_f2_StageMonster"),
    ("stage__f169_StageMonsterGroup", "stage__f169_StageMonsterGroup_f2_StageMonster"),
)


def get_stage_monster_uids(monster_group_uid: int) -> list[int]:
    """StageMonster uids in a group (may span f156/f160/f169).

    Each row is one monster *type* in the wave, not one spawn — f3:count_vi
    says how many copies to spawn. Verified on stage.01.04 round 2:
    rows 1+2+1 = 4, matching monster_count=4. Without expanding count the
    wave is short one enemy and the client freezes waiting for a kill that
    never comes (1-4 phase 2).
    """
    if not monster_group_uid:
        return []
    hx = _to_hex(monster_group_uid)
    for parent, child in _STAGE_MONSTER_GROUP_TABLES:
        rows = _qall(f"""
            SELECT sm."f1:uid_stage_monster_u32" AS stage_monster_uid,
                   sm."f3:count_vi" AS count
            FROM "{parent}" AS mg
            JOIN "{child}" AS sm ON sm."_parent_idx" = mg."_idx"
            WHERE mg."f1:uid_u32" = ?
            ORDER BY CAST(sm."_child_idx" AS INTEGER) ASC""", (hx,))
        if not rows:
            continue
        out: list[int] = []
        for r in rows:
            uid = _parse_hex(r["stage_monster_uid"])
            if not uid:
                continue
            out.extend([uid] * max(_num(r["count"]) or 1, 1))
        return out
    return []


def get_round_enemy_stage_monster_uids(round_row: dict) -> list[int]:
    """Resolve the full enemy list for one get_sub_stage_rounds() row.

    monster_group_uid and required_monster_uid are additive (both present on
    111 rounds game-wide), not either/or — boss/mid-boss layers live under
    required_monster as another StageMonsterGroup uid.
    Pad up / truncate down to monster_count so wave size always matches master
    (live traffic repeats stageMonsterUid entries when padding).
    """
    uids = (get_stage_monster_uids(round_row.get("monster_group_uid"))
            + get_stage_monster_uids(round_row.get("required_monster_uid")))
    count = int(round_row.get("monster_count") or 0)
    if not uids:
        return []
    if count > 0 and len(uids) < count:
        padded = list(uids)
        i = 0
        while len(padded) < count:
            padded.append(uids[i % len(uids)])
            i += 1
        return padded
    if count > 0 and len(uids) > count:
        return uids[:count]
    return uids


# ── rewards ─────────────────────────────────────────────────────────────────
def get_mission_rewards(quest_uid: int) -> list[dict]:
    parent = _q1('SELECT "_idx" AS idx FROM quest__f502_Mission WHERE "f1:uid_u32" = ?',
                 (_to_hex(quest_uid),))
    if parent is None:
        return []
    rows = _qall("""
        SELECT "f1:type_enum" AS type, "f2:uid_u32" AS uid, "f3:value_vi" AS value
        FROM quest__f502_Mission_f9_Reward WHERE "_parent_idx" = ?
        ORDER BY CAST("_child_idx" AS INTEGER) ASC""", (parent["idx"],))
    return [{"type": str(r["type"] or ""), "uid": _parse_hex(r["uid"]), "value": _num(r["value"])}
            for r in rows]


def get_achievement_rewards(quest_uid: int) -> list[dict]:
    parent = _q1('SELECT "_idx" AS idx FROM quest__f501_Achievement WHERE "f1:uid_u32" = ?',
                 (_to_hex(quest_uid),))
    if parent is None:
        return []
    rows = _qall("""
        SELECT "f1:type_enum" AS type, "f2:uid_u32" AS uid, "f3:value_vi" AS value
        FROM quest__f501_Achievement_f12_Reward WHERE "_parent_idx" = ?
        ORDER BY CAST("_child_idx" AS INTEGER) ASC""", (parent["idx"],))
    return [{"type": str(r["type"] or ""), "uid": _parse_hex(r["uid"]), "value": _num(r["value"])}
            for r in rows]


def get_all_achievements() -> list[dict]:
    """(quest_uid, goal_count) for every achievement in quest__f501_Achievement —
    goal_count parsed from f7:main_condition_msg, default 1 if absent/malformed."""
    rows = _qall('SELECT "f1:uid_u32" AS uid, "f7:main_condition_msg" AS cond FROM quest__f501_Achievement')
    out = []
    for r in rows:
        goal = 1
        try:
            goal = int(json.loads(r["cond"] or "{}").get("goal_count") or 1)
        except (ValueError, TypeError):
            pass
        out.append({"quest_uid": _parse_hex(r["uid"]), "goal_count": goal})
    return out


def get_sub_stage_first_clear_rewards(substage_uid: int) -> list[dict]:
    parent = _q1('SELECT "_idx" AS idx FROM stage__f153_SubStage WHERE "f1:uid_u32" = ?',
                 (_to_hex(substage_uid),))
    if parent is None:
        return []
    rows = _qall("""
        SELECT "f1:type_enum" AS type, "f2:uid_u32" AS uid, "f3:value_vi" AS value
        FROM stage__f153_SubStage_f21_Reward WHERE "_parent_idx" = ?
        ORDER BY CAST("_child_idx" AS INTEGER) ASC""", (parent["idx"],))
    return [{"type": str(r["type"] or ""), "uid": _parse_hex(r["uid"]), "value": _num(r["value"])}
            for r in rows]


# ── gear / item / character master ──────────────────────────────────────────
def get_gear_master(gear_uid: int) -> dict | None:
    row = _q1("""
        SELECT "f1:uid_u32" AS uid, "f2:name_en" AS name_en, "f3:gear_set_uid_u32" AS gear_set_uid,
               "f4:gear_slot_type_enum" AS gear_slot_type, "f8:gear_type_enum" AS gear_type,
               "f9:equip_limit_enum" AS equip_limit,
               "f6:main_effect_random_uid_u32" AS main_effect_random_uid,
               "f7:optional_effect_random_uid_u32" AS optional_effect_random_uid,
               "f10:exclusive_effect_random_uid_u32" AS exclusive_effect_random_uid
        FROM gear__f201_Gear WHERE "f1:uid_u32" = ?""", (_to_hex(gear_uid),))
    if row is None:
        return None
    return {
        "uid": _parse_hex(row["uid"]),
        "name_en": str(row["name_en"] or ""),
        "gear_set_uid": _parse_hex(row["gear_set_uid"]),
        "gear_slot_type": str(row["gear_slot_type"] or "GST_None"),
        "gear_type": str(row["gear_type"] or "GT_Common"),
        "equip_limit": str(row["equip_limit"] or "CT_None"),
        "main_effect_random_uid": _parse_hex(row["main_effect_random_uid"]),
        "optional_effect_random_uid": _parse_hex(row["optional_effect_random_uid"]),
        "exclusive_effect_random_uid": _parse_hex(row["exclusive_effect_random_uid"]),
    }


def get_item_master(item_uid: int) -> dict | None:
    row = _q1("""
        SELECT "f1:uid_u32" AS uid, "f2:name_en" AS name_en, "f4:type_enum" AS type,
               "f5:grade_vi" AS grade, "f6:value_vi" AS value
        FROM item__f51_Item WHERE "f1:uid_u32" = ?""", (_to_hex(item_uid),))
    if row is None:
        return None
    return {
        "uid": _parse_hex(row["uid"]),
        "name_en": str(row["name_en"] or ""),
        "type": str(row["type"] or ""),
        "grade": _num(row["grade"]),
        "value": _num(row["value"]),
    }


def get_character_master(character_uid: int) -> dict | None:
    row = _q1("""
        SELECT "f1:uid_u32" AS uid, "f8:hp_vi" AS hp, "f9:attack_vi" AS atk,
               "f10:defence_vi" AS def, "f15:speed_u32" AS spd_hex, "f5:grade_vi" AS grade,
               "f6:element_enum" AS element, "f7:class_type_enum" AS class_type
        FROM character__f101_Character WHERE "f1:uid_u32" = ?""", (_to_hex(character_uid),))
    if row is None:
        return None
    return {
        "uid": _parse_hex(row["uid"]),
        "hp": _num(row["hp"]),
        "atk": _num(row["atk"]),
        "def": _num(row["def"]),
        "spd": _parse_float_hex(row["spd_hex"]),
        "grade": _num(row["grade"]) or 1,
        "element": str(row["element"] or ""),
        "class_type": str(row["class_type"] or ""),
    }


# ── character progression cost (awaken / promote / skill) ───────────────────
def get_awaken_cost(element: str, class_type: str, awake_step: int) -> dict | None:
    """character__f118_CharacterAwaken keyed by (element, class, current awaken
    step). Returns required items + fame price, or None if no row (max awaken)."""
    row = _q1('SELECT "_idx" i, "f6:price_msg" p FROM character__f118_CharacterAwaken '
              'WHERE "f2:element_enum" = ? AND "f3:class_type_enum" = ? AND "f4:awake_step_vi" = ?',
              (element, class_type, str(awake_step)))
    if row is None:
        return None
    items = _qall('SELECT "f1:item_uid_u32" u, "f2:amount_vi" a '
                  'FROM character__f118_CharacterAwaken_f5_RequiredItem WHERE "_parent_idx" = ?',
                  (row["i"],))
    return {"items": [{"uid": _parse_hex(x["u"]), "amount": _num(x["a"])} for x in items],
            "price": _parse_price(row["p"])}


def get_promote_cost(class_type: str, grade: int) -> dict | None:
    """character__f116_CharacterPromote keyed by (class, current grade). Returns
    required items + gold price, or None (max grade)."""
    row = _q1('SELECT "_idx" i, "f5:price_msg" p FROM character__f116_CharacterPromote '
              'WHERE "f2:class_type_enum" = ? AND "f3:promote_grade_vi" = ?',
              (class_type, str(grade)))
    if row is None:
        return None
    items = _qall('SELECT "f1:item_uid_u32" u, "f2:amount_vi" a '
                  'FROM character__f116_CharacterPromote_f4_RequiredItem WHERE "_parent_idx" = ?',
                  (row["i"],))
    return {"items": [{"uid": _parse_hex(x["u"]), "amount": _num(x["a"])} for x in items],
            "price": _parse_price(row["p"])}


def get_skill_upgrade_cost(element: str) -> dict:
    """character__f115_CharacterSkillUpgrade per-element gold price (the required
    skillbook item is client-specified in the request)."""
    row = _q1('SELECT "f6:price_msg" p FROM character__f115_CharacterSkillUpgrade '
              'WHERE "f2:element_enum" = ?', (element,))
    return _parse_price(row["p"]) if row else {"type": "GDT_Gold", "price": 0}


# ── shop (currency-exchange categories only) ────────────────────────────────
def _parse_reward_msg(msg) -> dict:
    try:
        j = json.loads(msg or "{}")
    except Exception:
        j = {}
    u = j.get("uid", "")
    uid = fnv1a32(u) if isinstance(u, str) and u and not u.startswith("0x") else _parse_hex(u)
    return {"type": j.get("type", ""), "uid": uid, "value": _num(j.get("value") or j.get("amount")) or 1}


# ShopCategory -> (item table, id column, price column, reward column). Only the
# receipt-free currency-exchange shops; package/cash/gacha categories are out of
# scope (they need MsgReceiptInfo / gacha resolution).
_EXCHANGE_SHOP = {
    "SC_SummonMileage": ("shop__f370_SummonMileageShop_f4_SummonMileageShopItem",
                         "f1:shop_item_uid_u32", "f3:price_msg", "f4:reward_msg"),
    "SC_Cube": ("shop__f369_CubeShop_f4_CubeShopItem",
                "f1:cube_shop_item_uid_u32", "f4:price_msg", "f2:reward_msg"),
}


def get_shop_exchange_item(category: str, shop_item_uid: int) -> dict | None:
    """Resolve a currency-exchange shop item -> {price, reward}. None if the
    category isn't a supported exchange shop or the item uid isn't found."""
    e = _EXCHANGE_SHOP.get(category)
    if not e:
        return None
    table, id_col, price_col, reward_col = e
    row = _q1(f'SELECT "{price_col}" p, "{reward_col}" r FROM "{table}" WHERE "{id_col}" = ?',
              (_to_hex(shop_item_uid),))
    if row is None:
        return None
    return {"price": _parse_price(row["p"]), "reward": _parse_reward_msg(row["r"])}


# Cash / package shops. On a dead game there's no Google Play, so these are
# granted for FREE (price ignored). Two reward shapes: a child reward table
# ({type, uid, value} rows) or a single goods_msg JSON.
#   category -> (item table, reward-child table, character-uid column | None)
_PACKAGE_CHILD = {
    "SC_TermPackage": ("shop__f353_TermPackageShopItem",
                       "shop__f353_TermPackageShopItem_f11_Reward", None),
    "SC_CharacterPackage": ("shop__f358_CharacterPackageShopItem",
                            "shop__f358_CharacterPackageShopItem_f6_Reward", "f12:character_uid_u32"),
    "SC_AlonePackage": ("shop__f363_CharacterAlonePackageShopItem",
                        "shop__f363_CharacterAlonePackageShopItem_f6_Reward", None),
}
#   category -> (item table, single goods_msg column)
_PACKAGE_GOODS = {
    "SC_Charge": ("shop__f354_ChargeShopItem", "f7:goods_msg"),
    "SC_FreePackage": ("shop__f360_FreePackageShopItem", "f4:goods_msg"),
}


def get_shop_package(category: str, shop_item_uid: int) -> dict | None:
    """Resolve a cash/package shop item -> {"rewards": [{type, uid, value}, ...]}.
    None if the category isn't a supported package or the item is unknown. Price
    is deliberately not returned — packages are granted free."""
    if category in _PACKAGE_CHILD:
        table, child, char_col = _PACKAGE_CHILD[category]
        sel = f'SELECT "_idx" i' + (f', "{char_col}" ch' if char_col else "")
        parent = _q1(f'{sel} FROM "{table}" WHERE "f1:uid_u32" = ?', (_to_hex(shop_item_uid),))
        if parent is None:
            return None
        rewards = []
        if char_col and parent["ch"]:
            rewards.append({"type": "GDT_Character", "uid": _parse_hex(parent["ch"]), "value": 1})
        for r in _qall(f'SELECT "f1:type_enum" t, "f2:uid_u32" u, "f3:value_vi" v '
                       f'FROM "{child}" WHERE "_parent_idx" = ? ORDER BY CAST("_child_idx" AS INTEGER)',
                       (parent["i"],)):
            rewards.append({"type": str(r["t"] or ""), "uid": _parse_hex(r["u"]), "value": _num(r["v"]) or 1})
        return {"rewards": rewards}

    if category in _PACKAGE_GOODS:
        table, col = _PACKAGE_GOODS[category]
        row = _q1(f'SELECT "{col}" g FROM "{table}" WHERE "f1:uid_u32" = ?', (_to_hex(shop_item_uid),))
        if row is None:
            return None
        rw = _parse_reward_msg(row["g"])
        return {"rewards": [rw] if rw["type"] else []}

    return None


def get_all_package_shop_item_uids(category: str) -> list[int]:
    """All shop_item_uids for a SC_TermPackage/SC_CharacterPackage/SC_AlonePackage/
    SC_Charge/SC_FreePackage category — same table map get_shop_package resolves
    against, so a listed uid is always a valid purchaseShopItemReq target."""
    if category in _PACKAGE_CHILD:
        table = _PACKAGE_CHILD[category][0]
    elif category in _PACKAGE_GOODS:
        table = _PACKAGE_GOODS[category][0]
    else:
        return []
    rows = _qall(f'SELECT "f1:uid_u32" AS uid FROM "{table}"')
    return [_parse_hex(r["uid"]) for r in rows]

SHOP_DISPLAY_TYPE_TO_CATEGORY = {
    "SIT_PackTerm": "SC_TermPackage",
    "SIT_PackCharacter": "SC_CharacterPackage",
    "SIT_PackAlone": "SC_AlonePackage",
    "SIT_PackFree": "SC_FreePackage",
    "SIT_ChargeGem": "SC_Charge",
    "SIT_ChargeSummonStone": "SC_Charge",
    "SIT_ChargeGold": "SC_Charge",
    "SIT_ChargeCostumeTicket": "SC_Charge",
    "SIT_ChargeAllThings": "SC_Charge",
}


def get_shop_display_tabs() -> list[dict]:
    """[{uid, category, item_uids: [...]}] for every evergreen shop__f351_ShopDisplay
    row — real tab uids + real child item uids, both drawn straight from master."""
    types = list(SHOP_DISPLAY_TYPE_TO_CATEGORY)
    placeholders = ",".join("?" for _ in types)
    rows = _qall(
        f'SELECT "_idx" idx, "f1:uid_u32" uid, "f5:shop_item_type_enum" t '
        f'FROM shop__f351_ShopDisplay WHERE "f5:shop_item_type_enum" IN ({placeholders})',
        types)
    out = []
    for r in rows:
        children = _qall(
            'SELECT "f1:shop_item_uid_u32" u FROM shop__f351_ShopDisplay_f11_ShopDisplayItem '
            'WHERE "_parent_idx" = ? ORDER BY CAST("_child_idx" AS INTEGER) ASC', (r["idx"],))
        out.append({
            "uid": _parse_hex(r["uid"]),
            "category": SHOP_DISPLAY_TYPE_TO_CATEGORY[str(r["t"])],
            "item_uids": [_parse_hex(c["u"]) for c in children],
        })
    return out


# ── gear gacha ("Alchemy", SC_Gacha) ────────────────────────────────────────
# Distinct from the character summon (summon__f85x). Backed by gacha__f65x:
# shop__f357_GachaShop (cost/count/type) -> f652_GachaCategory (rarity weights)
# -> f653_GachaSet (which gear set) -> gear__f201_Gear (the set's pieces).
def get_gacha_shop_item(shop_item_uid: int) -> dict | None:
    row = _q1("""SELECT "f2:count_vi" cnt, "f3:price_msg" p, "f4:ticket_msg" t,
                        "f5:gacha_type_enum" gt
                 FROM shop__f357_GachaShop WHERE "f1:uid_u32" = ?""", (_to_hex(shop_item_uid),))
    if row is None:
        return None
    ticket = None
    try:
        tj = json.loads(row["t"] or "null")
        if tj and tj.get("item_uid"):
            u = tj["item_uid"]
            ticket = {"item_uid": fnv1a32(u) if isinstance(u, str) and not u.startswith("0x") else _parse_hex(u),
                      "amount": _num(tj.get("amount")) or 1}
    except Exception:
        ticket = None
    return {"count": _num(row["cnt"]) or 1,
            "price": _parse_price(row["p"]) if row["p"] else None,
            "ticket": ticket,
            "gacha_type": str(row["gt"] or "")}


def get_all_gacha_shop_item_uids() -> list[int]:
    rows = _qall('SELECT "f1:uid_u32" AS uid FROM shop__f357_GachaShop')
    return [_parse_hex(r["uid"]) for r in rows]


def get_gacha_rarity_buckets(gacha_type: str) -> list[dict]:
    parent = _q1('SELECT "_idx" i FROM gacha__f652_GachaCategory WHERE "f2:type_enum" = ? LIMIT 1',
                 (gacha_type,))
    if parent is None:
        return []
    rows = _qall('SELECT "f1:gear_type_enum" gt, "f2:rare_vi" rr, "f3:category_prob_vi" p '
                 'FROM gacha__f652_GachaCategory_f4_GachaCategoryItem WHERE "_parent_idx" = ?',
                 (parent["i"],))
    return [{"gear_type": str(r["gt"] or ""), "rare": _num(r["rr"]), "prob": _num(r["p"])} for r in rows]


def get_gacha_sets(gacha_type: str, gear_type: str, rare: int) -> list[dict]:
    parent = _q1('SELECT "_idx" i FROM gacha__f653_GachaSet '
                 'WHERE "f2:type_enum" = ? AND "f4:gear_type_enum" = ? AND "f5:rare_vi" = ? LIMIT 1',
                 (gacha_type, gear_type, str(rare)))
    if parent is None:
        return []
    rows = _qall('SELECT "f1:gear_set_uid_u32" u, "f2:gear_set_prob_vi" p '
                 'FROM gacha__f653_GachaSet_f6_GachaSetItem WHERE "_parent_idx" = ?', (parent["i"],))
    return [{"gear_set_uid": _parse_hex(r["u"]), "prob": _num(r["p"])} for r in rows]


def get_gears_in_set(gear_set_uid: int) -> list[int]:
    rows = _qall('SELECT "f1:uid_u32" u FROM gear__f201_Gear WHERE "f3:gear_set_uid_u32" = ?',
                 (_to_hex(gear_set_uid),))
    return [_parse_hex(r["u"]) for r in rows]


# ── dispatch (expeditions) ──────────────────────────────────────────────────
def get_dispatch_duration(difficulty: str) -> int:
    """quest__f503_DispatchDisplay.dispatch_time by difficulty (used as the
    expedition timer in seconds)."""
    row = _q1('SELECT "f3:dispatch_time_vi" t FROM quest__f503_DispatchDisplay '
              'WHERE "f2:difficulty_enum" = ? LIMIT 1', (difficulty,))
    return _num(row["t"]) if row else 0


def get_dispatch_display_rewards(difficulty: str) -> list[dict]:
    """The reward types shown for a difficulty (quest__f503_DispatchDisplay_f4_Reward).
    Master leaves currency amounts at 0 (resolved from a reward group we don't
    unpack in V1), so the handler assigns difficulty-scaled amounts."""
    parent = _q1('SELECT "_idx" i FROM quest__f503_DispatchDisplay WHERE "f2:difficulty_enum" = ? LIMIT 1',
                 (difficulty,))
    if parent is None:
        return []
    rows = _qall('SELECT "f1:type_enum" t, "f2:uid_u32" u, "f3:value_vi" v '
                 'FROM quest__f503_DispatchDisplay_f4_Reward WHERE "_parent_idx" = ? '
                 'ORDER BY CAST("_child_idx" AS INTEGER)', (parent["i"],))
    return [{"type": str(r["t"] or ""), "uid": _parse_hex(r["u"]), "value": _num(r["v"])} for r in rows]


# ── gear effect pools ───────────────────────────────────────────────────────
def pick_gear_main_effect(random_uid: int, rare: int) -> int:
    if not random_uid:
        return 0
    parent = _q1('SELECT "_idx" AS idx FROM gear__f203_GearEffectRandomUid WHERE "f1:uid_u32" = ?',
                 (_to_hex(random_uid),))
    if parent is None:
        return 0
    matching = _qall(
        'SELECT "f1:effect_uid_u32" AS effect_uid '
        'FROM gear__f203_GearEffectRandomUid_f2_GearEffectRandomUidItem '
        'WHERE "_parent_idx" = ? AND "f3:rare_vi" = ? ORDER BY CAST("_child_idx" AS INTEGER) ASC',
        (parent["idx"], str(rare)))
    if matching:
        return _parse_hex(matching[0]["effect_uid"])
    any_rows = _qall(
        'SELECT "f1:effect_uid_u32" AS effect_uid '
        'FROM gear__f203_GearEffectRandomUid_f2_GearEffectRandomUidItem '
        'WHERE "_parent_idx" = ? ORDER BY CAST("_child_idx" AS INTEGER) ASC',
        (parent["idx"],))
    return _parse_hex(any_rows[0]["effect_uid"]) if any_rows else 0


def pick_gear_optional_effects(random_uid: int, rare: int, count: int) -> list[int]:
    if not random_uid or count <= 0:
        return []
    parent = _q1('SELECT "_idx" AS idx FROM gear__f205_GearEffectRandomUid WHERE "f1:uid_u32" = ?',
                 (_to_hex(random_uid),))
    if parent is None:
        return []
    rows = _qall(
        'SELECT "f1:effect_uid_u32" AS effect_uid '
        'FROM gear__f205_GearEffectRandomUid_f2_GearEffectRandomUidItem '
        'WHERE "_parent_idx" = ? AND "f3:rare_vi" = ? ORDER BY CAST("_child_idx" AS INTEGER) ASC',
        (parent["idx"], str(rare)))
    return [_parse_hex(r["effect_uid"]) for r in rows[:count]]


def get_gear_upgrade(rare: int, level: int) -> dict | None:
    row = _q1("""
        SELECT "f4:success_prob_u32" AS success_prob, "f5:upgrade_price_msg" AS upgrade_price_msg
        FROM gear__f209_GearUpgrade WHERE "f2:rare_vi" = ? AND "f3:upgrade_level_vi" = ?""",
              (str(rare), str(level)))
    if row is None:
        return None
    gold_cost = 0
    try:
        parsed = json.loads(str(row["upgrade_price_msg"] or "{}"))
        gold_cost = _num(parsed.get("price"))
    except Exception:
        gold_cost = 0
    return {"gold_cost": gold_cost, "success_prob": _parse_float_hex(row["success_prob"])}


# ── character level curve ───────────────────────────────────────────────────
def get_character_level_xp_to_next(grade: int, lev: int) -> int:
    row = _q1('SELECT "f4:exp_vi" AS exp_to_next FROM character__f103_CharacterLevel '
              'WHERE "f2:grade_vi" = ? AND "f3:lev_vi" = ?', (str(grade), str(lev)))
    return _num(row["exp_to_next"]) if row else 0


def get_max_lev_for_grade(grade: int) -> int:
    row = _q1('SELECT MAX(CAST("f3:lev_vi" AS INTEGER)) AS max_lev '
              'FROM character__f103_CharacterLevel WHERE "f2:grade_vi" = ?', (str(grade),))
    return (_num(row["max_lev"]) if row else 0) or 1


# ── summon (character/weapon gacha) ─────────────────────────────────────────
def _parse_price(msg) -> dict:
    try:
        j = json.loads(msg or "{}")
    except Exception:
        return {"type": "GDT_SummonStone", "uid": 0, "price": 0}
    u = j.get("uid")
    uid = fnv1a32(u) if isinstance(u, str) and u and not u.startswith(("0x", "0X")) else _parse_hex(u)
    return {"type": j.get("type", "GDT_SummonStone"), "uid": uid, "price": _num(j.get("price"))}


def _summon_pre_prices(idx) -> tuple[list[dict], list[dict]]:
    """f30/f31 child tables: the ticket-currency alternative to price_1/
    price_continuous (e.g. "pay 1 event ticket" instead of 50 summon stones)."""
    def _load(table):
        rows = _qall(f'SELECT "f1:type_enum" t, "f2:uid_u32" u, "f3:price_vi" p '
                     f'FROM "{table}" WHERE "_parent_idx" = ? ORDER BY CAST("_child_idx" AS INTEGER)',
                     (idx,))
        out = []
        for r in rows:
            u = r["u"]
            uid = fnv1a32(u) if isinstance(u, str) and u and not u.startswith(("0x", "0X")) else _parse_hex(u)
            out.append({"type": str(r["t"] or "GDT_SummonTicket"), "uid": uid, "price": _num(r["p"])})
        return out
    return (_load("summon__f851_Summon_f30_Price"), _load("summon__f851_Summon_f31_Price"))


_SUMMON_ROW_SQL = """
    SELECT "_idx" idx, "f1:uid_u32" uid, "f2:open_date_msg" open_dt, "f3:close_date_msg" close_dt,
           "f4:summon_type_enum" stype, "f5:summon_prob_uid_u32" prob_uid,
           "f8:event_prob_up_vi" prob_up, "f9:select_character_count_vi" select_cnt,
           "f10:summon_group_uid_u32" group_uid, "f11:banner_img_str" banner_img,
           "f12:banner_list_img_str" banner_list_img, "f13:name_u32" name,
           "f14:tab_name_u32" tab_name, "f15:desc_u32" desc_, "f16:info_desc_u32" info_desc,
           "f17:price_1_msg" p1, "f18:price_continuous_msg" pc, "f19:count_continuous_vi" count_cont,
           "f21:free_group_index_vi" free_idx, "f23:dialog_bg_str" dialog_bg,
           "f24:is_ongoing_vi" ongoing, "f25:weapon_display_u32" weapon_display,
           "f26:threed_place_str" threed_place, "f27:title_color_str" title_color,
           "f28:event_weapon_prob_up_vi" weapon_prob_up, "f29:summon_ceil_type_enum" ceil
    FROM summon__f851_Summon
"""


def _build_summon(row) -> dict:
    def _ts(msg):
        try:
            return _num(json.loads(msg or "{}").get("timestamp"))
        except Exception:
            return 0
    pre_1, pre_cont = _summon_pre_prices(row["idx"])
    return {
        "uid": _parse_hex(row["uid"]),
        "open_date": _ts(row["open_dt"]),
        "close_date": _ts(row["close_dt"]),
        "summon_type": str(row["stype"] or ""),
        "prob_uid": _parse_hex(row["prob_uid"]),
        "event_prob_up": _num(row["prob_up"]),
        "select_character_count": _num(row["select_cnt"]),
        "group_uid": _parse_hex(row["group_uid"]),
        "banner_img": row["banner_img"] or "",
        "banner_list_img": row["banner_list_img"] or "",
        "name": _parse_hex(row["name"]),
        "tab_name": _parse_hex(row["tab_name"]),
        "desc": _parse_hex(row["desc_"]),
        "info_desc": _parse_hex(row["info_desc"]),
        "price_1": _parse_price(row["p1"]),
        "price_continuous": _parse_price(row["pc"]),
        "count_continuous": _num(row["count_cont"]) or 10,
        "free_group_index": _num(row["free_idx"]),
        "dialog_bg": row["dialog_bg"] or "",
        "is_ongoing": bool(_num(row["ongoing"])),
        "weapon_display": _parse_hex(row["weapon_display"]),
        "threed_place": row["threed_place"] or "",
        "title_color": row["title_color"] or "",
        "event_weapon_prob_up": _num(row["weapon_prob_up"]),
        "ceil_type": str(row["ceil"] or "SCT_Normal"),
        "pre_price_1": pre_1,
        "pre_price_continuous": pre_cont,
    }


def get_summon(summon_uid: int) -> dict | None:
    """Full banner def from summon__f851_Summon: display text refs, dates,
    prob/group refs, per-pull and continuous (10x) price (+ ticket
    alternatives), pity ceiling type."""
    row = _q1(_SUMMON_ROW_SQL + ' WHERE "f1:uid_u32" = ?', (_to_hex(summon_uid),))
    return _build_summon(row) if row is not None else None

_SUMMON_TAB_TYPES = frozenset({
    "ST_SummonWeapon",
    "ST_SummonSelect",
    "ST_SummonTutorial",
    "ST_SummonCharacterSelect",
})


def get_active_summons() -> list[dict]:
    """Banners currently open for the summon menu (protocol 858 / TCT_Summon).

    Live traffic ships a short active set; we further restrict to the four
    evergreen types so DlgSummon only loads safe threedPlace assets
    (Summon / SummonCharacterSelect) and never the rotating event promos.
    Keep a banner when open_date <= now <= close_date and type is in
    _SUMMON_TAB_TYPES. Order: ongoing first, then higher master idx.
    """
    now = int(time.time())
    rows = _qall(_SUMMON_ROW_SQL +
                 ' ORDER BY CAST("f24:is_ongoing_vi" AS INTEGER) DESC, CAST("_idx" AS INTEGER) DESC')
    out: list[dict] = []
    for r in rows:
        banner = _build_summon(r)
        if banner.get("summon_type") not in _SUMMON_TAB_TYPES:
            continue
        open_ts = int(banner.get("open_date") or 0)
        close_ts = int(banner.get("close_date") or 0)
        if open_ts <= now <= close_ts:
            out.append(banner)
    return out[:4]


def get_summon_prob_items(prob_uid: int) -> list[dict]:
    """f852 rarity/type distribution: prob_vi is out of 100000."""
    parent = _q1('SELECT "_idx" i FROM summon__f852_SummonProb WHERE "f1:uid_u32" = ?', (_to_hex(prob_uid),))
    if parent is None:
        return []
    rows = _qall("""
        SELECT "f1:summon_reward_type_enum" t, "f2:rare_vi" rare, "f5:prob_vi" prob,
               "f3:is_ceiling_guarantee_vi" ceil, "f4:selectable_vi" sel, "f6:replace_mileage_msg" mil
        FROM summon__f852_SummonProb_f4_SummonProbItem WHERE "_parent_idx" = ?
        ORDER BY CAST("_child_idx" AS INTEGER)""", (parent["i"],))
    out = []
    for r in rows:
        mileage = 0
        try:
            mileage = _num(json.loads(r["mil"] or "{}").get("value"))
        except Exception:
            mileage = 0
        out.append({"reward_type": str(r["t"] or ""), "rare": _num(r["rare"]),
                    "prob": _num(r["prob"]), "is_ceiling_guarantee": bool(_num(r["ceil"])),
                    "selectable": bool(_num(r["sel"])),
                    "replace_mileage": mileage})
    return out


def get_summon_group_items(group_uid: int) -> list[dict]:
    """f853 pool: each item's reward_msg -> {gdt_type, uid(str->FNV), value, prob}."""
    parent = _q1('SELECT "_idx" i FROM summon__f853_SummonGroup WHERE "f1:uid_u32" = ?', (_to_hex(group_uid),))
    if parent is None:
        return []
    rows = _qall("""
        SELECT "f1:summon_reward_type_enum" t, "f2:rare_vi" rare,
               "f3:reward_msg" msg, "f5:prob_vi" prob
        FROM summon__f853_SummonGroup_f2_SummonGroupItem WHERE "_parent_idx" = ?
        ORDER BY CAST("_child_idx" AS INTEGER)""", (parent["i"],))
    out = []
    for r in rows:
        try:
            j = json.loads(r["msg"] or "{}")
        except Exception:
            j = {}
        uid_str = j.get("uid", "")
        out.append({"reward_type": str(r["t"] or ""), "rare": _num(r["rare"]),
                    "gdt_type": j.get("type", ""),
                    "uid": fnv1a32(uid_str) if isinstance(uid_str, str) and uid_str else 0,
                    "uid_str": uid_str, "value": _num(j.get("value")) or 1,
                    "prob": _num(r["prob"])})
    return out


# ── premium event (Primeval Legacy newcomer) ────────────────────────────────
def _ts_from_msg(msg) -> int:
    try:
        return _num(json.loads(msg or "{}").get("timestamp"))
    except Exception:
        return 0


def _open_condition_from_msg(msg) -> dict:
    try:
        j = json.loads(msg or "{}")
    except Exception:
        return {}
    out = {}
    if j.get("condition"):
        out["condition"] = j["condition"]
    if "value" in j:
        out["value"] = _num(j.get("value"))
    if j.get("uid"):
        u = j["uid"]
        out["uid"] = fnv1a32(u) if isinstance(u, str) and u and not str(u).startswith(("0x", "0X")) else _parse_hex(u)
    return out


def get_newcomer_premium_event_season() -> dict | None:
    """MsgPremiumEventSeason for Primeval Legacy newcomer (row 0 / PET_NewAndOriginalUser,
    COC_DaysFromSignup 15). Used in TCT_Lobby gameData.premiumEventSeason."""
    row = _q1(
        'SELECT * FROM festival__f1750_PremiumEventSeason '
        'WHERE "f2:event_type_enum" = ? AND "f16:is_period_vi" = ? '
        'ORDER BY CAST("_idx" AS INTEGER) LIMIT 1',
        ("PET_NewAndOriginalUser", "0"),
    )
    if row is None:
        # Fallback: first season row.
        row = _q1(
            'SELECT * FROM festival__f1750_PremiumEventSeason '
            'ORDER BY CAST("_idx" AS INTEGER) LIMIT 1'
        )
    if row is None:
        return None
    idx = row["_idx"]
    items_rows = _qall(
        'SELECT "f1:index_vi" i, "f2:mission_group_uid_u32" g, '
        '"f3:mission_type_enum" t, "f4:sub_mission_group_vi" sub '
        'FROM festival__f1750_PremiumEventSeason_f7_PremiumEventMissionGroupItem '
        'WHERE "_parent_idx" = ? ORDER BY CAST("_child_idx" AS INTEGER)',
        (idx,),
    )
    items = []
    for ir in items_rows:
        it = {
            "index": _num(ir["i"]),
            "missionGroupUid": _parse_hex(ir["g"]),
            "missionType": str(ir["t"] or "PEMT_Sub"),
        }
        sub = _num(ir["sub"])
        if sub:
            it["subMissionGroup"] = sub
        items.append(it)
    return {
        "uid": _parse_hex(row["f1:uid_u32"]),
        "eventType": str(row["f2:event_type_enum"] or "PET_NewAndOriginalUser"),
        "openDate": {"timestamp": str(_ts_from_msg(row["f3:open_date_msg"]))},
        "closeDate": {"timestamp": str(_ts_from_msg(row["f4:close_date_msg"]))},
        "openCondition": _open_condition_from_msg(row["f5:open_condition_msg"]),
        "eventStartCondition": _parse_hex(row["f6:event_start_condition_u32"]),
        "items": items,
        "bannerPrefab": row["f8:banner_prefab_str"] or "BannerEventPremiumProphecy",
        "bannerImg": row["f9:banner_img_str"] or "BannerPremiumEvent_Prophecy",
        "bannerTitle": _parse_hex(row["f10:banner_title_u32"]),
        "bannerTag": _parse_hex(row["f11:banner_tag_u32"]),
        "bannerBgColor": row["f12:banner_bg_color_str"] or "160a71",
        "bannerTitleColor": row["f13:banner_title_color_str"] or "ff71f3",
        "giftSender": _parse_hex(row["f14:gift_sender_u32"]),
        "giftMsg": _parse_hex(row["f15:gift_msg_u32"]),
        "isPeriod": bool(_num(row["f16:is_period_vi"])),
    }


def get_newcomer_premium_event_user_info() -> dict | None:
    """MsgUserPremiumEventSeason for protocol 2050 — season in PEMS_Progress
    with every mission listed at count=0 (banner shows; claims still stub)."""
    season = get_newcomer_premium_event_season()
    if not season:
        return None
    mission_list = []
    for it in season.get("items") or []:
        g_uid = it.get("missionGroupUid") or 0
        g = _q1(
            'SELECT "_idx" i FROM festival__f1751_PremiumEventMissionGroup WHERE "f1:uid_u32"=?',
            (_to_hex(g_uid),),
        )
        if g is None:
            continue
        mrows = _qall(
            'SELECT "f2:event_mission_uid_u32" u '
            'FROM festival__f1751_PremiumEventMissionGroup_f12_PremiumEventMissionListItem '
            'WHERE "_parent_idx"=? ORDER BY CAST("_child_idx" AS INTEGER)',
            (g["i"],),
        )
        for mr in mrows:
            mission_list.append({
                "missionUid": _parse_hex(mr["u"]),
                "count": 0,
                "receiveRewardIdx": 0,
                "seasonUid": season["uid"],
            })
    group_list = []
    for it in season.get("items") or []:
        group_list.append({
            "groupUid": it.get("missionGroupUid") or 0,
            "progress": 0,
        })
    return {
        "uid": season["uid"],
        "eventState": "PEMS_Progress",
        "missionList": mission_list,
        "groupList": group_list,
    }
