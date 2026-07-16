"""Writable per-user SQLite store. Ports cannae src/db/db.ts + src/db/schema/*.ts.

Consolidated into one module (cannae splits it across seven files whose
module-level table creation + prepared statements form an implicit init order);
a single module makes the Python import order explicit and keeps the row-shape
helpers next to their tables.

DB rows are plain dicts (column name -> value), so cannae's `{...row, x}` spread
idiom ports directly to `{**row, "x": ...}`. All uint32 master hashes are stored
as plain integers; only the read-only master DB (master.py) uses hex strings.
"""
import json
import sqlite3
import time
import uuid

from . import master
from .config import config, repo_root
from .constants import ENERGY_CHARGE_TICK_SEC
from .session import generate_access_token

DEFAULT_MAX_ENERGY = 12000


def u32(x) -> int:
    return int(x) & 0xFFFFFFFF


def now_ms() -> int:
    return int(time.time() * 1000)


def now_sec() -> int:
    return int(time.time())


# ── connection ──────────────────────────────────────────────────────────────
_DB_DIR = repo_root / "db"
_DB_DIR.mkdir(parents=True, exist_ok=True)
_DB_FILE = _DB_DIR / "loh.db"

_conn = sqlite3.connect(str(_DB_FILE), check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.execute("PRAGMA journal_mode = WAL")
_conn.execute("PRAGMA foreign_keys = ON")


def _one(sql: str, params=()) -> dict | None:
    row = _conn.execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def _all(sql: str, params=()) -> list[dict]:
    return [dict(r) for r in _conn.execute(sql, params).fetchall()]


# ── users ───────────────────────────────────────────────────────────────────
def create_users_table() -> None:
    _conn.executescript(f"""
        CREATE TABLE IF NOT EXISTS users (
            user_id             TEXT    PRIMARY KEY,
            account_id          TEXT    NOT NULL,
            idp_code            TEXT    NOT NULL,
            idp_user_key        TEXT    NOT NULL,
            access_token        TEXT    NOT NULL,
            access_token_secret TEXT    NOT NULL,
            name                TEXT    NOT NULL DEFAULT '',
            create_date         INTEGER NOT NULL,
            last_login_date     INTEGER NOT NULL,
            master_gender_type  TEXT    NOT NULL DEFAULT '',
            master_appearance   TEXT    NOT NULL DEFAULT '{{}}',
            tutorial_step_uid   INTEGER NOT NULL DEFAULT 0,
            energy              INTEGER NOT NULL DEFAULT {DEFAULT_MAX_ENERGY},
            energy_update_date  INTEGER NOT NULL DEFAULT 0,
            max_energy          INTEGER NOT NULL DEFAULT {DEFAULT_MAX_ENERGY},
            gold                INTEGER NOT NULL DEFAULT 0,
            cash_gem            INTEGER NOT NULL DEFAULT 0,
            free_gem            INTEGER NOT NULL DEFAULT 0,
            fame                INTEGER NOT NULL DEFAULT 0,
            cube                INTEGER NOT NULL DEFAULT 0,
            summon_stone        INTEGER NOT NULL DEFAULT 0,
            summon_mileage      INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS users_idp_lookup ON users(idp_code, idp_user_key);
        CREATE UNIQUE INDEX IF NOT EXISTS users_access_token ON users(access_token);
    """)
    existing = {r["name"] for r in _conn.execute("PRAGMA table_info(users)")}
    if "summon_mileage" not in existing:
        _conn.execute("ALTER TABLE users ADD COLUMN summon_mileage INTEGER NOT NULL DEFAULT 0")
    if "clan_id" not in existing:  # used by the clan handlers
        _conn.execute("ALTER TABLE users ADD COLUMN clan_id TEXT NOT NULL DEFAULT ''")


def find_by_idp(idp_code: str, idp_user_key: str) -> dict | None:
    return _one("SELECT * FROM users WHERE idp_code = ? AND idp_user_key = ?",
                (idp_code, idp_user_key))


def find_by_access_token(access_token: str) -> dict | None:
    return _one("SELECT * FROM users WHERE access_token = ?", (access_token,))


def find_by_user_id(user_id: str) -> dict | None:
    return _one("SELECT * FROM users WHERE user_id = ?", (user_id,))


def get_user(user_id: str) -> dict | None:
    return find_by_user_id(user_id)


_UPDATABLE_USER_COLS = {"clan_id", "name", "master_gender_type", "master_appearance"}


def update_user_basic(user_id: str, updates: dict) -> None:
    cols = {k: v for k, v in updates.items() if k in _UPDATABLE_USER_COLS}
    if not cols:
        return
    sets = ", ".join(f"{k} = ?" for k in cols)
    with _conn:
        _conn.execute(f"UPDATE users SET {sets} WHERE user_id = ?", (*cols.values(), user_id))


def find_most_recent_guest() -> dict | None:
    return _one("SELECT * FROM users WHERE idp_code = 'guest' "
                "ORDER BY last_login_date DESC LIMIT 1")


def touch_last_login(user_id: str, now: int) -> None:
    with _conn:
        _conn.execute("UPDATE users SET last_login_date = ? WHERE user_id = ?",
                      (now, user_id))


def set_idp_user_key(user_id: str, idp_user_key: str) -> None:
    with _conn:
        _conn.execute("UPDATE users SET idp_user_key = ? WHERE user_id = ?",
                      (idp_user_key, user_id))


def set_tutorial_step_uid(user_id: str, tutorial_step_uid: int) -> None:
    with _conn:
        _conn.execute("UPDATE users SET tutorial_step_uid = ? WHERE user_id = ?",
                      (tutorial_step_uid, user_id))


def update_energy_state(energy: int, energy_update_date: int, user_id: str) -> None:
    with _conn:
        _conn.execute("UPDATE users SET energy = ?, energy_update_date = ? WHERE user_id = ?",
                      (energy, energy_update_date, user_id))


def update_resources(gold, cash_gem, free_gem, fame, cube, summon_stone, user_id) -> None:
    with _conn:
        _conn.execute(
            "UPDATE users SET gold=?, cash_gem=?, free_gem=?, fame=?, cube=?, summon_stone=? "
            "WHERE user_id = ?",
            (gold, cash_gem, free_gem, fame, cube, summon_stone, user_id))


def update_profile_for_registration(user_id, name, master_gender, appearance: dict) -> None:
    with _conn:
        _conn.execute(
            "UPDATE users SET name=?, master_gender_type=?, master_appearance=? WHERE user_id=?",
            (name, master_gender, json.dumps(appearance), user_id))


def create_user(idp_code: str, idp_user_key: str, name: str = "") -> dict:
    import random
    now = now_ms()
    user_id = str(random.randint(0, 0x7FFFFFFF - 1))
    row = {
        "user_id": user_id,
        "account_id": user_id,
        "idp_code": idp_code,
        "idp_user_key": idp_user_key,
        "access_token": generate_access_token(),
        "access_token_secret": str(uuid.uuid4()),
        "name": name,
        "create_date": now,
        "last_login_date": now,
        "master_gender_type": "",
        "master_appearance": "{}",
        "tutorial_step_uid": 0,
        "energy": DEFAULT_MAX_ENERGY,
        "energy_update_date": now_sec(),
        "max_energy": DEFAULT_MAX_ENERGY,
        "gold": 10000000, "cash_gem": 100000, "free_gem": 100000,
        "fame": 1000000, "cube": 0, "summon_stone": 0, "summon_mileage": 0,
    }
    with _conn:
        _conn.execute(
            """INSERT INTO users (user_id, account_id, idp_code, idp_user_key,
                    access_token, access_token_secret, name, create_date, last_login_date,
                    energy, energy_update_date, max_energy,
                    gold, cash_gem, free_gem, fame, cube, summon_stone)
               VALUES (:user_id,:account_id,:idp_code,:idp_user_key,
                    :access_token,:access_token_secret,:name,:create_date,:last_login_date,
                    :energy,:energy_update_date,:max_energy,
                    :gold,:cash_gem,:free_gem,:fame,:cube,:summon_stone)""",
            row)
    return row


def compute_energy_charge_time(user: dict) -> int:
    """Seconds until the next charge tick (proto MsgUser.energy_charge_time,
    field 10). 0 = at max / no pending tick."""
    if user["energy"] >= user["max_energy"]:
        return 0
    now = now_sec()
    anchor = user["energy_update_date"] or now
    elapsed = max(0, now - anchor)
    return ENERGY_CHARGE_TICK_SEC - (elapsed % ENERGY_CHARGE_TICK_SEC)


def build_msg_user(user: dict) -> dict:
    create_sec = user["create_date"] // 1000
    appearance = json.loads(user["master_appearance"]) if user["master_appearance"] else {}
    user_master = {
        "gender": user["master_gender_type"] or "MGT_Male",
        "skin": appearance.get("skin") or "MST_Skin1",
        "hair": appearance.get("hair") or "MHT_Hair1",
        "hairColor": appearance.get("hairColor") or "MHCT_Color1",
    }
    return {
        "userId": user["user_id"],
        "accountId": user["account_id"],
        "name": user["name"],
        "lev": 1,
        "exp": 0,
        "gold": user["gold"],
        "cashGem": user["cash_gem"],
        "freeGem": user["free_gem"],
        "summonStone": user["summon_stone"],
        "cashSummonStone": 0,
        "freeSummonStone": user["summon_stone"],
        "summonMileage": user.get("summon_mileage", 0),
        "energy": user["energy"],
        "energyChargeTime": compute_energy_charge_time(user),
        "fame": user["fame"],
        "cube": user["cube"],
        "clanPoint": 0,
        "helloMessage": "",
        "maxEnergy": user["max_energy"],
        "tutorialStepUid": user.get("tutorial_step_uid") or 0,
        "timezone": -14400,
        "userMaster": user_master,
        "arenaEnergy": 0,
        "createDate": str(create_sec),
        "lastReviewDate": str(create_sec),
        "profileIconUid": 0,
    }


# ── user_characters ─────────────────────────────────────────────────────────
def create_user_characters_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_characters (
            character_id     INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id          TEXT    NOT NULL,
            character_uid    INTEGER NOT NULL,
            grade            INTEGER NOT NULL DEFAULT 1,
            awaken           INTEGER NOT NULL DEFAULT 1,
            lev              INTEGER NOT NULL DEFAULT 1,
            exp              INTEGER NOT NULL DEFAULT 0,
            skill1_lev       INTEGER NOT NULL DEFAULT 1,
            skill2_lev       INTEGER NOT NULL DEFAULT 1,
            skill3_lev       INTEGER NOT NULL DEFAULT 1,
            passive1_lev     INTEGER NOT NULL DEFAULT 1,
            passive2_lev     INTEGER NOT NULL DEFAULT 1,
            weapon_uid       INTEGER NOT NULL DEFAULT 0,
            last_battle_date INTEGER NOT NULL DEFAULT 0,
            gear_slot_id1    INTEGER NOT NULL DEFAULT 0,
            gear_slot_id2    INTEGER NOT NULL DEFAULT 0,
            gear_slot_id3    INTEGER NOT NULL DEFAULT 0,
            gear_slot_id4    INTEGER NOT NULL DEFAULT 0,
            gear_slot_id5    INTEGER NOT NULL DEFAULT 0,
            gear_slot_id6    INTEGER NOT NULL DEFAULT 0,
            UNIQUE (user_id, character_uid)
        );
    """)


STARTER_CHARACTERS = [
    {"uid": 0x96FA0CA1, "grade": 3, "weapon": 0},  # FramW      (Guardian, Water)
    {"uid": 0x8C0BF19C, "grade": 3, "weapon": 0},  # JohannL    (Warrior,  Light)
    {"uid": 0x6700B8C8, "grade": 3, "weapon": 0},  # CharlotteE (Priest,   Earth)
]


def list_characters_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_characters WHERE user_id = ?", (user_id,))


def find_character_by_id(character_id: int) -> dict | None:
    return _one("SELECT * FROM user_characters WHERE character_id = ?", (character_id,))


def find_character_by_uid(user_id: str, character_uid: int) -> dict | None:
    return _one("SELECT * FROM user_characters WHERE user_id = ? AND character_uid = ?",
                (user_id, u32(character_uid)))


def insert_character(user_id: str, character_uid: int, grade: int) -> dict:
    """Insert one owned character (used by summon; dupe check is the caller's
    job). grade = the summoned star rating."""
    with _conn:
        cur = _conn.execute(
            """INSERT INTO user_characters
                 (user_id, character_uid, grade, awaken, lev, exp,
                  skill1_lev, skill2_lev, skill3_lev, passive1_lev, passive2_lev, weapon_uid)
               VALUES (?,?,?,1,1,0,1,1,1,1,1,0)""",
            (user_id, u32(character_uid), grade))
    return find_character_by_id(int(cur.lastrowid))


def set_character_lev_exp(character_id: int, lev: int, exp: int) -> None:
    with _conn:
        _conn.execute("UPDATE user_characters SET lev = ?, exp = ? WHERE character_id = ?",
                      (lev, exp, character_id))


def set_character_awaken(character_id: int, awaken: int) -> None:
    with _conn:
        _conn.execute("UPDATE user_characters SET awaken = ? WHERE character_id = ?",
                      (awaken, character_id))


def set_character_grade(character_id: int, grade: int) -> None:
    with _conn:
        _conn.execute("UPDATE user_characters SET grade = ? WHERE character_id = ?",
                      (grade, character_id))


_SKILL_COLS = {"skill1_lev", "skill2_lev", "skill3_lev", "passive1_lev", "passive2_lev"}


def set_character_skill(character_id: int, col: str, lev: int) -> None:
    if col not in _SKILL_COLS:  # whitelist guards the f-string interpolation
        raise ValueError(f"bad skill column: {col}")
    with _conn:
        _conn.execute(f"UPDATE user_characters SET {col} = ? WHERE character_id = ?",
                      (lev, character_id))


def set_gear_slots(character_id: int, slots) -> None:
    s = [int(slots[i]) if i < len(slots) and slots[i] else 0 for i in range(6)]
    with _conn:
        _conn.execute(
            "UPDATE user_characters SET gear_slot_id1=?, gear_slot_id2=?, gear_slot_id3=?, "
            "gear_slot_id4=?, gear_slot_id5=?, gear_slot_id6=? WHERE character_id = ?",
            (*s, character_id))


def apply_exp_gain(character_id: int, xp_gain: int) -> dict:
    character = find_character_by_id(character_id)
    if not character:
        return {"prevLev": 1, "prevExp": 0, "afterLev": 1, "afterExp": 0}
    prev_lev, prev_exp = character["lev"], character["exp"]
    new_lev = character["lev"]
    new_exp = character["exp"] + xp_gain
    max_lev = master.get_max_lev_for_grade(character["grade"])
    while new_lev < max_lev:
        to_next = master.get_character_level_xp_to_next(character["grade"], new_lev)
        if to_next <= 0 or new_exp < to_next:
            break
        new_exp -= to_next
        new_lev += 1
    if new_lev >= max_lev:
        new_exp = 0
    set_character_lev_exp(character_id, new_lev, new_exp)
    return {"prevLev": prev_lev, "prevExp": prev_exp, "afterLev": new_lev, "afterExp": new_exp}


def grant_starter_characters(user_id: str) -> None:
    with _conn:
        for c in STARTER_CHARACTERS:
            _conn.execute(
                """INSERT OR IGNORE INTO user_characters
                    (user_id, character_uid, grade, awaken, lev, exp,
                     skill1_lev, skill2_lev, skill3_lev, passive1_lev, passive2_lev, weapon_uid)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (user_id, c["uid"], c["grade"], 1, 1, 0, 1, 1, 1, 1, 1, c["weapon"]))


