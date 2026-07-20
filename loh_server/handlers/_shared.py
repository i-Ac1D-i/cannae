"""Shared wire-shape builders reused across handlers.

cannae duplicates the full MsgUserCharacter builder in user.ts, battleEnd.ts,
autoEquipGear.ts and useCharacterExpItem.ts — a shape divergence between any two
feeds re-triggers the recruit-cutscene IndexOutOfRange failure, so it lives in
one place here.
"""
from .. import gamelogic, store


def build_msg_user_character_wire(c: dict, now_sec: int, *, last_battle_date=None) -> dict:
    """MsgUserCharacter (proto fields 1..41). `last_battle_date` defaults to the
    stored value (login / equip / exp paths); battleEnd passes `now` since the
    battle just happened."""
    equipped = store.list_equipped_by_character(c["character_id"])
    return {
        "characterId": str(c["character_id"]),
        "userId": c["user_id"],
        "characterUid": c["character_uid"],
        "grade": c["grade"],
        "awaken": c["awaken"],
        "lev": c["lev"],
        "exp": c["exp"],
        "lastBattleDate": str(c["last_battle_date"] if last_battle_date is None else last_battle_date),
        "skill1Lev": c["skill1_lev"],
        "skill2Lev": c["skill2_lev"],
        "skill3Lev": c["skill3_lev"],
        "passive1Lev": c["passive1_lev"],
        "passive2Lev": c["passive2_lev"],
        "gearSlotId1": str(c["gear_slot_id1"]),
        "gearSlotId2": str(c["gear_slot_id2"]),
        "gearSlotId3": str(c["gear_slot_id3"]),
        "gearSlotId4": str(c["gear_slot_id4"]),
        "gearSlotId5": str(c["gear_slot_id5"]),
        "gearSlotId6": str(c["gear_slot_id6"]),
        "awakenCostumeUid": 0,
        "userCostumeId": "0",
        "userBeautyId": "0",
        "userBeautyId2": "0",
        "userBeautyId3": "0",
        "userBeautyId4": "0",
        "weaponUid": c["weapon_uid"],
        "potential": 0,
        "trainingRoomUid": 0,
        "useGearPresetIdx": 0,
        "combatPower": gamelogic.compute_combat_power(c, equipped),
        "assistSkillLev": 1,
        "memorialGearId": "0",
        "isBeautyView1": True,
        "isBeautyView2": True,
        "isBeautyView3": True,
        "isBeautyView4": True,
        "potentialPowerSkill1Lev": 0,
        "potentialPowerSkill2Lev": 0,
        "potentialPowerSkill3Lev": 0,
        "updateTimestamp": now_sec,
    }
