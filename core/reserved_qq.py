#!/usr/bin/env python3
"""登录端(普通QQ/OneBot)预留能力执行映射: 官方Bot无接口的
戳一戳/音乐卡/合并转发/改名片头衔/原生语音条/私聊发牌, 以及
真禁言/踢人/删消息, 在登录端按 OneBot v11(go-cqhttp/NapCat)动作执行。
开关默认关在 batch3_platform.reserved_caps / group_admin; 本模块只做
action -> OneBot 动作翻译, 不自行启用。"""
def _mid(m):
    if isinstance(m, dict):
        return str(m.get("raw_id") or m.get("id") or m.get("qq") or "")
    return str(m or "")
def onebot_actions(cap, arg="", mentions=None, group_id="", self_id=""):
    arg=(arg or "").strip(); ms=[_mid(m) for m in (mentions or []) if _mid(m)]
    gid=group_id
    if cap=="poke":
        t=ms[0] if ms else arg
        return [{"action":"group_poke" if gid else "friend_poke","params":{"group_id":gid,"user_id":t}}] if t else []
    if cap=="music_card":
        seg={"type":"music","data":{"type":"qq","id":arg}} if arg.isdigit() else {"type":"music","data":{"type":"custom","url":arg,"title":arg}}
        return [{"action":"send_group_msg","params":{"group_id":gid,"message":[seg]}}]
    if cap=="merge_forward":
        nodes=[{"type":"node","data":{"name":"锐喵","uin":str(self_id or "10000"),"content":arg or "合并转发"}}]
        return [{"action":"send_group_forward_msg","params":{"group_id":gid,"messages":nodes}}]
    if cap=="dm_deal":
        return [{"action":"send_private_msg","params":{"user_id":t,"message":arg or "你的牌"}} for t in ms]
    if cap=="group_card":
        t=ms[0] if ms else ""
        if arg.startswith("头衔:") or arg.startswith("头衔："):
            return [{"action":"set_group_special_title","params":{"group_id":gid,"user_id":t,"special_title":arg[3:].strip()}}]
        return [{"action":"set_group_card","params":{"group_id":gid,"user_id":t,"card":arg}}]
    if cap=="voice_msg":
        seg={"type":"record","data":{"file":arg}}
        return [{"action":"send_group_msg","params":{"group_id":gid,"message":[seg]}}]
    return []
def admin_onebot_actions(action, group_id=""):
    if not isinstance(action,dict): return []
    t=action.get("type"); uid=action.get("target_raw_id")
    if t in ("mute","unmute"):
        return [{"action":"set_group_ban","params":{"group_id":group_id,"user_id":uid,"duration":int(action.get("secs") or 0)}}]
    if t=="kick":
        return [{"action":"set_group_kick","params":{"group_id":group_id,"user_id":uid,"reject_add_request":False}}]
    if t in ("recall","delete_msg"):
        return [{"action":"delete_msg","params":{"message_id":action.get("msg_id")}}]
    if t=="mute_all":
        return [{"action":"set_group_whole_ban","params":{"group_id":group_id,"enable":bool(action.get("on"))}}]
    if t=="reserved_qq":
        return onebot_actions(action.get("cap"),action.get("arg"),action.get("mentions"),group_id or action.get("group_key"))
    return []
def collect(reply, group_id=""):
    out=[]
    for a in ([reply.get("action")] if reply.get("action") else [])+(reply.get("actions") or []):
        if isinstance(a,dict) and a.get("onebot_actions"): out+=a["onebot_actions"]
        else: out+=admin_onebot_actions(a,group_id)
    return out
if __name__=="__main__":
    for cap in ("poke","music_card","merge_forward","dm_deal","group_card","voice_msg"):
        print(cap, onebot_actions(cap,"123" if cap=="music_card" else "x",[{"raw_id":"2"}],"9"))
    print(admin_onebot_actions({"type":"mute","target_raw_id":"2","secs":60},"9"))
