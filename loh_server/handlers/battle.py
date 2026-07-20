"""Battle + quest-reward handlers. Ports cannae handlers/battleStart.ts,
battleEnd.ts, getQuestClearReward.ts.
"""
import random
import time

from .. import gamelogic, master, store
from ..dispatch import handler
from ._shared import build_msg_user_character_wire

# substage clear -> mission(s) whose count advances. V1 = chapter 1-1 only.
_SUBSTAGE_CLEAR_MISSIONS = {
    0x6A8DC690: [0xD87555F7],  # stage 1-1 -> chapter.01.002 "win stage 1-1"
}


# ── battleStart (301) ───────────────────────────────────────────────────────
def _build_story_rounds(substage_uid: int) -> list[dict]:
    """Build story wave list for battleStartRsp.story.battles.

    Stage 1-4 phase-2 freeze fix:
      - master expands f3:count_vi (round 2 is 1+2+1=4, not 3)
      - initSpeedGaugeRatio must be distinct per enemy (live traffic ~±0.03);
        flat 0 freezes the turn scheduler when count>1 duplicates a uid
      - empty unresolved group falls back to previous wave so the battle
        never starts a round with zero enemies
    """
    out = []
    prev_enemies: list[dict] = []
    for r in master.get_sub_stage_rounds(substage_uid):
        monster_uids = master.get_round_enemy_stage_monster_uids(r)
        if not monster_uids:
            # Orphan group uids (e.g. stage.00.01.normal round 2) resolve to
            # nothing in every StageMonsterGroup table — reuse previous wave
            # instead of freezing on an empty round.
            print(f"battleStart: round 0x{r['uid']:08X} of substage 0x{substage_uid:08X} "
                  f"resolved zero enemies (group=0x{(r.get('monster_group_uid') or 0):08X} "
                  f"required=0x{(r.get('required_monster_uid') or 0):08X}) — reusing previous wave")
            enemies = list(prev_enemies)
        else:
            enemies = [{"stageMonsterUid": uid,
                        "initSpeedGaugeRatio": random.uniform(-0.03, 0.03)}
                       for uid in monster_uids]
        prev_enemies = enemies
        out.append({"uid": r["uid"], "round": r["round_index"],
                    "enemies": enemies, "roundBattleDataType": "RBDT_General"})
    return out


@handler("battleStartReq")
def handle_battle_start(req: dict):
    access_token = req.get("token", "")
    inner = req.get("battleStartReq") or {}
    battle_type = inner.get("battleType") or "BT_Story"
    req_slot_data = inner.get("characterSlotData")

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"battleStartReq: unknown token {access_token[:16]}...")
        return {"protocolId": 301, "result": "ErrorPacketTokenInvalid", "battleStartRsp": {}}
    user = gamelogic.apply_energy_charge(user_raw)

    if battle_type == "BT_Story":
        substage_uid = store.u32((inner.get("story") or {}).get("substageUid") or 0)
        battle_id = gamelogic.issue_battle_id()
        gamelogic.register_battle({
            "battleId": battle_id, "userId": user["user_id"], "battleType": battle_type,
            "substageUid": substage_uid, "characterSlotData": req_slot_data,
            "startedAt": int(time.time()),
        })
        if req_slot_data and req_slot_data.get("slotType") and isinstance(req_slot_data.get("slots"), list):
            store.upsert_slots(user["user_id"], req_slot_data["slotType"], req_slot_data["slots"])
        return {
            "protocolId": 301,
            "battleStartRsp": {
                "battleType": battle_type,
                "user": store.build_msg_user(user),
                "characterSlotData": req_slot_data,
                "story": {"battleId": battle_id, "substageUid": substage_uid,
                          "battles": _build_story_rounds(substage_uid)},
            },
        }

    if battle_type == "BT_Arena":
        battle_id = gamelogic.issue_battle_id()
        enemy_id = inner.get("arena", {}).get("enemyUserId", "bot_0")
        gamelogic.register_battle({
            "battleId": battle_id, "userId": user["user_id"], "battleType": battle_type,
            "enemyUserId": enemy_id, "characterSlotData": req_slot_data,
            "startedAt": int(time.time()),
        })
        if req_slot_data and req_slot_data.get("slotType") and isinstance(req_slot_data.get("slots"), list):
            store.upsert_slots(user["user_id"], req_slot_data["slotType"], req_slot_data["slots"])
        return {
            "protocolId": 301,
            "battleStartRsp": {
                "battleType": battle_type,
                "user": store.build_msg_user(user),
                "characterSlotData": req_slot_data,
                "arena": {"battleId": battle_id, "isAiBattle": False},
            },
        }

    if battle_type in ["BT_ClanRaid", "BT_ClanRaidGroggy"]:
        battle_id = gamelogic.issue_battle_id()
        gamelogic.register_battle({
            "battleId": battle_id, "userId": user["user_id"], "battleType": battle_type,
            "characterSlotData": req_slot_data,
            "startedAt": int(time.time()),
        })
        return {
            "protocolId": 301,
            "battleStartRsp": {
                "battleType": battle_type,
                "user": store.build_msg_user(user),
                "characterSlotData": req_slot_data,
                "clanRaid": {"battleId": battle_id},
            },
        }

    print(f"battleStartReq: battleType={battle_type} not implemented; minimal echo")
    return {"protocolId": 301, "battleStartRsp": {
        "battleType": battle_type, "user": store.build_msg_user(user),
        "characterSlotData": req_slot_data}}


