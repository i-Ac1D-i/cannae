import time
import json
import random

from .. import store
from ..dispatch import handler

def _build_clan_wire(clan_row: dict) -> dict:
    return {
        "clanId": clan_row["clan_id"],
        "name": clan_row["name"],
        "timezone": "-18000",
        "hashtagUid": [2889043567, 3056819757],
        "customHashtag": "Discord",
        "clanBannerUid": 1377229578,
        "memberCount": 1,
        "joinUserLevLimit": 1,
        "joinCondition": clan_row["join_condition"],
        "clanMessage": clan_row["message"],
        "clanNotice": clan_row["notice"],
        "createDate": str(clan_row["create_date"]),
        "noticeUpdateDate": str(clan_row["create_date"]),
        "clanRaidLeagueType": "CRLT_Global"
    }

def _build_clan_member_wire(member_row: dict) -> dict:
    user = store.find_by_user_id(member_row["user_id"])
    if not user:
        return {}
    
    contribs = json.loads(member_row["contribution_list"])
    boss_levs = json.loads(member_row.get("boss_lev_list", "[1,1,1,0,0]"))
    used_chars = json.loads(member_row["used_characters"])
    
    return {
        "clanId": member_row["clan_id"],
        "userProfile": {
            "userId": user["user_id"],
            "name": user["name"],
            "lev": 1,  # users table has no level column; MsgUser hardcodes lev=1
            "helloMessage": "Welcome to my private server",
            "userMaster": {
                "gender": "MGT_Female",
                "skin": "MST_Skin1",
                "hair": "MHT_Hair1",
                "hairColor": "MHCT_Color1"
            },
            "profileIconUid": 4272483192
        },
        "memberGrade": member_row["member_grade"],
        "lastLoginDate": str(int(time.time())),
        "clanAidCount": 0,
        "contributionList": contribs,
        "bossLevList": boss_levs,
        "leftBattleCount": member_row["left_battle_count"],
        "usedCharacterId": used_chars
    }

@handler("getApplyClanListFromUserReq")
def handle_get_apply_clan_list_from_user(req: dict):
    # Pending clan applications / invites for this user. Empty list is valid
    # for a solo private-server account (stops the 3x client retry storm).
    return {
        "protocolId": 756,
        "getApplyClanListFromUserRsp": {
            "clanList": [],
            "inviteUpdateTimestamp": "0",
        },
    }


@handler("getClanListReq")
def handle_get_clan_list(req: dict):
    clans = store.get_all_clans()
    clan_infos = [_build_clan_wire(c) for c in clans]
    return {
        "protocolId": 761,
        "getClanListRsp": {
            "clanInfo": clan_infos
        }
    }

@handler("createClanReq")
def handle_create_clan(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 762, "result": "ErrorPacketTokenInvalid"}
        
    inner = req.get("createClanReq", {})
    name = inner.get("name", f"{user['name']}'s Clan")
    
    # clanId is a uint64 on the wire — must be a numeric string, not a UUID.
    clan_id = str(random.randint(1, 0x7FFFFFFF))
    clan = store.create_clan(clan_id, name, user["user_id"])
    store.update_user_basic(user["user_id"], {"clan_id": clan_id})
    
    return {
        "protocolId": 762,
        "createClanRsp": {
            "clan": _build_clan_wire(clan)
        }
    }

@handler("applyClanReq")
def handle_apply_clan(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 763, "result": "ErrorPacketTokenInvalid"}
        
    inner = req.get("applyClanReq", {})
    clan_id = inner.get("clanId")
    if not clan_id:
        return {"protocolId": 763, "result": "ErrorInvalidRequest"}
        
    store.join_clan(clan_id, user["user_id"])
    store.update_user_basic(user["user_id"], {"clan_id": clan_id})
    
    return {
        "protocolId": 763,
        "applyClanRsp": {}
    }

@handler("updateClanDataReq")
def handle_update_clan_data(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 764, "result": "ErrorPacketTokenInvalid"}
        
    clan_id = user.get("clan_id")
    if not clan_id:
        return {
            "protocolId": 764,
            "updateClanDataRsp": {
                "user": store.build_msg_user(user)
            }
        }
        
    clan = store.get_clan(clan_id)
    if not clan:
        # Clan deleted or invalid, clear user's clan
        store.update_user_basic(user["user_id"], {"clan_id": ""})
        user["clan_id"] = ""
        return {
            "protocolId": 764,
            "updateClanDataRsp": {
                "user": store.build_msg_user(user)
            }
        }
        
    members = store.get_clan_members(clan_id)
    member_wires = [_build_clan_member_wire(m) for m in members]
    
    total_damage = clan["raid_season_damage"]
    # Boss logic for private server: Infinite HP, just accumulated damage
    
    return {
        "protocolId": 764,
        "updateClanDataRsp": {
            "user": store.build_msg_user(user),
            "clan": _build_clan_wire(clan),
            "clanMembers": member_wires,
            "clanRaidState": "CRS_OnBattle",
            "clanRaidSeasonHistory": {
                "clanRaidSeasonUid": 3208120724,
                "selectStageUid": 4239549565,
                "clanRaidLeagueType": "CRLT_Global",
                "curPhase": 1,
                "curBossElement": "ET_Water",
                "seasonTotalBossLev": 1,
                "seasonTotalDamage": str(total_damage),
                "ranking": 1
            },
            "currentClanRaidSeasonUid": 3208120724,
            "bestDamage": [str(total_damage)]  # proto field is repeated uint64
        }
    }

@handler("useClanRaidBattleOpportunityReq")
def handle_use_clan_raid_battle_opportunity(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 771, "result": "ErrorPacketTokenInvalid"}
        
    inner = req.get("useClanRaidBattleOpportunityReq", {})
    slot_data = inner.get("characterSlotData", {})
    
    # Extract used characters
    used_chars = []
    for slot_list in [slot_data.get("slots1", []), slot_data.get("slots2", [])]:
        for slot in slot_list:
            if slot.get("userCharacterId"):
                used_chars.append(slot.get("userCharacterId"))
            
    # Consume 1 battle attempt
    updated_member = store.consume_raid_battle(user["user_id"], used_chars)
    
    return {
        "protocolId": 771,
        "useClanRaidBattleOpportunityRsp": {
            "clanMember": _build_clan_member_wire(updated_member),
            "characterSlotData": slot_data,
            "clanRaidCharacterSlotData": slot_data
        }
    }

@handler("startClanRaidBossGroggyReq")
def handle_start_clan_raid_boss_groggy(req: dict):
    # Mostly for tracking during battle, no need to save to DB until end groggy
    return {
        "protocolId": 776,
        "startClanRaidBossGroggyRsp": {}
    }

@handler("endClanRaidBossGroggyReq")
def handle_end_clan_raid_boss_groggy(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 777, "result": "ErrorPacketTokenInvalid"}
        
    inner = req.get("endClanRaidBossGroggyReq", {})
    damage = inner.get("groggyDamage", 0)
    
    if user.get("clan_id"):
        store.update_clan_raid_damage(user["clan_id"], user["user_id"], damage)
        
    return {
        "protocolId": 777,
        "endClanRaidBossGroggyRsp": {}
    }
