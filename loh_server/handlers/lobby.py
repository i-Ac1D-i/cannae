"""Lobby / heartbeat / tutorial poll handlers. Ports cannae handlers/
heartbeat.ts, lobbyFooter.ts, worldMapFooter.ts, getDungeonMileage.ts,
getUserFamineRaidInfo.ts, checkEnergyChargeTime.ts, updateUserAutoSequence.ts,
tutorialProgress.ts.

Also drives the left-side Newcomer Event / Primeval Legacy banner via a
piggybacked premiumEventMissionInfoRsp (2050) + TCT_Lobby premiumEventSeason
on lobbyFooter — live does the same multi-rsp fan-out after login.
"""
import time
from pathlib import Path

from .. import gamelogic, master, store
from ..config import config
from ..dispatch import handler

_PROGRESS_LOG = Path(config.paths.logs_dir) / "tutorial_progress.log"


def _premium_event_mission_info_rsp() -> dict:
    """RspPremiumEventMissionInfo for Primeval Legacy (newcomer)."""
    info = master.get_newcomer_premium_event_user_info()
    if not info:
        return {"protocolId": 2050, "premiumEventMissionInfoRsp": {}}
    return {
        "protocolId": 2050,
        "premiumEventMissionInfoRsp": {"eventInfo": [info]},
    }


def _lobby_premium_event_season_858() -> dict | None:
    """Optional 858 TCT_Lobby companion carrying MsgPremiumEventSeason so the
    lobby banner has the season def even if client master is stale."""
    season = master.get_newcomer_premium_event_season()
    if not season:
        return None
    return {
        "protocolId": 858,
        "getTimeControlItemDataRsp": {
            "timeControlType": "TCT_Lobby",
            "gameData": {"premiumEventSeason": [season]},
        },
    }


@handler("heartBeatReq")  # NOTE capital B — proto field is heartBeatReq (106)
def handle_heart_beat(req: dict):
    # Response MUST carry protocolId=106; {} encodes as 0 and NREs the client.
    return {"protocolId": 106, "heartBeatRsp": {}}


@handler("lobbyFooterReq")
def handle_lobby_footer(req: dict):
    # Live lobbyFooter is a multi-rsp fan-out. Minimum for Newcomer Event /
    # Primeval Legacy: empty footer + user premium state (2050) + season def
    # (858 TCT_Lobby.premiumEventSeason).
    out = [
        {"protocolId": 105, "lobbyFooterRsp": {}},
        _premium_event_mission_info_rsp(),
    ]
    season_858 = _lobby_premium_event_season_858()
    if season_858 is not None:
        out.append(season_858)
    print(f"lobbyFooterReq: multi-rsp pids={[r.get('protocolId') for r in out]}")
    return out


@handler("premiumEventMissionInfoReq")
def handle_premium_event_mission_info(req: dict):
    # Client also polls 2050 standalone (ReqPremiumEventMissionInfo).
    return _premium_event_mission_info_rsp()


@handler("premiumEventMissionOnceReq")
def handle_premium_event_mission_once(req: dict):
    # Fired when the player taps the Newcomer Event / Primeval Legacy lobby
    # banner (ReqPremiumEventMissionOnce { seasonUid }). Live returns a single
    # MsgUserPremiumEventSeason in event_info; an empty body leaves the event
    # dialog unopened. seasonUid is validated loosely — unknown seasons still
    # get the newcomer def so the UI can open offline.
    inner = req.get("premiumEventMissionOnceReq") or {}
    season_uid = store.u32(inner.get("seasonUid") or 0)
    info = master.get_newcomer_premium_event_user_info()
    if not info:
        print(f"premiumEventMissionOnceReq: no season data seasonUid={season_uid}")
        return {"protocolId": 2052, "premiumEventMissionOnceRsp": {}}
    # Prefer the requested uid when it matches; otherwise still ship our
    # newcomer season (master only has the one Primeval Legacy row).
    if season_uid and int(info.get("uid") or 0) != season_uid:
        print(
            f"premiumEventMissionOnceReq: seasonUid=0x{season_uid:x} "
            f"!= newcomer 0x{int(info['uid']):x}; still returning newcomer"
        )
    print(
        f"premiumEventMissionOnceReq: season=0x{int(info['uid']):x} "
        f"missions={len(info.get('missionList') or [])}"
    )
    return {
        "protocolId": 2052,
        "premiumEventMissionOnceRsp": {"eventInfo": info},
    }