# ── user_missions ───────────────────────────────────────────────────────────
def create_user_missions_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_missions (
            user_id        TEXT    NOT NULL,
            quest_uid      INTEGER NOT NULL,
            count          INTEGER NOT NULL DEFAULT 0,
            goal_count     INTEGER NOT NULL DEFAULT 1,
            receive_reward INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, quest_uid)
        );
    """)


STARTER_MISSIONS = [
    {"quest_uid": 0xD975578A, "count": 1, "goal_count": 1, "receive_reward": 0},  # ch01.001 tutorial battle done
    {"quest_uid": 0xD87555F7, "count": 0, "goal_count": 1, "receive_reward": 0},  # ch01.002 win stage 1-1
    {"quest_uid": 0xD7755464, "count": 0, "goal_count": 1, "receive_reward": 0},  # ch01.003 equip 1 gear on Fram
    {"quest_uid": 0xD67552D1, "count": 0, "goal_count": 3, "receive_reward": 0},  # ch01.004 enhance gear x3
]


def list_missions_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_missions WHERE user_id = ?", (user_id,))


def find_mission(user_id: str, quest_uid: int) -> dict | None:
    return _one("SELECT * FROM user_missions WHERE user_id = ? AND quest_uid = ?",
                (user_id, u32(quest_uid)))


def grant_starter_missions(user_id: str) -> None:
    with _conn:
        for m in STARTER_MISSIONS:
            _conn.execute(
                "INSERT OR IGNORE INTO user_missions (user_id, quest_uid, count, goal_count, receive_reward) "
                "VALUES (?,?,?,?,?)",
                (user_id, m["quest_uid"], m["count"], m["goal_count"], m["receive_reward"]))


def increment_mission_count(user_id: str, quest_uid: int, delta: int) -> dict | None:
    row = find_mission(user_id, quest_uid)
    if not row:
        return None
    next_count = min(row["count"] + delta, row["goal_count"])
    if next_count == row["count"]:
        return row
    with _conn:
        _conn.execute("UPDATE user_missions SET count = ? WHERE user_id = ? AND quest_uid = ?",
                      (next_count, user_id, u32(quest_uid)))
    return {**row, "count": next_count}


def mark_mission_received(user_id: str, quest_uid: int) -> dict | None:
    """Mark a quest reward as claimed. UPSERT so non-starter missions (never
    pre-inserted into user_missions) still persist receive_reward=1 — otherwise
    getQuestClearReward stays claimable forever (UPDATE touches 0 rows)."""
    qu = u32(quest_uid)
    with _conn:
        _conn.execute(
            """INSERT INTO user_missions (user_id, quest_uid, count, goal_count, receive_reward)
               VALUES (?,?,1,1,1)
               ON CONFLICT(user_id, quest_uid) DO UPDATE SET receive_reward = 1""",
            (user_id, qu),
        )
    return find_mission(user_id, qu)


# ── user_achievements ────────────────────────────────────────────────────────
def create_user_achievements_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_achievements (
            user_id        TEXT    NOT NULL,
            quest_uid      INTEGER NOT NULL,
            count          INTEGER NOT NULL DEFAULT 0,
            goal_count     INTEGER NOT NULL DEFAULT 1,
            receive_reward INTEGER NOT NULL DEFAULT 0,
            open           INTEGER NOT NULL DEFAULT 1,
            show_complete  INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, quest_uid)
        );
    """)


