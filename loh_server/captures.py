"""Capture-backed replay for *display-only* protocols.

Indexes the genuine responses captured in ../astridtraffic and serves them for
protocols on an explicit allowlist that have NO real handler. This is level 2 of
the dispatch (handler > replay > empty envelope): it unblocks read-only lobby /
menu screens with real wire data without hand-writing a handler for each.

STRICTLY read-only. Anything that mutates user state (summon, purchase, gift
claim, upgrades, equip, ...) is deliberately NOT on the allowlist — those get
real generated handlers. Replaying a mutation would show the reference account's
result and persist nothing.

The captures also double as the wire-shape reference when hand-writing a real
handler (decode a capture -> see the exact fields -> fill them from live state).
"""
import json
from pathlib import Path

from .config import repo_root

_TRAFFIC = repo_root.parent / "astridtraffic"

# Response-envelope keys the builder re-derives per request; drop them from the
# stored inner response so stale capture values don't leak onto the wire.
_STRIP = {"protocolVersion", "reqSeqNo", "token"}

# rsp protocolIds that are safe to replay: pure display / list / season-info
# polls. Explicit (not a heuristic) so nothing stateful sneaks in. Real handlers
# always take priority, so listing a handled id here is harmless. Extend as you
# confirm a screen is read-only.
REPLAY_ALLOW: set[int] = {
    103, 108, 109,                      # appActivation, tyrantWorldMapFooter, popupNotice
    206, 211, 216,                      # getUserMeta, getUserInfo, getEnergyInfos
    215,                                # getLeadershipPointInfo (bare field)
    306, 308, 310, 312, 314,            # daily-reset / training / element-proof dungeon data
    354,                                # getDeletedUserGiftHistory (req=534, rsp=354)
    553, 557, 590, 594,                 # mysteryShopList, shopDisplayTabList, latestGachaItems, subscriptionInfo
    601, 603, 607, 608, 611, 614, 615, 619,  # daily-bonus / attendance / monthly / character-contract
    630,                                # userTreasury
    701, 704,                           # arenaLeagueInfo, arenaTopRank
    756, 775, 790, 924,                 # applyClanList, clanEventBuff, clanUpdate, clanAttendanceLobbyInfo
    858, 863,                           # timeControlItemData
    870,                                # setChattingChannelType
    901, 904,                           # festival, timeEventInfo
    1101, 1151, 1217, 1601, 1751,       # partyDungeon, seaBattle, auction, clanPartyDungeon, sideStory lobby
    1254,                               # getSummonTabList (banner list — display)
    1900, 1902, 1908, 1912, 1914,       # ranking league/info/season
    2000, 2050, 2250, 2350, 2401,       # worldRaid info, premiumEvent, trackingSummon lobby, voiceRoom, warfare
    1003, 1051, 1301, 1402, 1651, 1805, # freedomSquare, archiveRumor, tyrantWar history, invite, +2 lobby pushes
    2150, 2300, 2999, 3003, 3008, 3010, 3051,  # memorial, eastBridge chapter, freedomSquare footer, dailyLife info, bday
    420, 1700, 1800, 1802, 1803,        # high-frequency lobby info pushes (rspName not Rsp-suffixed)
}

_index: dict[int, dict] = {}


def _load_index() -> None:
    if _index:
        return
    if not _TRAFFIC.is_dir():
        print(f"[captures] traffic dir not found: {_TRAFFIC} (replay disabled)")
        return
    best_size: dict[int, int] = {}
    scanned = 0
    for p in _TRAFFIC.rglob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not (isinstance(d, dict) and isinstance(d.get("responses"), list)):
            continue
        scanned += 1
        for r in d["responses"]:
            if not isinstance(r, dict):
                continue
            pid = r.get("protocolId")
            if not isinstance(pid, int):
                continue
            stripped = {k: v for k, v in r.items() if k not in _STRIP}
            size = len(json.dumps(stripped))
            # keep the most complete capture per protocolId
            if size > best_size.get(pid, -1):
                best_size[pid] = size
                _index[pid] = stripped
    print(f"[captures] indexed {len(_index)} protocolIds from {scanned} envelopes "
          f"({len(REPLAY_ALLOW & set(_index))} on the replay allowlist)")


def get_replayable(rsp_protocol_id: int | None) -> dict | None:
    """Return the stored inner response for `rsp_protocol_id` if it is on the
    allowlist and a capture exists; else None."""
    if rsp_protocol_id is None or rsp_protocol_id not in REPLAY_ALLOW:
        return None
    return _index.get(rsp_protocol_id)


# Build the index at import so the first request doesn't pay the scan cost.
_load_index()
