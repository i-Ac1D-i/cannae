"""Cross-layer constants. Ports cannae src/core/constants.ts + utils/constants.ts."""

PROTOCOL_VERSION = 1505845707

ENERGY_CHARGE_TICK_SEC = 30
ENERGY_PER_TICK = 60

SUMMON_CEILING_DEFAULT = 90
SUMMON_CEILING_BY_TYPE: dict[str, int] = {
    "ST_SummonPromotion": 90,          # summon.promotion.ceiling.count
    "ST_SummonWeaponPromotion": 10,    # summon.weapon.promotion.ceiling.count
    "ST_SummonSelect": 90,             # summon.select.ceiling.count
    "ST_SummonCharacterSelect": 90,    # summon.characterselect.ceiling.count
    "ST_SummonWeapon": 0,              # summon.weapon.ceiling.count — evergreen pool, no pity
}


def summon_ceiling(summon_type: str) -> int:
    return SUMMON_CEILING_BY_TYPE.get(summon_type, SUMMON_CEILING_DEFAULT)


def fnv1a32(s: str) -> int:
    """FNV-1a 32-bit hash of an ASCII master-string uid — the same
    Cannae.Library.Util.GameDataHelper.GetUidByString the client uses to turn
    "character.fram.water" into the uint32 master uid (verified: that string
    hashes to 0x96FA0CA1). Master reward_msg entries carry the string form; the
    server hashes it to resolve the character/weapon uid."""
    h = 0x811C9DC5
    for b in s.encode("utf-8"):
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h
