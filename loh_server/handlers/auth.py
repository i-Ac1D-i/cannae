"""Login / registration / nickname handlers. Ports cannae handlers/user.ts,
userRegister.ts, checkUserName.ts.
"""
import time

from .. import gamelogic, store
from ..config import config
from ..dispatch import handler
from ._shared import build_msg_user_character_wire

_HOST = config.advertised.host
_PORT = config.server.http_port
_BASE_URL = f"http://{_HOST}:{_PORT}"

# FNV-1a 32 of "uid.formation.basic" — the master starter formation.
BASIC_FORMATION_UID = 0x0D299078

# Slot count per Cannae.GameData.CharacterSlotType (enum-declaration order, minus
# CST_Count). The client preloads thumbnails for many slot types before the
# player opens those menus, so the full 43-entry envelope avoids NREs on absent
# keys (source: genuine wire capture, lv 54 user).
STARTER_SLOT_TYPE_COUNTS = [
    ("CST_Story", 5), ("CST_ArenaAttack", 5), ("CST_ArenaDefense", 5),
    ("CST_Dungeon", 5), ("CST_ProofDungeon", 5),
    ("CST_ClanRaidDark1", 10), ("CST_ClanRaidDark2", 10),
    ("CST_ClanRaidFire1", 10), ("CST_ClanRaidFire2", 10),
    ("CST_ClanRaidWater1", 10), ("CST_ClanRaidWater2", 10),
    ("CST_ClanRaidEarth1", 10), ("CST_ClanRaidEarth2", 10),
    ("CST_ClanRaidLight1", 10), ("CST_ClanRaidLight2", 10),
    ("CST_ClanRaidCommon1", 10), ("CST_ClanRaidCommon2", 10),
    ("CST_ClanRaidVRDark", 10), ("CST_ClanRaidVRFire", 10),
    ("CST_ClanRaidVRWater", 10), ("CST_ClanRaidVREarth", 10),
    ("CST_ClanRaidVRLight", 10),
    ("CST_FriendlyMatch", 5), ("CST_MercenaryTraining", 5),
    ("CST_PartyDungeon", 12), ("CST_SeaBattle", 5), ("CST_TyrantWar", 5),
    ("CST_ClanPartyDungeon", 5), ("CST_FamineRaid", 7),
    ("CST_SeaBattleDark", 5), ("CST_SeaBattleFire", 5),
    ("CST_SeaBattleWater", 5), ("CST_SeaBattleEarth", 5),
    ("CST_SeaBattleLight", 5), ("CST_SideStory", 5),
    ("CST_ElementProofDark", 5), ("CST_ElementProofFire", 5),
    ("CST_ElementProofWater", 5), ("CST_ElementProofEarth", 5),
    ("CST_ElementProofLight", 5),
    ("CST_ClanDoubleClashParty1", 5), ("CST_ClanDoubleClashParty2", 5),
    ("CST_Memorial", 5),
]


def _build_character_slot_datas(user_id: str, characters: list[dict]) -> list[dict]:
    saved_story = store.list_slots_by_user_and_type(user_id, "CST_Story")

    out = []
    for slot_type, n in STARTER_SLOT_TYPE_COUNTS:
        if slot_type == "CST_Story" and saved_story:
            by_index = {r["slot_index"]: r["user_character_id"] for r in saved_story}
            slots = []
            for i in range(n):
                uc = by_index.get(i)
                slots.append({"userCharacterId": str(uc), "slotUserType": "COT_Owner"} if uc
                             else {"userCharacterId": "0", "slotUserType": "COT_None"})
        elif slot_type == "CST_Story":
            # Client renders slots[N-1] at the front; reverse so the first
            # inserted starter appears at the front position.
            starter_ids = [str(c["character_id"]) for c in characters][::-1]
            slots = []
            for i in range(n):
                if i < len(starter_ids):
                    slots.append({"userCharacterId": starter_ids[i], "slotUserType": "COT_Owner"})
                else:
                    slots.append({"userCharacterId": "0", "slotUserType": "COT_None"})
        else:
            slots = [{"userCharacterId": "0", "slotUserType": "COT_None"} for _ in range(n)]
        out.append({"slotType": slot_type, "formationUid": BASIC_FORMATION_UID, "slots": slots})
    return out