# ── battleEnd (302) ─────────────────────────────────────────────────────────
def _build_user_characters_wire(characters: list[dict], now: int) -> list[dict]:
    return [build_msg_user_character_wire(c, now, last_battle_date=now) for c in characters]


def _build_character_deltas(request_slots, exp_deltas: dict) -> list[dict]:
    slots = request_slots if isinstance(request_slots, list) else []
    out = []
    for s in slots:
        if s and s.get("userCharacterId") and s.get("userCharacterId") != "0":
            cid = str(s["userCharacterId"])
            d = exp_deltas.get(cid)
            if d:
                out.append({"isMaxLev": False, "userCharacterId": cid,
                            "prevLev": d["prevLev"], "prevExp": d["prevExp"],
                            "afterLev": d["afterLev"], "afterExp": d["afterExp"],
                            "gainExp": d["gainExp"]})
            else:
                out.append({"isMaxLev": False, "userCharacterId": cid, "prevLev": 1,
                            "prevExp": 0, "afterLev": 1, "afterExp": 0, "gainExp": 0})
    return out


def _build_reward_deltas(gold_amount: int, monster_exp: int) -> list[dict]:
    deltas = []
    if monster_exp > 0:
        # noApply: user_characters.exp not persisted in V1, so client must not double-apply.
        deltas.append({"type": "GDT_Exp", "amount": monster_exp, "grade": "RG_Normal",
                       "stuffReward": {"type": "GDT_Exp", "deltaAmount": monster_exp, "noApply": True}})
    if gold_amount > 0:
        # genuine wire ships GDT_Gold with noApply=true; client mirrors the mutation
        # from the refreshed MsgUser, not the delta entry.
        deltas.append({"type": "GDT_Gold", "amount": gold_amount, "grade": "RG_Normal",
                       "stuffReward": {"noApply": True, "type": "GDT_Gold", "deltaAmount": gold_amount}})
    return deltas


def _build_first_clear_rewards(applied_first_clear_stuff: list[dict]) -> list[dict]:
    return [{"type": s["type"], "amount": s["deltaAmount"], "grade": "RG_Normal", "stuffReward": s}
            for s in applied_first_clear_stuff]