def list_achievements_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_achievements WHERE user_id = ?", (user_id,))


def find_achievement(user_id: str, quest_uid: int) -> dict | None:
    return _one("SELECT * FROM user_achievements WHERE user_id = ? AND quest_uid = ?",
                (user_id, u32(quest_uid)))


def grant_all_achievements(user_id: str) -> None:
    """Seed every quest__f501_Achievement row (702 total) at count=0, open=True —
    unlock-chain gating (f14:next_u32) and per-condition auto-progress (level,
    battles won, etc.) aren't modeled; this matches the same simplification
    already used for missions (real master data, no event-driven tracking)."""
    with _conn:
        for a in master.get_all_achievements():
            _conn.execute(
                "INSERT OR IGNORE INTO user_achievements "
                "(user_id, quest_uid, count, goal_count, receive_reward, open, show_complete) "
                "VALUES (?,?,0,?,0,1,0)",
                (user_id, a["quest_uid"], a["goal_count"]))


def mark_achievement_received(user_id: str, quest_uid: int) -> dict | None:
    """Mirrors mark_mission_received's UPSERT — persists even if grant_all_achievements
    hasn't run for this account yet (pre-existing users from before this feature)."""
    qu = u32(quest_uid)
    with _conn:
        _conn.execute(
            """INSERT INTO user_achievements
               (user_id, quest_uid, count, goal_count, receive_reward, open, show_complete)
               VALUES (?,?,1,1,1,1,1)
               ON CONFLICT(user_id, quest_uid) DO UPDATE SET receive_reward = 1, show_complete = 1""",
            (user_id, qu),
        )
    return find_achievement(user_id, qu)