@handler("worldMapFooterReq")
def handle_world_map_footer(req: dict):
    return {"protocolId": 107, "worldMapFooterRsp": {}}


@handler("getDungeonMileageReq")
def handle_get_dungeon_mileage(req: dict):
    return {"protocolId": 305, "getDungeonMileageRsp": {"dungeonMileage": 0}}


@handler("getUserFamineRaidInfoReq")
def handle_get_user_famine_raid_info(req: dict):
    # Req id 1701 but Rsp id 1731 — the client keys mRspPacketTable on the Rsp
    # slot; a reply with 1701 stalls every subsequent request.
    return {
        "protocolId": 1731,
        "getUserFamineRaidInfoRsp": {
            "famineRaidTimeTableUid": 0,
            "userFamineRaidClearHistories": [],
            "characterAi": [],
        },
    }


@handler("checkEnergyChargeTimeReq")
def handle_check_energy_charge_time(req: dict):
    access_token = req.get("token", "")
    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"checkEnergyChargeTimeReq: unknown token {access_token[:16]}...")
        return {"protocolId": 101, "result": "ErrorPacketTokenInvalid", "checkEnergyChargeTimeRsp": {}}
    user = gamelogic.apply_energy_charge(user_raw)
    return {"protocolId": 101, "checkEnergyChargeTimeRsp": {"user": store.build_msg_user(user)}}


@handler("updateUserAutoSequenceReq")
def handle_update_user_auto_sequence(req: dict):
    inner = req.get("updateUserAutoSequenceReq") or {}
    auto_sequence_uid = store.u32(inner.get("autoSequenceUid") or 0)
    check_uid = store.u32(inner.get("checkUid") or 0)
    taken = bool(inner.get("taken"))

    access_token = req.get("token", "")
    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"updateUserAutoSequenceReq: unknown token {access_token[:16]}...")
        return {"protocolId": 205, "result": "ErrorPacketTokenInvalid", "updateUserAutoSequenceRsp": {}}
    user = gamelogic.apply_energy_charge(user_raw)

    # Nothing to persist — the client owns auto-sequence state; echoing the
    # request fields back as a populated MsgUserAutoSequence confirms the
    # checkpoint so the post-battle tutorial advance loop doesn't stall.
    return {
        "protocolId": 205,
        "updateUserAutoSequenceRsp": {
            "userAutoSequence": {
                "autoSequenceUid": auto_sequence_uid,
                "taken": taken,
                "checkUid": check_uid,
                "updateDate": str(int(time.time())),
            },
            "user": store.build_msg_user(user),
        },
    }


@handler("tutorialProgressReq")
def handle_tutorial_progress(req: dict):
    access_token = req.get("token", "")
    step_uid = (req.get("tutorialProgressReq") or {}).get("tutorialStepUid", 0)

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"tutorialProgressReq: unknown token {access_token[:16]}...")
        return {"protocolId": 204, "result": "ErrorPacketTokenInvalid", "tutorialProgressRsp": {}}
    user = gamelogic.apply_energy_charge(user_raw)
    store.set_tutorial_step_uid(user["user_id"], step_uid)

    hex_uid = "0x" + format(store.u32(step_uid), "08X")
    with _PROGRESS_LOG.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} user={user['user_id']} stepUid={hex_uid}\n")

    # Client reads the new user.tutorial_step_uid from the returned MsgUser to
    # advance its internal pointer.
    return {
        "protocolId": 204,
        "tutorialProgressRsp": {
            "user": store.build_msg_user({**user, "tutorial_step_uid": step_uid}),
        },
    }
