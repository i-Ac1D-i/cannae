"""Shop purchase (551) — currency-exchange categories only (SC_SummonMileage,
SC_Cube). Deducts the master-defined currency price, grants the reward, records
the purchase. Package / cash / gacha categories (which need real-money receipts
or gacha resolution) are declined with ErrorCloseContents.
"""
from .. import gamelogic, master, store
from ..dispatch import handler

_INSUFFICIENT = {
    "GDT_Cube": "ErrorUserCubeInsufficient",
    "GDT_SummonMileage": "ErrorUserCashMileageInsufficient",
    "GDT_Gold": "ErrorUserGoldInsufficient",
    "GDT_FreeGem": "ErrorUserGemInsufficient",
    "GDT_CashGem": "ErrorUserGemInsufficient",
}


def _spend(user: dict, ptype: str, amount: int):
    """Deduct `amount` of currency `ptype`. Returns (updated_user, None) or
    (None, error_code)."""
    if ptype == "GDT_SummonMileage":
        if user.get("summon_mileage", 0) < amount:
            return None, _INSUFFICIENT[ptype]
        store.add_summon_mileage(user["user_id"], -amount)
        return {**user, "summon_mileage": user.get("summon_mileage", 0) - amount}, None
    col = gamelogic._RESOURCE_COLUMN_BY_TYPE.get(ptype)
    if not col:
        return None, "ErrorDataInvalid"
    if user[col] < amount:
        return None, _INSUFFICIENT.get(ptype, "ErrorDataInvalid")
    user = {**user, col: user[col] - amount}
    store.update_resources(user["gold"], user["cash_gem"], user["free_gem"],
                           user["fame"], user["cube"], user["summon_stone"], user["user_id"])
    return user, None


@handler("purchaseShopItemReq")
def handle_purchase_shop_item(req: dict):
    inner = req.get("purchaseShopItemReq") or {}
    category = inner.get("category", "")
    shop_item_uid = store.u32(inner.get("shopItemUid") or 0)

    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 551, "result": "ErrorPacketTokenInvalid", "purchaseShopItemRsp": {}}

    # 0) gear gacha ("Alchemy"): roll gear from the gacha pool.
    if category == "SC_Gacha":
        gacha = master.get_gacha_shop_item(shop_item_uid)
        if not gacha:
            return {"protocolId": 551, "result": "ErrorCloseContents", "purchaseShopItemRsp": {}}
        res = gamelogic.do_gear_gacha(user, gacha)
        if res.get("error"):
            return {"protocolId": 551, "result": res["error"], "purchaseShopItemRsp": {}}
        stuff_rewards = [{"type": "GDT_Gear", "deltaAmount": 1, "userGear": store.build_msg_user_gear(g)}
                         for g in res["gears"]]
        record = store.bump_purchase_record(user["user_id"], shop_item_uid, category, 1)
        return {"protocolId": 551, "purchaseShopItemRsp": {
            "user": store.build_msg_user(res["user"]),
            "category": category, "shopItemUid": shop_item_uid,
            "stuffRewards": stuff_rewards,
            "userPurchaseRecord": store.build_msg_user_purchase_record(record, category),
        }}

    # 1) currency-exchange shops (cube / summon mileage): deduct currency + grant.
    item = master.get_shop_exchange_item(category, shop_item_uid)
    if item:
        user, err = _spend(user, item["price"]["type"], item["price"]["price"])
        if err:
            return {"protocolId": 551, "result": err, "purchaseShopItemRsp": {}}
        rw = item["reward"]
        user, sr = gamelogic.grant_reward(user, rw["type"], rw["uid"], rw["value"])
        stuff_rewards = [sr]
    else:
        # 2) cash / package shops: FREE (no Google Play on a dead game). Skip the
        # receipt + price entirely and grant every package reward.
        pkg = master.get_shop_package(category, shop_item_uid)
        if pkg is None:
            print(f"purchaseShopItemReq: category={category} uid=0x{shop_item_uid:x} unsupported")
            return {"protocolId": 551, "result": "ErrorCloseContents", "purchaseShopItemRsp": {}}
        stuff_rewards = []
        for rw in pkg["rewards"]:
            user, sr = gamelogic.grant_reward(user, rw["type"], rw["uid"], rw["value"])
            stuff_rewards.append(sr)

    record = store.bump_purchase_record(user["user_id"], shop_item_uid, category, 1)
    return {"protocolId": 551, "purchaseShopItemRsp": {
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "category": category,
        "shopItemUid": shop_item_uid,
        "stuffRewards": stuff_rewards,
        "userPurchaseRecord": store.build_msg_user_purchase_record(record, category),
    }}