def build_msg_user_achievement(row: dict) -> dict:
    return {
        "questUid": u32(row["quest_uid"]),
        "count": row["count"],
        "goalCount": row["goal_count"],
        "receiveReward": row["receive_reward"] == 1,
        "open": row["open"] == 1,
        "showComplete": row["show_complete"] == 1,
    }


def build_msg_user_mission(row: dict) -> dict:
    return {
        "questUid": u32(row["quest_uid"]),
        "count": row["count"],
        "goalCount": row["goal_count"],
        "receiveReward": row["receive_reward"] == 1,
    }


# ── user_gears ──────────────────────────────────────────────────────────────
def create_user_gears_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_gears (
            gear_id                        INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id                        TEXT    NOT NULL,
            gear_uid                       INTEGER NOT NULL,
            equip_yn                       INTEGER NOT NULL DEFAULT 0,
            rare                           INTEGER NOT NULL DEFAULT 1,
            lev                            INTEGER NOT NULL DEFAULT 0,
            main_effect_uid                INTEGER NOT NULL DEFAULT 0,
            born_optional_effect_count     INTEGER NOT NULL DEFAULT 0,
            optional_effects               TEXT    NOT NULL DEFAULT '[]',
            exclusive_effect_character_uid INTEGER NOT NULL DEFAULT 0,
            exclusive_effect_uid           INTEGER NOT NULL DEFAULT 0,
            lock_yn                        INTEGER NOT NULL DEFAULT 0,
            update_timestamp               INTEGER NOT NULL DEFAULT 0,
            equip_to_user_character_id     INTEGER NOT NULL DEFAULT 0,
            equip_to_slot_type             INTEGER NOT NULL DEFAULT 0
        );
    """)


def list_gears_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_gears WHERE user_id = ?", (user_id,))


def find_gear_by_id(gear_id: int) -> dict | None:
    return _one("SELECT * FROM user_gears WHERE gear_id = ?", (gear_id,))


def list_equipped_by_character(character_id: int) -> list[dict]:
    return _all("SELECT * FROM user_gears WHERE equip_to_user_character_id = ?", (character_id,))


def insert_gear(row: dict) -> dict:
    with _conn:
        cur = _conn.execute(
            """INSERT INTO user_gears
                (user_id, gear_uid, equip_yn, rare, lev, main_effect_uid,
                 born_optional_effect_count, optional_effects,
                 exclusive_effect_character_uid, exclusive_effect_uid,
                 lock_yn, update_timestamp, equip_to_user_character_id, equip_to_slot_type)
               VALUES (:user_id,:gear_uid,:equip_yn,:rare,:lev,:main_effect_uid,
                 :born_optional_effect_count,:optional_effects,
                 :exclusive_effect_character_uid,:exclusive_effect_uid,
                 :lock_yn,:update_timestamp,:equip_to_user_character_id,:equip_to_slot_type)""",
            row)
        return {**row, "gear_id": int(cur.lastrowid)}


def set_gear_equip(gear_id: int, user_character_id: int, slot_type: int) -> None:
    with _conn:
        _conn.execute(
            "UPDATE user_gears SET equip_yn=?, equip_to_user_character_id=?, equip_to_slot_type=? "
            "WHERE gear_id = ?",
            (1 if user_character_id > 0 else 0, user_character_id, slot_type, gear_id))


def set_gear_lev(gear_id: int, lev: int) -> None:
    with _conn:
        _conn.execute("UPDATE user_gears SET lev = ? WHERE gear_id = ?", (lev, gear_id))


def delete_gear(gear_id: int) -> None:
    with _conn:
        _conn.execute("DELETE FROM user_gears WHERE gear_id = ?", (gear_id,))


def build_msg_user_gear(row: dict) -> dict:
    try:
        parsed = json.loads(row["optional_effects"])
        optional_effects = [u32(v) for v in parsed] if isinstance(parsed, list) else []
    except Exception:
        optional_effects = []
    return {
        "gearId": str(row["gear_id"]),
        "gearUid": u32(row["gear_uid"]),
        "equipYn": row["equip_yn"] == 1,
        "rare": row["rare"],
        "lev": row["lev"],
        "mainEffectUid": u32(row["main_effect_uid"]),
        "bornOptionalEffectCount": row["born_optional_effect_count"],
        "optionalEffects": optional_effects,
        "exclusiveEffectCharacterUid": u32(row["exclusive_effect_character_uid"]),
        "exclusiveEffectUid": u32(row["exclusive_effect_uid"]),
        "lockYn": row["lock_yn"] == 1,
        "updateTimestamp": row["update_timestamp"],
        "isAuctionRegistered": False,
        "userCharacterId": str(row["equip_to_user_character_id"]),
        "presetUserCharacterId": "0",
    }


# ── user_items ──────────────────────────────────────────────────────────────
def create_user_items_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_items (
            user_id    TEXT    NOT NULL,
            item_uid   INTEGER NOT NULL,
            item_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, item_uid)
        );
    """)