@handler("userLoginReq")
def handle_user_login(req: dict):
    access_token = (req.get("userLoginReq") or {}).get("accessToken", "")
    platform_data_arr = (req.get("userLoginReq") or {}).get("userPlatformData") or []

    user_raw = store.find_by_access_token(access_token)
    if not user_raw:
        print(f"userLoginReq: unknown accessToken {access_token[:16]}...")
        return {"protocolId": 203, "result": "ErrorPacketTokenInvalid", "userLoginRsp": {}}

    user = gamelogic.apply_energy_charge(user_raw)
    store.touch_last_login(user["user_id"], store.now_ms())

    # Mission baseline (idempotent). CheckSkipCondition treats a missing entry
    # as SKIP=true, so tutorial idx 3-6 branches evaporate without this seed.
    store.grant_starter_missions(user["user_id"])
    # Achievement baseline (idempotent, INSERT OR IGNORE) — also covers accounts
    # that registered before this feature existed, not just fresh registrations.
    store.grant_all_achievements(user["user_id"])

    # New guest without a nickname -> ErrorUserNotRegistered drives the client
    # into the nickname + character-creation scene. Returning ResultOk + a
    # synthetic body sends it down the lobby path, which NREs on the first
    # empty list and strands the loader.
    if not user["name"]:
        print(f"userLoginReq: new guest user_id={user['user_id']} - ErrorUserNotRegistered")
        return {"protocolId": 203, "result": "ErrorUserNotRegistered", "userLoginRsp": {}}

    platform_data = (
        next((p for p in platform_data_arr if p.get("platformCode") == "PC_Gamebase"), None)
        or (platform_data_arr[0] if platform_data_arr else None)
        or {"platformCode": "PC_Gamebase", "platformId": user["idp_user_key"]}
    )

    now_sec = int(time.time())
    characters = store.list_characters_by_user(user["user_id"])
    user_characters = [build_msg_user_character_wire(c, now_sec) for c in characters]

    import random
    from .misc import handle_server_time

    user_login_rsp = {
        "serverConfig": {
            # ChatNetworkManager/SeaBattle (Cannae.Chat) connect via Best HTTP's
            # SocketManager (real Socket.IO client) — client never even attempted
            # the chat connection over plain http; nginx already terminates real
            # TLS on 443 for this domain, so both socket.io endpoints use that
            # instead. boardServer/translateServer/relayServer are plain REST (no
            # "socket.io" in the path, different transport) and stay on http —
            # unproven to have the same issue, no evidence to fix what isn't shown broken.
            "chatServer": f"https://{_HOST}/chat/socket.io/",
            "boardServer": f"{_BASE_URL}/board/v1/u-api/",
            "translateServer": f"{_BASE_URL}/translate/",
            "relayServer": f"{_BASE_URL}/relay/fs",
            "seaBattleServer": f"https://{_HOST}/sb/socket.io/",
        },
        "token": user["access_token"],
        "ticket": random.randint(0, 0xFFFFFFFF),
        "account": {
            "accountId": user["account_id"],
            "accountType": "AT_User",
            "accountState": "AS_Normal",
            "unregDate": "0",
            "country": "US",
            "checkPurchasable": True,
        },
        "platformData": platform_data,
        "user": store.build_msg_user(user),
        "userCharacters": user_characters,
        "userMissions": [store.build_msg_user_mission(m) for m in store.list_missions_by_user(user["user_id"])],
        "userAchievements": [store.build_msg_user_achievement(a) for a in store.list_achievements_by_user(user["user_id"])],
        "userGears": [store.build_msg_user_gear(g) for g in store.list_gears_by_user(user["user_id"])],
        "userItems": [store.build_msg_user_item(i) for i in store.list_items_by_user(user["user_id"])],
        "storyClearHistories": [store.build_msg_user_story_clear_history(s)
                                for s in store.list_story_clears_by_user(user["user_id"])],
        "userFormations": [{"formationUid": BASIC_FORMATION_UID}],
        "characterSlotDatas": _build_character_slot_datas(user["user_id"], characters),
    }
    # Live login multi-rsp leads with serverTime (102) so TimeHelper is primed
    # before any dated UI (Summon, events) runs. Without it ticket.currentTime
    # stays a broken negative and openDate filters wipe every banner.
    return [
        handle_server_time(req),
        {"protocolId": 203, "userLoginRsp": user_login_rsp},
    ]


@handler("userRegisterReq")
def handle_user_register(req: dict):
    body = req.get("userRegisterReq") or {}
    access_token = body.get("accessToken", "")

    user = store.find_by_access_token(access_token)
    if not user:
        print(f"userRegisterReq: unknown accessToken {access_token[:16]}...")
        return {"protocolId": 202, "result": "ErrorPacketTokenInvalid", "userRegisterRsp": {}}

    store.update_profile_for_registration(
        user["user_id"],
        str(body.get("name", "")),
        str(body.get("masterGenderType", "")),
        {
            "skin": str(body.get("masterSkinType", "")),
            "hair": str(body.get("masterHairType", "")),
            "hairColor": str(body.get("masterHairColorType", "")),
        },
    )
    # Roster + mission baseline the tutorial battle party lookup / skipCondition
    # checks depend on.
    store.grant_starter_characters(user["user_id"])
    store.grant_starter_missions(user["user_id"])
    store.seed_welcome_gifts(user["user_id"])  # welcome mailbox (gold/gems/energy/summon stones)

    return {"protocolId": 202, "userRegisterRsp": {}}


@handler("checkUserNameReq")
def handle_check_user_name(req: dict):
    name = (req.get("checkUserNameReq") or {}).get("name", "")
    # Echoing the name back = "name accepted"; always accept on the dev server.
    return {"protocolId": 201, "checkUserNameRsp": {"name": name}}
