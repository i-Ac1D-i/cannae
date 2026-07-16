"""Small generated handlers that must NOT be replayed (they depend on the
current instant or trivial live state)."""
import time

from .. import store
from ..dispatch import handler


# Live serverTimeRsp always carries now = utcNow + 9h (KST wall clock) and
# timeGap = the player's timezone offset in seconds (e.g. -14400 for EST,
# +7200 for CEST). Our previous shape (now == utcNow, timeGap 0) left the
# client with a broken ServerNow / ticket.currentTime (seen as "-14374"),
# which makes every openDate/closeDate check fail — including Summon tab
# filtering after a correct 858 catalog arrives.
_KST_OFFSET_SEC = 9 * 3600


@handler("serverTimeReq")
def handle_server_time(req: dict):
    # RspServerTime { int64 now; int64 utc_now; int32 time_gap }. Replaying a
    # captured timestamp would hand the client a time months in the past and
    # skew every countdown — so this is generated, not replayed.
    utc = int(time.time())
    ticket = req.get("ticket") or {}
    try:
        time_gap = int(ticket.get("timezone") if ticket.get("timezone") is not None else -14400)
    except (TypeError, ValueError):
        time_gap = -14400
    return {
        "protocolId": 102,
        "serverTimeRsp": {
            "now": str(utc + _KST_OFFSET_SEC),
            "utcNow": str(utc),
            "timeGap": time_gap,
        },
    }


@handler("getEnergyInfosReq")
def handle_get_energy_infos(req: dict):
    return {
        "protocolId": 216,
        "getEnergyInfosRsp": {
            "energyInfos": [
                {"contentsType": "CT_DailyLife", "count": "12", "nextChargeTimestamp": 0},
                {"contentsType": "CT_Warfare", "count": "4", "nextChargeTimestamp": 0},
            ]
        },
    }


@handler("appActivationReq")
def handle_app_activation(req: dict):
    # Live always piggybacks serverTimeRsp (102) + getUserMetaRsp (206) on
    # appActivation (see astridtraffic/mysticshop/RESPONSE_Haiko_26). A lone
    # empty 103 leaves TimeHelper.ServerLastNow unset → ticket.currentTime
    # stays a broken negative (~-14368) and every openDate/closeDate check
    # (including Summon tabs) filters the full catalog out.
    return [
        {"protocolId": 103, "appActivationRsp": {}},
        handle_server_time(req),
        {"protocolId": 206, "getUserMetaRsp": {"userMetas": []}},
    ]


@handler("getLeadershipPointInfo")
def handle_get_leadership_point_info(req: dict):
    # Bare oneof field (no *Req suffix). Wire field name is getLeadershipPointInfo
    # for both req and rsp (proto tag 215).
    user = store.find_by_access_token(req.get("token", ""))
    fame = int(user["fame"]) if user else 0
    stage_clears = len(store.list_story_clears_by_user(user["user_id"])) if user else 0
    return {
        "protocolId": 215,
        "getLeadershipPointInfo": {
            "totalCombatPower": 0,
            "stageClearCount": stage_clears,
            "userTotalFame": fame,
            "seasonIdx": 0,
        },
    }