def list_items_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_items WHERE user_id = ?", (user_id,))


def find_item(user_id: str, item_uid: int) -> dict | None:
    return _one("SELECT * FROM user_items WHERE user_id = ? AND item_uid = ?",
                (user_id, u32(item_uid)))


def add_item(user_id: str, item_uid: int, delta: int) -> dict:
    with _conn:
        _conn.execute(
            "INSERT INTO user_items (user_id, item_uid, item_count) VALUES (?,?,?) "
            "ON CONFLICT(user_id, item_uid) DO UPDATE SET item_count = item_count + excluded.item_count",
            (user_id, u32(item_uid), delta))
    return find_item(user_id, item_uid)


def consume_item(user_id: str, item_uid: int, delta: int) -> dict | None:
    with _conn:
        _conn.execute(
            "UPDATE user_items SET item_count = MAX(0, item_count - ?) WHERE user_id = ? AND item_uid = ?",
            (delta, user_id, u32(item_uid)))
    return find_item(user_id, item_uid)


def build_msg_user_item(row: dict) -> dict:
    return {"itemUid": u32(row["item_uid"]), "itemCount": row["item_count"]}


# ── user_story_clears ───────────────────────────────────────────────────────
def create_user_story_clears_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_story_clears (
            user_id         TEXT    NOT NULL,
            substage_uid    INTEGER NOT NULL,
            challenge_count INTEGER NOT NULL DEFAULT 0,
            clear_count     INTEGER NOT NULL DEFAULT 0,
            clear_grade     INTEGER NOT NULL DEFAULT 0,
            update_date     INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, substage_uid)
        );
    """)


def list_story_clears_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_story_clears WHERE user_id = ?", (user_id,))


def record_attempt(user_id, substage_uid, challenge_delta, clear_delta, clear_grade, now_sec_) -> dict:
    with _conn:
        _conn.execute(
            """INSERT INTO user_story_clears
                (user_id, substage_uid, challenge_count, clear_count, clear_grade, update_date)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(user_id, substage_uid) DO UPDATE SET
                 challenge_count = excluded.challenge_count + user_story_clears.challenge_count,
                 clear_count     = excluded.clear_count     + user_story_clears.clear_count,
                 clear_grade     = MAX(excluded.clear_grade, user_story_clears.clear_grade),
                 update_date     = excluded.update_date""",
            (user_id, u32(substage_uid), challenge_delta, clear_delta, clear_grade, now_sec_))
    return _one("SELECT * FROM user_story_clears WHERE user_id = ? AND substage_uid = ?",
                (user_id, u32(substage_uid)))


def build_msg_user_story_clear_history(row: dict) -> dict:
    return {
        "substageUid": u32(row["substage_uid"]),
        "challengeCount": row["challenge_count"],
        "clearCount": row["clear_count"],
        "clearGrade": row["clear_grade"],
        "updateDate": str(row["update_date"]),
    }


# ── user_character_slot_data ────────────────────────────────────────────────
def create_user_character_slot_data_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_character_slot_data (
            user_id           TEXT    NOT NULL,
            slot_type         TEXT    NOT NULL,
            slot_index        INTEGER NOT NULL,
            user_character_id INTEGER NOT NULL,
            PRIMARY KEY (user_id, slot_type, slot_index)
        );
    """)


