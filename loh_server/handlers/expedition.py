"""Dispatch / expeditions: dispatch (654) start, getDispatchReward (655) claim.
Assign characters to regions -> a master-defined timer runs -> claim rewards when
it elapses. (Named expedition.py to avoid clashing with the core dispatch module.)
"""
import json
import time

from .. import gamelogic, master, store
from ..dispatch import handler

_DIFF_MULT = {"SD_Normal": 1, "SD_Hard": 2, "SD_Elite": 3, "SD_Nightmare": 4, "SD_Event": 2}


def _default_amount(gdt: str, mult: int) -> int:
    if gdt == "GDT_Gold":
        return 20000 * mult
    if gdt in ("GDT_ExpItem", "GDT_Item"):
        return 3 * mult
    if gdt == "GDT_Fame":
        return 500 * mult
    if gdt in ("GDT_FreeGem", "GDT_Gem"):
        return 10 * mult
    return 1 * mult


def _msg_user_dispatch(state: str, difficulty: str, regions: list, left: int) -> dict:
    return {"dispatchState": state, "clearPolicyCount": 0, "totalPolicyCount": 0,
            "leftTime": str(max(0, left)), "regions": regions, "difficulty": difficulty}


@handler("dispatchReq")
def handle_dispatch(req: dict):
    inner = req.get("dispatchReq") or {}
    difficulty = inner.get("difficulty") or "SD_Normal"
    regions = inner.get("regions") or []
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 654, "result": "ErrorPacketTokenInvalid", "dispatchRsp": {}}

    duration = master.get_dispatch_duration(difficulty) or 180
    store.set_dispatch(user["user_id"], difficulty, regions, duration)
    return {"protocolId": 654, "dispatchRsp": {
        "user": store.build_msg_user(user),
        "userDispatch": _msg_user_dispatch("DS_Dispatching", difficulty, regions, duration),
    }}


@handler("getDispatchRewardReq")
def handle_get_dispatch_reward(req: dict):
    user = store.find_by_access_token(req.get("token", ""))
    if not user:
        return {"protocolId": 655, "result": "ErrorPacketTokenInvalid", "getDispatchRewardRsp": {}}

    d = store.get_dispatch(user["user_id"])
    if not d or d["state"] != "DS_Dispatching":
        return {"protocolId": 655, "getDispatchRewardRsp": {
            "user": store.build_msg_user(user),
            "userDispatch": _msg_user_dispatch("DS_None", "SD_None", [], 0)}}

    regions = json.loads(d["regions_json"])
    elapsed = int(time.time()) - d["start_ts"]
    if elapsed < d["duration"]:  # timer still running
        return {"protocolId": 655, "getDispatchRewardRsp": {
            "user": store.build_msg_user(user),
            "userDispatch": _msg_user_dispatch("DS_Dispatching", d["difficulty"], regions,
                                               d["duration"] - elapsed)}}

    # done -> grant rewards (difficulty x dispatched-character-count scaled)
    mult = _DIFF_MULT.get(d["difficulty"], 1) * max(1, sum(len(r.get("characterIds", [])) for r in regions))
    reward_infos = []
    for rw in master.get_dispatch_display_rewards(d["difficulty"]):
        amount = rw["value"] if rw["value"] > 0 else _default_amount(rw["type"], mult)
        if amount <= 0:
            continue
        user, sr = gamelogic.grant_reward(user, rw["type"], rw["uid"], amount)
        reward_infos.append({"type": rw["type"], "amount": amount, "grade": "RG_Normal", "stuffReward": sr})
    store.clear_dispatch(user["user_id"])

    return {"protocolId": 655, "getDispatchRewardRsp": {
        "user": store.build_msg_user(store.find_by_user_id(user["user_id"])),
        "userDispatch": _msg_user_dispatch("DS_None", d["difficulty"], [], 0),
        "rewardInfos": reward_infos,
    }}
