"""Character/weapon summon (gacha). Real generated handler for proto Summon (1251)
backed by the summon__f85x master tables — rolls actual outcomes, deducts summon
stones or tickets, grants characters/weapons, converts dupes to mileage, tracks
pity. getSummonTabListReq (1254) delivers the banner catalog itself, bundled
with a piggybacked getTimeControlItemDataRsp/858 the same way genuine traffic
does — a lone 1254 response with no 858 companion leaves the client with no
banners to show, which is why the summon menu never opened.

The 858 catalog must stay small (live ~8 active banners). Shipping the full
~189-row master roster (~35 KB wire) makes DlgSummon freeze / fail to open.
master.get_active_summons() filters to open-window + is_ongoing only.
"""
import time

from .. import gamelogic, master, store
from ..dispatch import handler
from ._shared import build_msg_user_character_wire


def _stuff_reward(outcome: dict, now: int) -> dict:
    kind = outcome["kind"]
    if kind == "character":
        reward = {"type": "GDT_Character", "deltaAmount": 1,
                  "userCharacter": build_msg_user_character_wire(outcome["row"], now)}
    elif kind == "weapon":
        reward = {"type": "GDT_Weapon", "deltaAmount": 1,
                  "userWeapon": store.build_msg_user_weapon(outcome["row"])}
    else:  # mileage (off-banner bucket or dupe conversion)
        return {"type": "GDT_SummonMileage", "deltaAmount": outcome["value"]}
    if "replace_mileage" in outcome:
        # Real captures carry this on every character/weapon grant, including
        # first-time (non-dupe) ones, as a "would-convert-to-mileage-on-dupe"
        # preview — noApply stays true here since store.do_summon only reaches
        # this branch for a genuinely new (non-dupe) grant.
        reward["replaceReward"] = {"noApply": True, "type": "GDT_SummonMileage",
                                    "deltaAmount": outcome["replace_mileage"]}
    return reward


@handler("summonReq")
def handle_summon(req: dict):
    access_token = req.get("token", "")
    inner = req.get("summonReq") or {}
    summon_uid = store.u32(inner.get("summonUid") or 0)
    continuous = bool(inner.get("isContinuousSummon"))
    select_uids = [store.u32(x) for x in (inner.get("selectUids") or [])]

    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 1251, "result": "ErrorPacketTokenInvalid", "summonRsp": {}}

    banner = master.get_summon(summon_uid)
    if not banner:
        # Event/promotion banners rotate out of the master snapshot; can't roll
        # a banner we don't have. Empty-body error keeps the client's dispatch
        # table happy without faking a pull.
        print(f"summonReq: summonUid=0x{summon_uid:x} not in master (expired/event banner)")
        return {"protocolId": 1251, "result": "ErrorDataInvalid", "summonRsp": {}}

    result = gamelogic.do_summon(user, banner, continuous, select_uids or None)
    if result.get("error"):
        return {"protocolId": 1251, "result": result["error"], "summonRsp": {}}

    now = int(time.time())
    stuff_rewards = [_stuff_reward(o, now) for o in result["outcomes"]]
    pity = result["pity"]

    rsp = {
        "user": store.build_msg_user(result["user"]),
        "summonUid": summon_uid,
        "summonStuffRewards": stuff_rewards,
        "userSummonCount": {
            "summonType": pity["summon_type"],
            "summonCount": pity["count"],
            "summonCeilType": pity["ceil_type"],
        },
    }
    # Real captures only carry userItem when a ticket was actually spent.
    if result.get("consumed_item_uid"):
        row = store.find_item(user["user_id"], result["consumed_item_uid"])
        if row:
            rsp["userItem"] = store.build_msg_user_item(row)

    return {"protocolId": 1251, "summonRsp": rsp}


# Live traffic always attaches this featured-hero group on ST_SummonTutorial /
# ST_SummonCharacterSelect (RESPONSE_Haiko_250). Master f6 is garbage (literal
# "4"); inventing [4] NREs the client. Hardcode the known-good capture uid.
_EVENT_CHARACTER_GROUP_BY_UID = {
    2621259754: [3501968142],  # ST_SummonTutorial
    959718180: [3501968142],   # ST_SummonCharacterSelect (2000days)
}


def _msg_price_or_omit(price: dict | None) -> dict | None:
    """Live omits MsgPrice when price is 0 (free tutorial pull). Emitting
    {type: GDT_SummonStone} with no price confuses the free-summon path."""
    if not price:
        return None
    if int(price.get("price") or 0) <= 0 and int(price.get("uid") or 0) == 0:
        # Keep ticket-priced zeros (uid set) but drop empty stone stubs.
        if (price.get("type") or "") in ("GDT_SummonStone", "GDT_Gem", ""):
            return None
    return price