def upsert_slots(user_id: str, slot_type: str, slots: list) -> None:
    with _conn:
        _conn.execute("DELETE FROM user_character_slot_data WHERE user_id = ? AND slot_type = ?",
                      (user_id, slot_type))
        for i, s in enumerate(slots):
            cid = int((s or {}).get("userCharacterId") or 0)
            if cid != 0:
                _conn.execute(
                    "INSERT INTO user_character_slot_data (user_id, slot_type, slot_index, user_character_id) "
                    "VALUES (?,?,?,?)",
                    (user_id, slot_type, i, cid))


def list_slots_by_user_and_type(user_id: str, slot_type: str) -> list[dict]:
    return _all(
        "SELECT slot_index, user_character_id FROM user_character_slot_data "
        "WHERE user_id = ? AND slot_type = ? ORDER BY slot_index ASC",
        (user_id, slot_type))


def add_summon_mileage(user_id: str, delta: int) -> None:
    if delta:
        with _conn:
            _conn.execute("UPDATE users SET summon_mileage = summon_mileage + ? WHERE user_id = ?",
                          (delta, user_id))


# ── user_weapons ────────────────────────────────────────────────────────────
def create_user_weapons_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_weapons (
            weapon_id   INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id     TEXT    NOT NULL,
            weapon_uid  INTEGER NOT NULL,
            tier        INTEGER NOT NULL DEFAULT 1,
            exp         INTEGER NOT NULL DEFAULT 0,
            create_date INTEGER NOT NULL DEFAULT 0
        );
    """)


def list_weapons_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_weapons WHERE user_id = ?", (user_id,))


def insert_weapon(user_id: str, weapon_uid: int, tier: int) -> dict:
    ts = now_sec()
    with _conn:
        cur = _conn.execute(
            "INSERT INTO user_weapons (user_id, weapon_uid, tier, exp, create_date) VALUES (?,?,?,?,?)",
            (user_id, u32(weapon_uid), tier, 0, ts))
    return {"weapon_id": int(cur.lastrowid), "user_id": user_id,
            "weapon_uid": u32(weapon_uid), "tier": tier, "exp": 0, "create_date": ts}


def build_msg_user_weapon(row: dict) -> dict:
    return {"weaponUid": u32(row["weapon_uid"]), "tier": row["tier"],
            "exp": row["exp"], "createDate": str(row["create_date"])}


# ── user_summon_counts (pity) ───────────────────────────────────────────────
def create_user_summon_counts_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_summon_counts (
            user_id     TEXT    NOT NULL,
            summon_type TEXT    NOT NULL,
            count       INTEGER NOT NULL DEFAULT 0,
            ceil_type   TEXT    NOT NULL DEFAULT 'SCT_Normal',
            PRIMARY KEY (user_id, summon_type)
        );
    """)


def get_summon_count(user_id: str, summon_type: str) -> dict | None:
    return _one("SELECT * FROM user_summon_counts WHERE user_id = ? AND summon_type = ?",
                (user_id, summon_type))


def set_summon_count(user_id: str, summon_type: str, count: int, ceil_type: str) -> dict:
    """Set the absolute pity counter (do_summon owns the reset-on-5-star and
    force-at-ceiling arithmetic)."""
    with _conn:
        _conn.execute(
            "INSERT INTO user_summon_counts (user_id, summon_type, count, ceil_type) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, summon_type) DO UPDATE SET count = excluded.count, "
        "ceil_type = excluded.ceil_type",
            (user_id, summon_type, count, ceil_type))
    return get_summon_count(user_id, summon_type)


def set_arena_defense(user_id: str, defense_team: str) -> None:
    with _conn:
        _conn.execute("UPDATE user_arena SET defense_team = ? WHERE user_id = ?", (defense_team, user_id))

# ==============================================================================
# user_arena
# ==============================================================================
def create_user_arena_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_arena (
            user_id         TEXT    PRIMARY KEY,
            score           INTEGER NOT NULL DEFAULT 1000,
            league          TEXT    NOT NULL DEFAULT 'ALT_AmateurGlobal',
            defense_team    TEXT    NOT NULL DEFAULT '[]',
            defense_message TEXT    NOT NULL DEFAULT 'Ye Shall Be As Gods'
        );
    """)

def get_arena(user_id: str) -> dict:
    row = _one("SELECT * FROM user_arena WHERE user_id = ?", (user_id,))
    if not row:
        with _conn:
            _conn.execute("INSERT INTO user_arena (user_id) VALUES (?)", (user_id,))
        row = _one("SELECT * FROM user_arena WHERE user_id = ?", (user_id,))
    return row

def update_arena_score(user_id: str, score_delta: int) -> None:
    with _conn:
        _conn.execute("UPDATE user_arena SET score = MAX(0, score + ?) WHERE user_id = ?", (score_delta, user_id))

# Alias for arena.py which used get_user
get_user = find_by_user_id



# ==============================================================================
# clans, clan_members, clan_chat
# ==============================================================================
def create_clan_tables() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS clans (
            clan_id             TEXT    PRIMARY KEY,
            name                TEXT    NOT NULL,
            notice              TEXT    NOT NULL DEFAULT 'Welcome to the Clan!',
            message             TEXT    NOT NULL DEFAULT 'Clan Message',
            join_condition      TEXT    NOT NULL DEFAULT 'CJC_Accept',
            create_date         INTEGER NOT NULL DEFAULT 0,
            raid_season_damage  INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS clan_members (
            clan_id             TEXT    NOT NULL,
            user_id             TEXT    PRIMARY KEY,
            member_grade        TEXT    NOT NULL DEFAULT 'CMG_Member',
            left_battle_count   INTEGER NOT NULL DEFAULT 2,
            contribution_list   TEXT    NOT NULL DEFAULT '["0","0","0","0","0"]',
            used_characters     TEXT    NOT NULL DEFAULT '[]'
        );
        CREATE TABLE IF NOT EXISTS clan_chat (
            msg_id              INTEGER PRIMARY KEY AUTOINCREMENT,
            clan_id             TEXT    NOT NULL,
            user_id             TEXT    NOT NULL,
            message             TEXT    NOT NULL,
            timestamp           INTEGER NOT NULL
        );
    """)

