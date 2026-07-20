from .. import store
from ..dispatch import handler


@handler("setChattingChannelTypeReq")
def handle_set_chatting_channel_type(req: dict):
    # Client persists channel preference locally; empty ack is enough.
    return {"protocolId": 870, "setChattingChannelTypeRsp": {}}


@handler("sendChatReq")
def handle_send_chat(req: dict):
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 851, "result": "ErrorPacketTokenInvalid"}

    inner = req.get("sendChatReq", {})
    message = inner.get("message", "")

    if user.get("clan_id") and message:
        store.add_clan_chat(user["clan_id"], user["user_id"], message)

    return {
        "protocolId": 851,
        "sendChatRsp": {}
    }


@handler("chatMemberListReq")
def handle_chat_member_list(req: dict):
    # RspChatMemberList { repeated MsgChattingRoomMember chatting_room_member_list = 1; }
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 853, "result": "ErrorPacketTokenInvalid"}

    clan_id = user.get("clan_id")
    members = []
    if clan_id:
        clan = store.get_clan(clan_id)
        clan_name = clan["name"] if clan else ""
        for m in store.get_clan_members(clan_id):
            u = store.find_by_user_id(m["user_id"])
            if not u:
                continue
            members.append({
                "userProfile": {
                    "userId": u["user_id"],
                    "name": u["name"],
                    "lev": 1,
                    "userMaster": {
                        "gender": "MGT_Female",
                        "skin": "MST_Skin1",
                        "hair": "MHT_Hair1",
                        "hairColor": "MHCT_Color1"
                    },
                    "profileIconUid": 4272483192
                },
                "clanName": clan_name,
                "isGm": m["member_grade"] == "CMG_Master",
                "isBeginner": False
            })

    return {
        "protocolId": 853,
        "chatMemberListRsp": {
            "chattingRoomMemberList": members
        }
    }


@handler("chatMessageListReq")
def handle_chat_message_list(req: dict):
    # RspChatMessageList { string room_id; int64 minTimeStamp; repeated MsgChatMessage chat_message_list; }
    # MsgChatMessage { msg_type, room_id, user_id, name, message_(->"message"), message_meta, timestamp, lang_code }
    access_token = req.get("token", "")
    user = store.find_by_access_token(access_token)
    if not user:
        return {"protocolId": 854, "result": "ErrorPacketTokenInvalid"}

    inner = req.get("chatMessageListReq") or {}
    room_id = inner.get("roomId", "")

    clan_id = user.get("clan_id")
    if not clan_id:
        return {
            "protocolId": 854,
            "chatMessageListRsp": {
                "roomId": room_id,
                "chatMessageList": []
            }
        }

    # get_clan_chat automatically deletes messages older than 48 hours;
    # returns newest-first (ORDER BY timestamp DESC) — reverse for chronological order.
    db_messages = list(reversed(store.get_clan_chat(clan_id)))

    messages = []
    for m in db_messages:
        sender = store.find_by_user_id(m["user_id"])
        if sender:
            messages.append({
                "msgType": "normal",
                "roomId": room_id,
                "userId": sender["user_id"],
                "name": sender["name"],
                "message": m["message"],
                "messageMeta": "",
                "timestamp": str(m["timestamp"]),
                "langCode": ""
            })

    return {
        "protocolId": 854,
        "chatMessageListRsp": {
            "roomId": room_id,
            "minTimeStamp": str(db_messages[0]["timestamp"]) if db_messages else "0",
            "chatMessageList": messages
        }
    }
