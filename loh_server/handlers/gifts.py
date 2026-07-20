"""Mailbox / gifts: getUserGiftList (351), receiveUserGift (352),
receiveUserGiftAll (353). Claiming grants the gift's single reward through the
shared reward pipeline and removes the gift.
"""
from .. import gamelogic, pb_codec, store  # pb_codec import ensures pb/ on sys.path
from ..dispatch import handler

import cannae_gamedata_pb2 as _gd  # noqa: E402


def _gdt_name(i) -> str:
    try:
        return _gd.GlobalDataType.Name(int(i))
    except Exception:
        return ""


@handler("reqGetUserGiftList")  # wire field is `reqGetUserGiftList` (proto 351)
def handle_get_user_gift_list(req: dict):
    inner = req.get("reqGetUserGiftList") or {}
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 351, "result": "ErrorPacketTokenInvalid", "getUserGiftListRsp": {}}
    gifts = store.list_gifts_by_user(user["user_id"])
    return {"protocolId": 351, "getUserGiftListRsp": {
        "userGifts": [store.build_msg_user_gift(g) for g in gifts],
        "openGiftMailBox": bool(inner.get("openGiftMailBox")),
    }}


@handler("receiveUserGiftReq")
def handle_receive_user_gift(req: dict):
    gid = int((req.get("receiveUserGiftReq") or {}).get("userGiftId") or 0)
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 352, "result": "ErrorPacketTokenInvalid", "receiveUserGiftRsp": {}}
    gift = store.find_gift(user["user_id"], gid)
    if not gift:
        return {"protocolId": 352, "result": "ErrorDataInvalid", "receiveUserGiftRsp": {}}

    _, sr = gamelogic.grant_reward(user, _gdt_name(gift["gift_gdt"]), gift["gift_uid"], gift["gift_amount"])
    store.delete_gift(user["user_id"], gid)
    return {"protocolId": 352, "receiveUserGiftRsp": {
        "deleteUserGift": store.build_msg_user_gift(gift),
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "stuffRewards": [sr],
    }}


@handler("getDeletedUserGiftHistoryReq")
def handle_get_deleted_user_gift_history(req: dict):
    # Req rides protocolId=534 on the wire; rsp slot is 354 (asymmetric, same
    # pattern as famine raid 1701->1731). Empty history is fine.
    return {
        "protocolId": 354,
        "getDeletedUserGiftHistoryRsp": {
            "deletedUserGifts": [],
        },
    }


@handler("receiveUserGiftAllReq")
def handle_receive_user_gift_all(req: dict):
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 353, "result": "ErrorPacketTokenInvalid", "receiveUserGiftAllRsp": {}}

    cur = user
    deleted, rewards = [], []
    for g in store.list_gifts_by_user(user["user_id"]):
        cur, sr = gamelogic.grant_reward(cur, _gdt_name(g["gift_gdt"]), g["gift_uid"], g["gift_amount"])
        rewards.append(sr)
        deleted.append(store.build_msg_user_gift(g))
        store.delete_gift(user["user_id"], g["id"])
    return {"protocolId": 353, "receiveUserGiftAllRsp": {
        "deleteUserGifts": deleted,
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "stuffRewards": rewards,
    }}