def create_clan(clan_id: str, name: str, user_id: str) -> dict:
    import time
    now = int(time.time())
    with _conn:
        _conn.execute("INSERT INTO clans (clan_id, name, create_date) VALUES (?, ?, ?)", (clan_id, name, now))
        _conn.execute("INSERT INTO clan_members (clan_id, user_id, member_grade) VALUES (?, ?, 'CMG_Master')", (clan_id, user_id))
    return get_clan(clan_id)

def get_clan(clan_id: str) -> dict:
    return _one("SELECT * FROM clans WHERE clan_id = ?", (clan_id,))

def get_all_clans() -> list[dict]:
    return _all("SELECT * FROM clans")

def join_clan(clan_id: str, user_id: str) -> None:
    # idempotent: a user is in at most one clan, so replace any existing row
    # (re-apply or clan switch) instead of hitting the UNIQUE(user_id) constraint.
    with _conn:
        _conn.execute("DELETE FROM clan_members WHERE user_id = ?", (user_id,))
        _conn.execute("INSERT INTO clan_members (clan_id, user_id) VALUES (?, ?)", (clan_id, user_id))

def get_clan_member(user_id: str) -> dict:
    return _one("SELECT * FROM clan_members WHERE user_id = ?", (user_id,))

def get_clan_members(clan_id: str) -> list[dict]:
    return _all("SELECT * FROM clan_members WHERE clan_id = ?", (clan_id,))

def update_clan_raid_damage(clan_id: str, user_id: str, damage: int) -> None:
    # Very simplified version of accumulating damage
    import json
    with _conn:
        _conn.execute("UPDATE clans SET raid_season_damage = raid_season_damage + ? WHERE clan_id = ?", (damage, clan_id))
        
        member = _one("SELECT contribution_list FROM clan_members WHERE user_id = ?", (user_id,))
        if member:
            contribs = json.loads(member["contribution_list"])
            contribs[0] = str(int(contribs[0]) + damage)
            _conn.execute("UPDATE clan_members SET contribution_list = ? WHERE user_id = ?", (json.dumps(contribs), user_id))

def consume_raid_battle(user_id: str, characters: list) -> dict:
    import json
    with _conn:
        _conn.execute("UPDATE clan_members SET left_battle_count = max(0, left_battle_count - 1), used_characters = ? WHERE user_id = ?", (json.dumps(characters), user_id))
    return get_clan_member(user_id)

def add_clan_chat(clan_id: str, user_id: str, message: str) -> None:
    import time
    now = int(time.time())
    with _conn:
        _conn.execute("INSERT INTO clan_chat (clan_id, user_id, message, timestamp) VALUES (?, ?, ?, ?)", (clan_id, user_id, message, now))

def get_clan_chat(clan_id: str) -> list[dict]:
    import time
    now = int(time.time())
    two_days_ago = now - (48 * 3600)
    with _conn:
        _conn.execute("DELETE FROM clan_chat WHERE timestamp < ?", (two_days_ago,))
    return _all("SELECT * FROM clan_chat WHERE clan_id = ? ORDER BY timestamp DESC LIMIT 50", (clan_id,))


def add_energy(user_id: str, delta: int) -> None:
    with _conn:
        _conn.execute("UPDATE users SET energy = energy + ? WHERE user_id = ?", (delta, user_id))


# ── user_gifts (mailbox) ────────────────────────────────────────────────────
# One row per mail gift. A gift is a single reward: gift_gdt (GlobalDataType int)
# + gift_uid + gift_amount, plus sender + expiry. Mirrors MsgUserGift.
def create_user_gifts_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_gifts (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id          TEXT    NOT NULL,
            gift_sender_type TEXT    NOT NULL DEFAULT 'GST_System',
            gift_sender_uid  INTEGER NOT NULL DEFAULT 0,
            gift_msg_uid     INTEGER NOT NULL DEFAULT 0,
            gift_gdt         INTEGER NOT NULL DEFAULT 0,
            gift_uid         INTEGER NOT NULL DEFAULT 0,
            gift_amount      INTEGER NOT NULL DEFAULT 0,
            create_timestamp INTEGER NOT NULL DEFAULT 0,
            expire_timestamp INTEGER NOT NULL DEFAULT 0
        );
    """)


def list_gifts_by_user(user_id: str) -> list[dict]:
    return _all("SELECT * FROM user_gifts WHERE user_id = ? ORDER BY id ASC", (user_id,))


def find_gift(user_id: str, gift_id: int) -> dict | None:
    return _one("SELECT * FROM user_gifts WHERE user_id = ? AND id = ?", (user_id, gift_id))


def add_gift(user_id: str, gdt: int, uid: int, amount: int, *, sender_type="GST_System",
             sender_uid=0, msg_uid=0, expire_days=30) -> dict:
    now = now_sec()
    expire = now + expire_days * 86400 if expire_days else 0
    with _conn:
        cur = _conn.execute(
            """INSERT INTO user_gifts (user_id, gift_sender_type, gift_sender_uid, gift_msg_uid,
                     gift_gdt, gift_uid, gift_amount, create_timestamp, expire_timestamp)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (user_id, sender_type, sender_uid, msg_uid, gdt, u32(uid), amount, now, expire))
    return find_gift(user_id, int(cur.lastrowid))


