import time
import random

from .. import gamelogic, master, store
from ..dispatch import handler

def _build_dummy_bot(index: int, target_score: int) -> dict:
    bot_id = str(2_000_000_000 + index)  # numeric — userId is uint64 on the wire
    names = ["Hen0gapok", "Heldin25", "Shenfa", "Amenako", "TeluKuro", "Paulz", "LTree"]
    return {
        "userProfile": {
            "userId": bot_id,
            "name": f"{random.choice(names)}_{index}",
            "lev": random.randint(30, 60),
            "helloMessage": "Good luck!",
            "userMaster": {
                "gender": "MGT_Female" if random.random() > 0.5 else "MGT_Male",
                "skin": "MST_Skin1",
                "hair": "MHT_Hair2",
                "hairColor": "MHCT_Color3"
            },
            "profileIconUid": 3841759537,
        },
        "arenaScore": target_score + random.randint(-50, 50),
        "arenaMessage": "Dance till the END!.",
        "isDefeatUser": False,
        "winDeltaArenaScore": random.randint(8, 15)
    }

@handler("getArenaLeagueInfoReq")
def handle_get_arena_league_info(req: dict):
    access_token = req.get("token", "")
    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        return {"protocolId": 701, "result": "ErrorPacketTokenInvalid", "getArenaLeagueInfoRsp": {}}

    arena_data = store.get_arena(user_raw["user_id"])
    now = str(int(time.time()))
    return {
        "protocolId": 701,
        "getArenaLeagueInfoRsp": {
            "userArenaInfo": {
                "leagueType": arena_data["league"],
                "arenaScore": arena_data["score"],
                "arenaTierUid": 3386685110,
                "canApplyProLeague": False,
                "applyLeagueChange": "ALT_None",
                "lastRefreshListDate": now,
                "lastAutoRefreshListDate": now,
                "arenaMessage": arena_data["defense_message"],
                "candidateList": [],
                "playable": True,
                "arenaRank": 100,
                "demoteLeague": False
            },
            "rewardCount": 0,
            "isOpen": True,
            "leftTime": "2279725",
        }
    }

@handler("getArenaTopRankReq")
def handle_get_arena_top_rank(req: dict):
    return {
        "protocolId": 704,  # getArenaTopRankRsp = 704 (706 is getArenaDefenceRecords)
        "getArenaTopRankRsp": {
            "topUsers": [],
            "userRank": 100,
            "userScore": 1000
        }
    }

@handler("getArenaCandidatesReq")
def handle_get_arena_candidates(req: dict):
    access_token = req.get("token", "")
    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        return {"protocolId": 702, "result": "ErrorPacketTokenInvalid"}

    current_user_id = user_raw["user_id"]
    arena_data = store.get_arena(current_user_id)
    
    # Fetch real users (excluding self) up to 7
    real_users = []
    with store._conn:
        rows = store._conn.execute(
            "SELECT a.user_id, a.score, a.defense_message, u.name "
            "FROM user_arena a JOIN users u ON a.user_id = u.user_id "
            "WHERE a.user_id != ? ORDER BY RANDOM() LIMIT 7",
            (current_user_id,)
        ).fetchall()
        
    for r in rows:
        real_users.append({
            "userProfile": {
                "userId": r["user_id"],
                "name": r["name"] or r["user_id"],
                "lev": 50,
                "helloMessage": "Hello from real player!",
                "userMaster": {"gender": "MGT_Female", "skin": "MST_Skin1", "hair": "MHT_Hair1", "hairColor": "MHCT_Color1"},
                "profileIconUid": 3841759537,
            },
            "arenaScore": r["score"],
            "arenaMessage": r["defense_message"],
            "isDefeatUser": False,
            "winDeltaArenaScore": 12
        })

    # Pad with bots if needed
    candidates = real_users
    needed = 7 - len(candidates)
    if needed > 0:
        candidates.extend([_build_dummy_bot(i, arena_data["score"]) for i in range(1, needed + 1)])

    now = str(int(time.time()))
    return {
        "protocolId": 702,
        "getArenaCandidatesRsp": {
            "lastRefreshListDate": now,
            "lastAutoRefreshListDate": now,
            "candidateList": candidates
        }
    }

@handler("getArenaEnemyUserDataReq")
def handle_get_arena_enemy_user_data(req: dict):
    inner = req.get("getArenaEnemyUserDataReq") or {}
    enemy_id = inner.get("enemyUserId") or "0"
    enemy_user = store.get_user(enemy_id)

    if not enemy_user:  # synthetic bot opponent (not a real user row)
        rows = master._qall('SELECT "f1:uid_u32" as uid FROM character__f101_Character LIMIT 50')
        chosen_uids = random.sample([master._parse_hex(r["uid"]) for r in rows], 5)

        fake_chars = []
        for i, cuid in enumerate(chosen_uids):
            # numeric ids + real MsgUserCharacter field names
            fake_chars.append({
                "characterId": str(int(enemy_id) * 100 + i),
                "userId": enemy_id,
                "characterUid": cuid,
                "grade": 5, "awaken": 1, "lev": 50, "exp": 0,
                "skill1Lev": 1, "skill2Lev": 1, "skill3Lev": 1,
                "passive1Lev": 1, "passive2Lev": 1,
                "combatPower": 30000,
            })

        return {
            "protocolId": 703,
            "getArenaEnemyUserDataRsp": {
                "enemyUserData": {
                    "userProfile": {
                        "userId": enemy_id,
                        "name": "ArenaBot",
                        "lev": 50,
                        "userMaster": {"gender": "MGT_Female", "skin": "MST_Skin1", "hair": "MHT_Hair2", "hairColor": "MHCT_Color1"},
                        "profileIconUid": 3841759537
                    },
                    "userCharacters": fake_chars,
                    "userGears": [],
                    "userCostumes": [],
                    "userWeapons": []
                }
            }
        }
    else:
        # Real user
        from ._shared import build_msg_user_character_wire
        enemy_user = store.get_user(enemy_id)
        if not enemy_user:
            return {"protocolId": 707, "result": "ErrorInternalServerError"}
        
        chars = store.list_characters_by_user(enemy_id)
        now = int(time.time())
        char_wires = [build_msg_user_character_wire(c, now, last_battle_date=now) for c in chars]
        
        return {
            "protocolId": 703,
            "getArenaEnemyUserDataRsp": {
                "enemyUserData": {
                    "userProfile": {
                        "userId": enemy_id,
                        "name": enemy_user["name"] or enemy_id,
                        "lev": 50,
                        "userMaster": {"gender": "MGT_Male", "skin": "MST_Skin1", "hair": "MHT_Hair1", "hairColor": "MHCT_Color1"},
                        "profileIconUid": 3841759537
                    },
                    "userCharacters": char_wires,
                    "userGears": [],
                    "userCostumes": [],
                    "userWeapons": []
                }
            }
        }