@handler("battleEndReq")
def handle_battle_end(req: dict):
    access_token = req.get("token", "")
    inner = req.get("battleEndReq") or {}
    battle_type = inner.get("battleType") or "BT_Story"
    result_enum = inner.get("result") or "BERT_Win"

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"battleEndReq: unknown token {access_token[:16]}...")
        return {"protocolId": 302, "result": "ErrorPacketTokenInvalid", "battleEndRsp": {}}

    if battle_type not in ["BT_Story", "BT_Arena"]:
        print(f"battleEndReq: battleType={battle_type} not implemented; minimal echo")
        refreshed = gamelogic.apply_energy_charge(user_raw)
        return {"protocolId": 302, "battleEndRsp": {
            "battleType": battle_type, "result": result_enum, "user": store.build_msg_user(refreshed)}}

    if battle_type == "BT_Arena":
        battle_id = str((inner.get("arena") or {}).get("battleId") or "")
    else:
        battle_id = str((inner.get("story") or {}).get("battleId") or "")

    session = gamelogic.consume_battle(battle_id)
    if not session:
        print(f"battleEndReq: unknown battleId={battle_id}")
        return {"protocolId": 302, "result": "ErrorInternalServerError", "battleEndRsp": {}}
    if session["userId"] != user_raw["user_id"]:
        print(f"battleEndReq: battleId={battle_id} owned by {session['userId']}")
        return {"protocolId": 302, "result": "ErrorInternalServerError", "battleEndRsp": {}}

    now = int(time.time())
    win = result_enum == "BERT_Win"

    if battle_type == "BT_Arena":
        score_delta = 10 if win else -5
        store.update_arena_score(user_raw["user_id"], score_delta)
        
        # Simple rewards for arena
        user = gamelogic.apply_energy_charge(user_raw)
        baseline_rewards = [
            {"type": "GDT_Gold", "uid": 0, "value": 1700},
            {"type": "GDT_Fame", "uid": 0, "value": 200}
        ]
        applied = gamelogic.apply_mission_rewards(user, baseline_rewards)
        user = applied["user"]
        
        # We need arena module to construct the refreshed arena info.
        from .arena import handle_get_arena_league_info
        arena_info_rsp = handle_get_arena_league_info({"token": access_token})
        user_arena_info = arena_info_rsp.get("getArenaLeagueInfoRsp", {}).get("userArenaInfo", {})
        
        return {
            "protocolId": 302,
            "battleEndRsp": {
                "battleType": battle_type,
                "result": result_enum,
                "user": store.build_msg_user(user),
                "arena": {
                    "userArenaInfo": user_arena_info,
                    "rewards": applied["stuffRewards"]
                }
            }
        }

    substage = master.get_sub_stage(session["substageUid"])
    if not substage:
        print(f"battleEndReq: substageUid=0x{session['substageUid']:x} not in master")
        return {"protocolId": 302, "result": "ErrorInternalServerError", "battleEndRsp": {}}

    win = result_enum == "BERT_Win"

    # 1) energy regen + spend (debit on clear, like production)
    user = gamelogic.apply_energy_charge(user_raw)
    if win:
        user = gamelogic.spend_energy(user, substage["required_energy"])

    # 2) reward application (per-clear gold baseline + first-clear list)
    baseline_rewards = [{"type": "GDT_Gold", "uid": 0, "value": substage["reward_gold"]}] if win else []
    first_clear_all = master.get_sub_stage_first_clear_rewards(session["substageUid"]) if win else []

    baseline_applied = gamelogic.apply_mission_rewards(user, baseline_rewards)
    user = baseline_applied["user"]
    first_clear_applied = gamelogic.apply_mission_rewards(user, first_clear_all)
    user = first_clear_applied["user"]

    # 3) EXP distribution to battle participants
    character_slot_data = session.get("characterSlotData") or {}
    request_slots = character_slot_data.get("slots") if isinstance(character_slot_data.get("slots"), list) else []

    monster_exp_delta = substage["monster_exp"] if win else 0
    gold_delta = substage["reward_gold"] if win else 0

    exp_deltas: dict[str, dict] = {}
    if monster_exp_delta > 0:
        active = [s for s in request_slots if s.get("userCharacterId") and s.get("userCharacterId") != "0"]
        n = len(active)
        if n > 0:
            base = monster_exp_delta // n
            remainder = monster_exp_delta - base * n
            for s in active:
                share = base + (1 if remainder > 0 else 0)
                if remainder > 0:
                    remainder -= 1
                d = store.apply_exp_gain(int(s["userCharacterId"]), share)
                exp_deltas[str(s["userCharacterId"])] = {**d, "gainExp": share}

    characters = store.list_characters_by_user(user["user_id"])

    mission_updates = []
    if win:
        for uid in _SUBSTAGE_CLEAR_MISSIONS.get(session["substageUid"], []):
            m = store.increment_mission_count(user["user_id"], uid, 1)
            if m:
                mission_updates.append(store.build_msg_user_mission(m))

    cg = (inner.get("story") or {}).get("clearGrade", 3)
    clear_grade = int(cg) or 0
    persisted = store.record_attempt(user["user_id"], session["substageUid"], 1,
                                     1 if win else 0, clear_grade, now)

    battle_end_rsp = {
        "protocolId": 302,
        "battleEndRsp": {
            "battleType": battle_type,
            "result": result_enum,
            "user": store.build_msg_user(user),
            "story": {
                "clearHistory": {
                    "substageUid": store.u32(persisted["substage_uid"]),
                    "challengeCount": persisted["challenge_count"],
                    "clearCount": persisted["clear_count"],
                    "clearGrade": persisted["clear_grade"],
                    "updateDate": str(persisted["update_date"]),
                },
                "userCharacters": _build_user_characters_wire(characters, now),
                "userCharacterDeltas": _build_character_deltas(request_slots, exp_deltas),
                "rewardDeltas": _build_reward_deltas(gold_delta, monster_exp_delta),
                "firstClearRewards": _build_first_clear_rewards(first_clear_applied["stuffRewards"]),
                "characterSlotData": character_slot_data,
                "userSupportCharacterUseRecord": {"updateDate": str(now)},
            },
        },
    }

    if not mission_updates:
        return battle_end_rsp
    # updateQuestRsp ahead of battleEndRsp (matches captured Haiko_35 order).
    return [{"protocolId": 651, "updateQuestRsp": {"missions": mission_updates}}, battle_end_rsp]