@handler("getShopDisplayTabListReq")
def handle_get_shop_display_tab_list(req: dict):
    # Was returning {"tabList": []} — RspGetShopDisplayTabList's real field is
    # "shopDisplayTab" (verified against a genuine astridtraffic/alchemy
    # capture), so "tabList" silently dropped at encode time regardless of
    # content; the client always saw a totally empty envelope.
    #
    # A first pass used the shop item's own uid as a synthetic tab uid, which
    # left Boutique empty: the genuine capture's tab uid (2414102290) doesn't
    # match its own item's uid (3225881422) — the client matches tabs against
    # its own copy of shop__f351_ShopDisplay, the REAL tab master table, so a
    # made-up tab uid renders nothing no matter how valid its item list is.
    # master.get_shop_display_tabs() now reads real tab uids + real child item
    # uids straight from f351 (spot-verified: every SIT_ChargeGem child item
    # uid is a real shop__f354_ChargeShopItem row). f351 has 808 rows; ~750 are
    # expired historical event/birthday/festival packages with no reward data
    # in this snapshot — scoped to the evergreen categories that map onto
    # get_shop_package's existing tables (term/character/alone/free/charge).
    # Gacha ("Alchemy") isn't an f351 type at all — that screen apparently
    # doesn't validate tab uids the same way Boutique does, so the earlier
    # synthetic-uid tabs stay as they are (untouched, presumed working).
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 557, "result": "ErrorPacketTokenInvalid", "getShopDisplayTabListRsp": {}}

    tabs = []
    for uid in master.get_all_gacha_shop_item_uids():
        tabs.append({
            "uid": uid,
            "items": [{"shopItemUid": uid, "itemState": "SIS_Open", "leftPurchaseCount": 1, "leftTime": "0"}],
        })

    for tab in master.get_shop_display_tabs():
        records = {r["shop_item_uid"]: r for r in
                   store.list_purchase_records_by_category(user["user_id"], tab["category"])}
        items = []
        for uid in tab["item_uids"]:
            record = records.get(store.u32(uid))
            items.append({
                "shopItemUid": uid,
                "itemState": "SIS_Open",
                "leftPurchaseCount": 1,
                "totalPurchaseCount": record["count"] if record else 0,
                "leftTime": "0",
            })
        tabs.append({"uid": tab["uid"], "items": items})

    return {
        "protocolId": 557,
        "getShopDisplayTabListRsp": {
            "shopDisplayTab": tabs
        }
    }


@handler("getPurchaseRecordReq")
def handle_get_purchase_record(req: dict):
    # The Alchemy (SC_Gacha) screen's pity/history panel — was NO_HANDLER,
    # which degrades to an all-empty RspGetPurchaseRecord{} and crashes the
    # client. bump_purchase_record already records every purchase (gear gacha
    # rolls included); this just lists them back for the requested category.
    inner = req.get("getPurchaseRecordReq") or {}
    category = inner.get("category", "")

    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 552, "result": "ErrorPacketTokenInvalid", "getPurchaseRecordRsp": {}}

    records = store.list_purchase_records_by_category(user["user_id"], category)
    return {
        "protocolId": 552,
        "getPurchaseRecordRsp": {
            "userPurchaseRecords": [store.build_msg_user_purchase_record(r, category) for r in records]
        }
    }