def _msg_summon(b: dict) -> dict:
    # Field names are the wire (protobuf.js) camelCase forms, NOT the capture
    # JSON keys verbatim: pre_price_1 -> prePrice1 (not "prePrice_1" — the
    # codec's ignore_unknown_fields=True silently drops anything it doesn't
    # recognize, so a copy-pasted capture key here would look right locally
    # and then quietly ship no ticket-price data at all).
    #
    # Date window is widened far beyond the master open/close: if the client
    # still has a broken ticket.currentTime (seen as ~-14368 when serverTime
    # was never piggybacked), a real 2023–2100 window filters EVERY banner
    # out. Evergreen banners are always-on; use a window that survives a
    # negative clock while remaining valid for a healthy epoch.
    msg = {
        "uid": b["uid"],
        "openDate": {"timestamp": str(-86400 * 365 * 50)},   # ~50y before epoch
        "closeDate": {"timestamp": str(4102444800)},         # 2100-01-01
        "summonType": b["summon_type"],
        "summonProbUid": b["prob_uid"],
        "eventProbUp": b["event_prob_up"],
        "selectCharacterCount": b["select_character_count"],
        "summonGroupUid": b["group_uid"],
        "bannerImg": b["banner_img"],
        "bannerListImg": b["banner_list_img"],
        "name": b["name"],
        "tabName": b["tab_name"],
        "desc": b["desc"],
        "infoDesc": b["info_desc"],
        "countContinuous": b["count_continuous"],
        "freeGroupIndex": b["free_group_index"],
        "dialogBg": b["dialog_bg"],
        "isOngoing": True,  # force evergreen so client tab filters keep them
        "weaponDisplay": b["weapon_display"],
        "threedPlace": b["threed_place"],
        "titleColor": b["title_color"],
        "eventWeaponProbUp": b["event_weapon_prob_up"],
        "summonCeilType": b["ceil_type"],
    }
    p1 = _msg_price_or_omit(b.get("price_1"))
    pc = _msg_price_or_omit(b.get("price_continuous"))
    if p1 is not None:
        msg["price1"] = p1
    if pc is not None:
        msg["priceContinuous"] = pc
    pre1 = b.get("pre_price_1") or []
    prec = b.get("pre_price_continuous") or []
    if pre1:
        msg["prePrice1"] = pre1
    if prec:
        msg["prePriceContinuous"] = prec
    ecg = _EVENT_CHARACTER_GROUP_BY_UID.get(int(b["uid"]))
    if ecg:
        msg["eventCharacterGroup"] = ecg
    return msg


@handler("getSummonWeaponReq")
def handle_get_summon_weapon(req: dict):
    # No user_summon_weapon state/master accessor exists yet (Names of Legends'
    # weapon-select/reroll sub-feature, out of scope for now) — the unhandled
    # fallback already safely no-ops this protocolId with an empty inner Rsp,
    # EXCEPT that path can't populate `user` (a message field, not a repeated
    # list, so it'd be entirely absent rather than just empty). Populating it
    # is the one thing worth a real handler here.
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 1253, "result": "ErrorPacketTokenInvalid", "getSummonWeaponRsp": {}}
    return {"protocolId": 1253, "getSummonWeaponRsp": {"user": store.build_msg_user(user)}}


@handler("getSummonTabListReq")
def handle_get_summon_tab_list(req: dict):
    # Genuine traffic shows a lone getSummonTabListReq{} always comes back
    # bundled with a piggybacked getTimeControlItemDataRsp/858 carrying the
    # real banner list — no capture anywhere shows a client-initiated
    # getTimeControlItemDataReq, so it's a server-side companion push, not a
    # separately-requested pair. dispatch.py already supports a handler
    # returning a list of response dicts for exactly this bundling case.
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 1254, "result": "ErrorPacketTokenInvalid", "getSummonTabListRsp": {}}

    banners = master.get_active_summons()
    summons = [_msg_summon(b) for b in banners]
    types = [b.get("summon_type") for b in banners]
    print(f"getSummonTabListReq: shipping {len(summons)} active banner(s) via 858 types={types}")
    return [
        {"protocolId": 858, "getTimeControlItemDataRsp": {
            "timeControlType": "TCT_Summon",
            "gameData": {"summons": summons},
        }},
        {"protocolId": 1254, "getSummonTabListRsp": {
            "userLinkTraceSystemList": [],
        }},
    ]