# ── getQuestClearReward (652) ───────────────────────────────────────────────
@handler("getQuestClearRewardReq")
def handle_get_quest_clear_reward(req: dict):
    access_token = req.get("token", "")
    quest_type = (req.get("getQuestClearRewardReq") or {}).get("questType") or "QT_Story"
    quest_uid = store.u32((req.get("getQuestClearRewardReq") or {}).get("questUid") or 0)
    is_achievement = quest_type == "QT_Achievement"

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"getQuestClearRewardReq: unknown token {access_token[:16]}...")
        return {"protocolId": 652, "result": "ErrorPacketTokenInvalid", "getQuestClearRewardRsp": {}}

    charged = gamelogic.apply_energy_charge(user_raw)

    # QT_Achievement rides quest__f501_Achievement / user_achievements (its own
    # table + wire field "achievement", not "mission") — separate master data
    # and separate progress tracking from every other quest_type.
    find_fn = store.find_achievement if is_achievement else store.find_mission
    rewards_fn = master.get_achievement_rewards if is_achievement else master.get_mission_rewards
    mark_fn = store.mark_achievement_received if is_achievement else store.mark_mission_received
    build_fn = store.build_msg_user_achievement if is_achievement else store.build_msg_user_mission
    wire_key = "achievement" if is_achievement else "mission"

    # Idempotent: already-claimed quests must not re-grant rewards (client can
    # re-fire getQuestClearReward on lobby re-entry / rapid taps).
    existing = find_fn(charged["user_id"], quest_uid)
    if existing and existing.get("receive_reward") == 1:
        return {
            "protocolId": 652,
            "getQuestClearRewardRsp": {
                "questType": quest_type,
                "user": store.build_msg_user(charged),
                "stuffRewards": [],
                wire_key: build_fn(existing),
            },
        }

    master_rewards = rewards_fn(quest_uid)
    applied = gamelogic.apply_mission_rewards(charged, master_rewards)
    user, stuff_rewards = applied["user"], applied["stuffRewards"]

    updated = mark_fn(user["user_id"], quest_uid)
    quest_wire = (build_fn(updated) if updated
                  else {"questUid": quest_uid, "count": 1, "goalCount": 1, "receiveReward": True})

    return {
        "protocolId": 652,
        "getQuestClearRewardRsp": {
            "questType": quest_type,
            "user": store.build_msg_user(user),
            "stuffRewards": stuff_rewards,
            wire_key: quest_wire,
        },
    }
