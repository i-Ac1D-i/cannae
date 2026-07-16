"""Game-logic helpers. Ports cannae core/energy.ts, combat_power.ts,
inventory.ts, rewards.ts, battle.ts into one module.

These sit above the store (they read/write user rows) and above master
(stat / reward / effect-pool lookups), and below the handlers.
"""
import json
import time

from . import master, store
from .constants import ENERGY_CHARGE_TICK_SEC, ENERGY_PER_TICK, summon_ceiling

# ── energy (core/energy.ts) ─────────────────────────────────────────────────
def apply_energy_charge(user: dict) -> dict:
    """Recompute energy from the last checkpoint, persisting when it advances.
    Idempotent; returns the (possibly refreshed) user row."""
    now = int(time.time())
    energy = user["energy"]
    ts = user["energy_update_date"] or now

    if energy < user["max_energy"]:
        elapsed = max(0, now - ts)
        ticks = elapsed // ENERGY_CHARGE_TICK_SEC
        if ticks > 0:
            cap = user["max_energy"] - energy
            add = min(cap, ticks * ENERGY_PER_TICK)
            energy += add
            consumed_ticks = -(-add // ENERGY_PER_TICK)  # ceil
            ts += consumed_ticks * ENERGY_CHARGE_TICK_SEC
            if energy >= user["max_energy"]:
                ts = now
    else:
        ts = now

    if energy != user["energy"] or ts != user["energy_update_date"]:
        store.update_energy_state(energy, ts, user["user_id"])
        return {**user, "energy": energy, "energy_update_date": ts}
    return user


def spend_energy(user: dict, cost: int) -> dict:
    """Deduct `cost` and persist. Caller verifies user.energy >= cost first."""
    if cost <= 0:
        return user
    energy = max(0, user["energy"] - cost)
    ts = int(time.time())
    store.update_energy_state(energy, ts, user["user_id"])
    return {**user, "energy": energy, "energy_update_date": ts}


# ── combat power (core/combat_power.ts) ─────────────────────────────────────
_BASE_HP_WEIGHT = 1
_BASE_ATK_WEIGHT = 10
_BASE_DEF_WEIGHT = 10
_BASE_SPD_WEIGHT = 10
_GRADE_STEP = 0.30
_AWAKEN_STEP = 0.15
_LEV_STEP = 0.05
_GEAR_RARE_BONUS = 50
_GEAR_LEV_BONUS = 30


def compute_combat_power(character: dict, equipped_gears, master_override: dict | None = None) -> int:
    """Server-authoritative CP heuristic (see cannae combat_power.ts): always
    >0, monotonic in gear/rare/lev, scaled by grade/awaken/lev. Exact parity
    with live LOH is out of scope."""
    m = master_override or master.get_character_master(character["character_uid"])
    if not m:
        return 1
    base_sum = (m["hp"] * _BASE_HP_WEIGHT + m["atk"] * _BASE_ATK_WEIGHT
                + m["def"] * _BASE_DEF_WEIGHT + m["spd"] * _BASE_SPD_WEIGHT)
    grade_mult = 1 + max(0, character["grade"] - 1) * _GRADE_STEP
    awaken_mult = 1 + max(0, character["awaken"] - 1) * _AWAKEN_STEP
    lev_mult = 1 + max(0, character["lev"] - 1) * _LEV_STEP
    gear_bonus = sum(g["rare"] * _GEAR_RARE_BONUS + g["lev"] * _GEAR_LEV_BONUS for g in equipped_gears)
    cp = base_sum * grade_mult * awaken_mult * lev_mult + gear_bonus
    return max(1, int(cp))


# ── inventory (core/inventory.ts) ───────────────────────────────────────────
_OPTIONAL_EFFECT_ROLL_COUNT = 2


def grant_gear(user_id: str, gear_uid: int, grade: int) -> dict | None:
    """Insert a new gear instance at `grade` (star rating). Returns None if the
    gear_uid isn't in master (caller skips the wire entry)."""
    m = master.get_gear_master(gear_uid)
    if not m:
        return None
    safe_grade = grade if grade > 0 else 1
    main_effect_uid = master.pick_gear_main_effect(m["main_effect_random_uid"], safe_grade)
    optional_effects = master.pick_gear_optional_effects(
        m["optional_effect_random_uid"], safe_grade, _OPTIONAL_EFFECT_ROLL_COUNT)
    return store.insert_gear({
        "user_id": user_id,
        "gear_uid": store.u32(gear_uid),
        "equip_yn": 0,
        "rare": safe_grade,
        "lev": 0,
        "main_effect_uid": store.u32(main_effect_uid),
        "born_optional_effect_count": len(optional_effects),
        "optional_effects": json.dumps([store.u32(e) for e in optional_effects]),
        "exclusive_effect_character_uid": 0,
        "exclusive_effect_uid": 0,
        "lock_yn": 0,
        "update_timestamp": int(time.time()),
        "equip_to_user_character_id": 0,
        "equip_to_slot_type": 0,
    })


def grant_item(user_id: str, item_uid: int, delta: int) -> dict | None:
    if delta <= 0:
        return None
    if not master.get_item_master(item_uid):
        return None
    return store.add_item(user_id, item_uid, delta)


# ── rewards (core/rewards.ts) ───────────────────────────────────────────────
_RESOURCE_COLUMN_BY_TYPE = {
    "GDT_Gold": "gold",
    "GDT_CashGem": "cash_gem",
    "GDT_FreeGem": "free_gem",
    "GDT_Fame": "fame",
    "GDT_Cube": "cube",
    "GDT_Gem": "summon_stone",    
    "GDT_SummonStone": "summon_stone",
}


def apply_mission_rewards(user: dict, rewards: list[dict]) -> dict:
    """Apply reward entries to the user row, returning {"user", "stuffRewards"}.
    Currencies fold into the row (one persisted UPDATE); GDT_Gear/GDT_Item route
    into the inventory helpers and carry their sub-message on the wire echo."""
    nxt = dict(user)
    stuff_rewards = []
    mutated = False

    for r in rewards:
        col = _RESOURCE_COLUMN_BY_TYPE.get(r["type"])
        if col:
            nxt[col] = nxt[col] + r["value"]
            mutated = True
            stuff_rewards.append({"type": r["type"], "deltaAmount": r["value"]})
            continue
        if r["type"] == "GDT_Gear":
            row = grant_gear(nxt["user_id"], r["uid"], r["value"])
            if not row:
                print(f"apply_mission_rewards: GDT_Gear uid=0x{r['uid']:x} master missing")
                continue
            stuff_rewards.append({"type": "GDT_Gear", "deltaAmount": 1,
                                  "userGear": store.build_msg_user_gear(row)})
            continue
        if r["type"] in ("GDT_Item", "GDT_ExpItem"):
            row = grant_item(nxt["user_id"], r["uid"], r["value"])
            if not row:
                print(f"apply_mission_rewards: {r['type']} uid=0x{r['uid']:x} master missing")
                continue
            stuff_rewards.append({"type": r["type"], "deltaAmount": r["value"],
                                  "userItem": store.build_msg_user_item(row)})
            continue
        print(f"apply_mission_rewards: unhandled reward type={r['type']} value={r['value']}")
        stuff_rewards.append({"type": r["type"] or "GDT_None", "deltaAmount": r["value"]})

    if mutated:
        store.update_resources(nxt["gold"], nxt["cash_gem"], nxt["free_gem"],
                               nxt["fame"], nxt["cube"], nxt["summon_stone"], nxt["user_id"])
    return {"user": nxt, "stuffRewards": stuff_rewards}


def grant_reward(user: dict, gdt_name: str, uid: int, amount: int):
    """Grant one reward (by GlobalDataType name), persisting to the right store.
    Returns (updated_user_dict, stuff_reward_dict). Shared by gifts + shop.
    GDT_Character is granted but its wire MsgUserCharacter is surfaced on the
    next login rather than inline (avoids the handler<->gamelogic import cycle)."""
    sr = {"type": gdt_name, "deltaAmount": amount}
    col = _RESOURCE_COLUMN_BY_TYPE.get(gdt_name)
    if col:
        user = {**user, col: user[col] + amount}
        store.update_resources(user["gold"], user["cash_gem"], user["free_gem"],
                               user["fame"], user["cube"], user["summon_stone"], user["user_id"])
        return user, sr
    if gdt_name == "GDT_SummonMileage":
        store.add_summon_mileage(user["user_id"], amount)
        return {**user, "summon_mileage": user.get("summon_mileage", 0) + amount}, sr
    if gdt_name == "GDT_Energy":
        store.add_energy(user["user_id"], amount)
        return {**user, "energy": user["energy"] + amount}, sr
    if gdt_name in ("GDT_ExpItem", "GDT_Item"):
        sr["userItem"] = store.build_msg_user_item(store.add_item(user["user_id"], uid, amount))
        return user, sr
    if gdt_name == "GDT_Gear":
        row = grant_gear(user["user_id"], uid, amount or 1)
        if row:
            sr["userGear"] = store.build_msg_user_gear(row)
        return user, sr
    if gdt_name == "GDT_Character":
        row = store.find_character_by_uid(user["user_id"], uid)
        if not row:
            row = store.insert_character(user["user_id"], uid, 5)
        # Surface the MsgUserCharacter so the client adds it to the live roster
        # on claim (matches summon) instead of only showing it after a relog.
        # Deferred import breaks the gamelogic<->handlers module cycle.
        from .handlers._shared import build_msg_user_character_wire
        sr["userCharacter"] = build_msg_user_character_wire(row, store.now_sec())
        return user, sr
    # Any other GDT whose uid resolves to an item master row is an inventory
    # item (GDT_GearMaterial, GDT_PromoteStone, GDT_SummonTicket, ...): grant it
    # like GDT_ExpItem so mailbox/admin item gifts of every sub-type actually
    # land in user_items instead of being a delta-only echo.
    if uid and master.get_item_master(uid):
        sr["userItem"] = store.build_msg_user_item(store.add_item(user["user_id"], uid, amount))
        return user, sr
    return user, sr  # unknown type -> delta-only echo


# ── battle sessions (core/battle.ts) ────────────────────────────────────────
_battle_sessions: dict[str, dict] = {}
_next_battle_id = 100000


def issue_battle_id() -> str:
    global _next_battle_id
    _next_battle_id += 1
    return str(_next_battle_id)


def register_battle(session: dict) -> None:
    _battle_sessions[session["battleId"]] = session


def consume_battle(battle_id: str) -> dict | None:
    """Single-use get+delete. battleEnd is the only consumer."""
    return _battle_sessions.pop(battle_id, None)


# ── summon / gacha (summon__f85x) ───────────────────────────────────────────
import random as _random

# Summon cost currency (GlobalDataType) -> user-row column.
_SUMMON_COST_COLUMN = {
    "GDT_SummonStone": "summon_stone", "GDT_Gem": "summon_stone",
    "GDT_FreeGem": "free_gem", "GDT_CashGem": "cash_gem", "GDT_Gold": "gold",
}
# Weapon relic tier by summon reward type (Basic < Elegant < Desperado).
_WEAPON_TIER = {"SRT_WeaponBasic": 4, "SRT_WeaponElegant": 5, "SRT_WeaponDesperado": 6}


def _weighted_pick(items: list[dict]):
    """Pick one item weighted by its 'prob'. Falls back to uniform if all zero."""
    total = sum(max(0, i["prob"]) for i in items)
    if total <= 0:
        return _random.choice(items)
    r = _random.uniform(0, total)
    acc = 0.0
    for i in items:
        acc += max(0, i["prob"])
        if r <= acc:
            return i
    return items[-1]


def do_summon(user: dict, banner: dict, continuous: bool, select_uids: list[int] | None = None) -> dict:
    """Roll a summon against the real master tables. Returns structured outcomes
    (rows already granted / persisted) for the handler to render into wire
    MsgStuffReward entries. Cost is currency, or a ticket item when the price
    (or, on insufficient currency, a pre_price alternative) is GDT_SummonTicket
    — mirrors do_gear_gacha's ticket-fallback pattern, confirmed against a real
    capture where 457 stones < 500 fell back to consuming 10 tickets. Mileage
    banked, pity bumped.

    select_uids narrows the "selectable" probability bucket (f852.selectable)
    to the caller's chosen pool — verified against a real Contract Summon
    capture where both 5-star-character procs landed inside the requested
    selectUids set, never outside it. Not a hard "guaranteed" pick — it only
    applies when that bucket procs at its normal probability.

    Probability parity note: rarity/type comes straight from f852 (prob_vi/100000)
    and the specific character/weapon from f853 (weighted by its prob_vi). The
    hard pity ceiling guarantee is forced once `count >= ceiling` and reset on
    any guarantee-hit (natural or forced)."""
    n = banner["count_continuous"] if continuous else 1
    price = banner["price_continuous"] if continuous else banner["price_1"]
    pre_prices = banner.get("pre_price_continuous" if continuous else "pre_price_1") or []
    cost = price["price"]

    consumed_item_uid, consumed_item_amount = None, 0
    cost_col = None
    if price["type"] == "GDT_SummonTicket":
        owned = store.find_item(user["user_id"], price["uid"])
        if not owned or owned["item_count"] < cost:
            return {"error": "ErrorUserSummonStoneInsufficient"}
        consumed_item_uid, consumed_item_amount = price["uid"], cost
    else:
        cost_col = _SUMMON_COST_COLUMN.get(price["type"], "summon_stone")
        if user[cost_col] < cost:
            tk = next((p for p in pre_prices if p["type"] == "GDT_SummonTicket"), None)
            owned = store.find_item(user["user_id"], tk["uid"]) if tk else None
            if tk and owned and owned["item_count"] >= tk["price"]:
                consumed_item_uid, consumed_item_amount = tk["uid"], tk["price"]  # pay with a ticket
                cost_col = None
            else:
                return {"error": "ErrorUserSummonStoneInsufficient"}

    prob_items = master.get_summon_prob_items(banner["prob_uid"])
    group_items = master.get_summon_group_items(banner["group_uid"])
    if not prob_items or not group_items:
        return {"error": "ErrorDataInvalid"}
    ceiling = summon_ceiling(banner["summon_type"])
    ceil_item = next((p for p in prob_items if p["is_ceiling_guarantee"]), None)
    count = (store.get_summon_count(user["user_id"], banner["summon_type"]) or {}).get("count", 0)
    select_set = set(select_uids) if select_uids else None

    outcomes = []
    total_mileage = 0
    for _ in range(n):
        count += 1
        pi = _weighted_pick(prob_items)
        if ceil_item and ceiling > 0 and count >= ceiling and not pi["is_ceiling_guarantee"]:
            pi = ceil_item  # hard pity: force the guaranteed 5-star
        pool = [g for g in group_items
                if g["reward_type"] == pi["reward_type"] and g["rare"] == pi["rare"]]
        if pi["selectable"] and select_set:
            narrowed = [g for g in pool if g["uid"] in select_set]
            if narrowed:
                pool = narrowed
        mil = pi["replace_mileage"] or 1
        if not pool:  # prob bucket with no pool row -> mileage
            total_mileage += mil
            outcomes.append({"kind": "mileage", "value": mil})
        else:
            gi = _weighted_pick(pool)
            if gi["gdt_type"] == "GDT_Character":
                if store.find_character_by_uid(user["user_id"], gi["uid"]):
                    total_mileage += mil  # dupe -> mileage
                    outcomes.append({"kind": "mileage", "value": mil})
                else:
                    row = store.insert_character(user["user_id"], gi["uid"], gi["rare"] or 5)
                    outcomes.append({"kind": "character", "row": row, "replace_mileage": mil})
            elif gi["gdt_type"] == "GDT_Weapon":
                tier = _WEAPON_TIER.get(pi["reward_type"], gi["rare"] or 4)
                row = store.insert_weapon(user["user_id"], gi["uid"], tier)
                outcomes.append({"kind": "weapon", "row": row, "replace_mileage": mil})
            else:
                total_mileage += gi["value"]
                outcomes.append({"kind": "mileage", "value": gi["value"]})
        if pi["is_ceiling_guarantee"]:  # a 5-star character resets the ceiling
            count = 0

    # persist cost + mileage + pity counter
    if cost_col:
        currencies = {c: user[c] for c in ("gold", "cash_gem", "free_gem", "fame", "cube", "summon_stone")}
        currencies[cost_col] = currencies.get(cost_col, user[cost_col]) - cost
        store.update_resources(currencies["gold"], currencies["cash_gem"], currencies["free_gem"],
                               currencies["fame"], currencies["cube"], currencies["summon_stone"],
                               user["user_id"])
    if consumed_item_uid:
        store.consume_item(user["user_id"], consumed_item_uid, consumed_item_amount)
    if total_mileage:
        store.add_summon_mileage(user["user_id"], total_mileage)
    pity = store.set_summon_count(user["user_id"], banner["summon_type"], count, banner["ceil_type"])

    return {"outcomes": outcomes, "user": store.find_by_user_id(user["user_id"]),
            "pity": pity, "consumed_item_uid": consumed_item_uid}


def do_gear_gacha(user: dict, shop_item: dict) -> dict:
    """Gear gacha ("Alchemy", SC_Gacha): weighted rarity (f652) -> gear set
    (f653) -> a piece from that set (gear__f201) -> grant_gear (which rolls the
    gear's effects). Cost is gems, with a gacha-ticket fallback. Returns
    {"gears": [row, ...], "user": refreshed}."""
    count = shop_item["count"]
    price = shop_item["price"]

    cost_col, cost_amt = None, 0
    if price and price["price"] > 0:
        cost_col = _RESOURCE_COLUMN_BY_TYPE.get(price["type"])
        cost_amt = price["price"]
        if cost_col and user[cost_col] < cost_amt:
            tk = shop_item.get("ticket")
            owned = store.find_item(user["user_id"], tk["item_uid"]) if tk else None
            if tk and owned and owned["item_count"] >= tk["amount"]:
                store.consume_item(user["user_id"], tk["item_uid"], tk["amount"])  # pay with a ticket
                cost_col, cost_amt = None, 0
            else:
                return {"error": "ErrorUserGemInsufficient"}

    buckets = master.get_gacha_rarity_buckets(shop_item["gacha_type"])
    if not buckets:
        return {"error": "ErrorDataInvalid"}

    gears = []
    for _ in range(count):
        b = _weighted_pick(buckets)
        sets = master.get_gacha_sets(shop_item["gacha_type"], b["gear_type"], b["rare"])
        if not sets:
            continue
        pool = master.get_gears_in_set(_weighted_pick(sets)["gear_set_uid"])
        if not pool:
            continue
        row = grant_gear(user["user_id"], _random.choice(pool), b["rare"])
        if row:
            gears.append(row)

    if cost_col and cost_amt:
        user = {**user, cost_col: user[cost_col] - cost_amt}
        store.update_resources(user["gold"], user["cash_gem"], user["free_gem"],
                               user["fame"], user["cube"], user["summon_stone"], user["user_id"])
    return {"gears": gears, "user": store.find_by_user_id(user["user_id"])}