def delete_gift(user_id: str, gift_id: int) -> None:
    with _conn:
        _conn.execute("DELETE FROM user_gifts WHERE user_id = ? AND id = ?", (user_id, gift_id))


def build_msg_user_gift(row: dict) -> dict:
    remain = max(0, row["expire_timestamp"] - now_sec()) if row["expire_timestamp"] else 2592000
    return {
        "id": str(row["id"]),
        "giftSenderType": row["gift_sender_type"],
        "giftSenderUid": u32(row["gift_sender_uid"]),
        "giftMsgUid": u32(row["gift_msg_uid"]),
        "giftGlobalDataType": row["gift_gdt"],
        "giftUid": u32(row["gift_uid"]),
        "giftAmount": row["gift_amount"],
        "createTimestamp": str(row["create_timestamp"]),
        "remainSec": str(remain),
    }


# GlobalDataType ints (from cannae_gamedata GlobalDataType enum).
_GDT_GOLD, _GDT_FREE_GEM, _GDT_ENERGY, _GDT_SUMMON_STONE = 4, 2, 5, 20


def seed_welcome_gifts(user_id: str) -> None:
    """One-shot welcome mailbox (idempotent: only if the box is empty). Includes
    summon stones so a fresh player can claim -> try the summon."""
    if list_gifts_by_user(user_id):
        return
    add_gift(user_id, _GDT_GOLD, 0, 100000)
    add_gift(user_id, _GDT_FREE_GEM, 0, 3000)
    add_gift(user_id, _GDT_ENERGY, 0, 5000)
    add_gift(user_id, _GDT_SUMMON_STONE, 0, 1500)


# ── user_purchase_records ───────────────────────────────────────────────────
def create_user_purchase_records_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_purchase_records (
            user_id       TEXT    NOT NULL,
            shop_item_uid INTEGER NOT NULL,
            category      TEXT    NOT NULL DEFAULT '',
            count         INTEGER NOT NULL DEFAULT 0,
            update_date   INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (user_id, shop_item_uid)
        );
    """)


def bump_purchase_record(user_id: str, shop_item_uid: int, category: str, delta: int) -> dict:
    ts = now_sec()
    with _conn:
        _conn.execute(
            "INSERT INTO user_purchase_records (user_id, shop_item_uid, category, count, update_date) "
            "VALUES (?,?,?,?,?) ON CONFLICT(user_id, shop_item_uid) DO UPDATE SET "
            "count = count + excluded.count, update_date = excluded.update_date, category = excluded.category",
            (user_id, u32(shop_item_uid), category, delta, ts))
    return _one("SELECT * FROM user_purchase_records WHERE user_id = ? AND shop_item_uid = ?",
                (user_id, u32(shop_item_uid)))


def build_msg_user_purchase_record(row: dict, category: str) -> dict:
    return {
        "shopItemUid": u32(row["shop_item_uid"]),
        "shopCategory": category,
        "purchaseCount": row["count"],
        "updateDate": str(row["update_date"]),
    }


def list_purchase_records_by_category(user_id: str, category: str) -> list[dict]:
    return _all("SELECT * FROM user_purchase_records WHERE user_id = ? AND category = ?",
                (user_id, category))


# ── user_dispatch (expeditions) ─────────────────────────────────────────────
def create_user_dispatch_table() -> None:
    _conn.executescript("""
        CREATE TABLE IF NOT EXISTS user_dispatch (
            user_id      TEXT    PRIMARY KEY,
            difficulty   TEXT    NOT NULL DEFAULT 'SD_None',
            regions_json TEXT    NOT NULL DEFAULT '[]',
            start_ts     INTEGER NOT NULL DEFAULT 0,
            duration     INTEGER NOT NULL DEFAULT 0,
            state        TEXT    NOT NULL DEFAULT 'DS_None'
        );
    """)


def get_dispatch(user_id: str) -> dict | None:
    return _one("SELECT * FROM user_dispatch WHERE user_id = ?", (user_id,))


def set_dispatch(user_id: str, difficulty: str, regions: list, duration: int) -> None:
    with _conn:
        _conn.execute(
            "INSERT INTO user_dispatch (user_id, difficulty, regions_json, start_ts, duration, state) "
            "VALUES (?,?,?,?,?, 'DS_Dispatching') ON CONFLICT(user_id) DO UPDATE SET "
            "difficulty=excluded.difficulty, regions_json=excluded.regions_json, "
            "start_ts=excluded.start_ts, duration=excluded.duration, state='DS_Dispatching'",
            (user_id, difficulty, json.dumps(regions), now_sec(), duration))


def clear_dispatch(user_id: str) -> None:
    with _conn:
        _conn.execute("UPDATE user_dispatch SET state='DS_None' WHERE user_id = ?", (user_id,))


# ── init ────────────────────────────────────────────────────────────────────
def init_db() -> None:
    create_users_table()
    create_user_characters_table()
    create_user_missions_table()
    create_user_achievements_table()
    create_user_gears_table()
    create_user_items_table()
    create_user_story_clears_table()
    create_user_character_slot_data_table()
    create_user_weapons_table()
    create_user_summon_counts_table()
    create_user_gifts_table()
    create_user_purchase_records_table()
    create_user_dispatch_table()
    create_user_arena_table()
    create_clan_tables()
    print("[db] schema initialized")

init_db()
