BUILD_DEPLOY_TS = 1798423573
import secrets
import os
import time
import json
import asyncio
import datetime
import aiohttp
from aiohttp import web

PORT = int(os.environ.get("PORT", 10000))
GIST_ID = os.environ.get("GIST_ID", "").strip()
GIST_TOKEN = os.environ.get("GIST_TOKEN", "").strip()
TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()

DEFAULT_ADMINS = {
    "Harmony0611": {"pass": os.environ.get("ADMIN_PASS_1", ""), "role": "Создатель", "active": True, "bypass_until": 0},
    "GhostiPeeK": {"pass": os.environ.get("ADMIN_PASS_2", ""), "role": "Администратор", "active": True, "bypass_until": 0},
}
ADMINS = {
    "Harmony0611": {"pass": os.environ.get("ADMIN_PASS_1", ""), "role": "Создатель"},
    "GhostiPeeK": {"pass": os.environ.get("ADMIN_PASS_2", ""), "role": "Администратор"},
}

admin_last_seen = {}
ACTIVE_ROOMS = {}
GEO_CACHE = {}

STATE = {
    "devices": {}, "admins_db": json.loads(json.dumps(DEFAULT_ADMINS)),
    "events": [],
    "crashes": [],
    "rooms_history": [],
    "audit_log": [],
    "team_notes": {"motd": "", "motd_by": "", "maint": "", "maint_by": ""},
    "motd_history": [],
    "maint_history": [],
    "user_messages": {},
    "banned_ids": set(),
    "motd": {"text": "", "type": "info", "updated_at": 0, "author": ""},
    "config": {
        "flags": {"shaders": True, "rooms": True, "rpc": True, "bmclapi": True},
        "min_version": "1.2.0",
        "maintenance": {
            "enabled": False,
            "reason": "Плановые технические работы на сервере. Скоро вернёмся!",
            "eta": "15 минут"
        },
        "max_room_players": 8,
        "room_ttl_minutes": 180
    },
    "hourly_peaks": {str(h): 0 for h in range(24)}
}

def now_ts():
    return int(time.time())

SERVER_STARTED_AT = int(time.time())

def fmt_time(ts=None):
    dt = datetime.datetime.fromtimestamp(ts or now_ts(), tz=datetime.timezone(datetime.timedelta(hours=3)))
    return dt.strftime("%d.%m %H:%M:%S")

def add_event(kind, text, dev_id=""):
    STATE["events"].insert(0, {"ts": now_ts(), "time": fmt_time(), "kind": kind, "text": text, "dev_id": dev_id})
    STATE["events"] = STATE["events"][:150]

def add_audit(admin_user, action, details=""):
    STATE["audit_log"].insert(0, {"ts": now_ts(), "time": fmt_time(), "admin": admin_user, "action": action, "details": details})
    STATE["audit_log"] = STATE["audit_log"][:100]

async def send_tg(text):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        return
    url = f"https://telegram.org{TG_BOT_TOKEN}/sendMessage"
    try:
        async with aiohttp.ClientSession() as session:
            await session.post(url, json={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=5)
    except Exception:
        pass

async def gist_load():
    if not GIST_ID or not GIST_TOKEN:
        return
    url = "https://" + ".".join(["api", "github", "com"]) + f"/gists/{GIST_ID}"
    headers = {"Authorization": f"token {GIST_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    content = data.get("files", {}).get("harmony_state.json", {}).get("content", "")
                    if content:
                        loaded = json.loads(content)
                        for k in STATE:
                            if k in loaded:
                                if isinstance(STATE[k], dict) and isinstance(loaded[k], dict):
                                    STATE[k].update(loaded[k])
                                else:
                                    STATE[k] = loaded[k]
                        STATE["banned_ids"] = set(STATE.get("banned_ids") or [])
                        add_event("system", "База восстановлена из GitHub Gist")
    except Exception as e:
        print("Gist load error:", e)

_save_task = None
async def _delayed_gist_save():
    await asyncio.sleep(5)
    if not GIST_ID or not GIST_TOKEN:
        return
    url = "https://" + ".".join(["api", "github", "com"]) + f"/gists/{GIST_ID}"
    headers = {"Authorization": f"token {GIST_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    safe_state = dict(STATE)
    safe_state["banned_ids"] = list(STATE.get("banned_ids") or [])
    payload = {"files": {"harmony_state.json": {"content": json.dumps(safe_state, ensure_ascii=False)}}}
    try:
        async with aiohttp.ClientSession() as session:
            await session.patch(url, headers=headers, json=payload, timeout=10)
    except Exception as e:
        print("Gist save error:", e)

def trigger_gist_save():
    global _save_task
    if not GIST_ID or not GIST_TOKEN:
        return
    if _save_task and not _save_task.done():
        return
    _save_task = asyncio.create_task(_delayed_gist_save())

def get_client_ip(request):
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.remote or "0.0.0.0"

async def resolve_geo(ip, dev_id):
    ip = (ip or "").strip().split(":")[0]
    if not ip or ip in ("127.0.0.1", "0.0.0.0", "::1") or ip.startswith(("10.", "192.168.")):
        return
    if ip in GEO_CACHE:
        if dev_id in STATE["devices"]:
            STATE["devices"][dev_id]["geo"] = GEO_CACHE[ip]
        return
    S = chr(47)
    sources = [
        f"https:{S}{S}ipwho.is{S}{ip}",
        f"https:{S}{S}ipapi.co{S}{ip}{S}json{S}",
        f"https:{S}{S}ipinfo.io{S}{ip}{S}json",
    ]
    async with aiohttp.ClientSession(headers={"User-Agent": "HarmonyControl/1.3"}) as session:
        for url in sources:
            try:
                async with session.get(url, timeout=6) as r:
                    if r.status == 200:
                        d = await r.json(content_type=None)
                        if d.get("success") is False or d.get("error"):
                            continue
                        country = d.get("country_name") or d.get("country") or "Неизвестно"
                        code = (d.get("country_code") or d.get("country") or "UN")[:2].upper()
                        city = d.get("city") or ""
                        if code and code != "UN":
                            geo = {"country": country, "code": code, "city": city}
                            GEO_CACHE[ip] = geo
                            if dev_id in STATE["devices"]:
                                STATE["devices"][dev_id]["geo"] = geo
                            return
            except Exception:
                continue

async def health(request):
    return web.json_response({
        "status": "ok",
        "service": "Harmony Relay & Control API",
        "rooms": len(ACTIVE_ROOMS),
        "ts": now_ts()
    })

async def stats_redirect(request):
    raise web.HTTPFound("https://harmony-launcher.ru")

async def get_config(request):
    dev_id = request.query.get("id", "").strip()
    raw_msg = STATE["user_messages"].get(dev_id, "") if dev_id else ""
    if isinstance(raw_msg, dict):
        pm_obj = raw_msg
    elif raw_msg:
        pm_obj = {"text": str(raw_msg), "author": "Администрация", "ts": 0}
    else:
        pm_obj = None
    is_banned = (dev_id in STATE["banned_ids"]) if dev_id else False
    ban_detail = STATE.setdefault("bans_info", {}).get(dev_id, {"reason": "Нарушение правил проекта", "author": "Администратор", "ts": 0}) if is_banned else None
    return web.json_response({
        "ok": True,
        "config": STATE["config"],
        "motd": STATE["motd"],
        "banned": is_banned,
        "ban_info": ban_detail,
        "personal_message": pm_obj["text"] if pm_obj else "",
        "personal_msg_obj": pm_obj
    })

async def ping_install(request):
    dev_id = request.query.get("id", "").strip()
    if not dev_id:
        return web.json_response({"ok": False, "error": "missing id"}, status=400)

    ver = request.query.get("v", "unknown").strip()
    nick = request.query.get("nick", "").strip()[:32]
    act = request.query.get("act", "").strip()[:64]
    mc_ver = request.query.get("mc", "").strip()[:32]
    loader = request.query.get("loader", "").strip()[:32]
    ip = get_client_ip(request)
    ts = now_ts()

    is_new = dev_id not in STATE["devices"]
    dev = STATE["devices"].setdefault(dev_id, {
        "id": dev_id,
        "first_seen": ts,
        "last_seen": ts,
        "runs": 0,
        "version": ver,
        "nick": nick,
        "act": act,
        "mc_ver": mc_ver,
        "loader": loader,
        "ip": ip,
        "note": "",
        "geo": {"country": "Определяется...", "code": "UN", "city": ""},
        "session_start": ts,
        "total_online_sec": 0
    })

    if ts - dev.get("last_seen", 0) > 120:
        dev["runs"] = dev.get("runs", 0) + 1
        dev["session_start"] = ts
        if not is_new:
            add_event("run", f"Запуск лаунчера ({nick or dev_id[:8]}) v{ver}", dev_id)
    else:
        delta = max(0, min(60, ts - dev.get("last_seen", ts)))
        dev["total_online_sec"] = dev.get("total_online_sec", 0) + delta

    dev["last_seen"] = ts
    dev["version"] = ver or dev.get("version", "unknown")
    dev["ip"] = ip
    if nick:
        dev["nick"] = nick
    if act:
        dev["act"] = act
    if mc_ver:
        dev["mc_ver"] = mc_ver
    if loader:
        dev["loader"] = loader

    if is_new:
        dev["runs"] = 1
        add_event("new_user", f"Новая установка: {nick or dev_id[:10]} (v{ver})", dev_id)
        asyncio.create_task(send_tg(f"🟢 <b>Новый игрок в Harmony!</b>\nID: <code>{dev_id}</code>\nНик: {nick or '—'}\nВерсия: v{ver}"))

    if dev.get("geo", {}).get("code") == "UN":
        asyncio.create_task(resolve_geo(ip, dev_id))

    online_count = sum(1 for d in STATE["devices"].values() if ts - d.get("last_seen", 0) < 90)
    hour_key = str(datetime.datetime.fromtimestamp(ts, tz=datetime.timezone(datetime.timedelta(hours=3))).hour)
    if online_count > STATE["hourly_peaks"].get(hour_key, 0):
        STATE["hourly_peaks"][hour_key] = online_count

    trigger_gist_save()
    raw_pm = STATE["user_messages"].get(dev_id, "")
    pm_obj = raw_pm if isinstance(raw_pm, dict) else ({"text": str(raw_pm), "author": "Администрация", "ts": 0} if raw_pm else None)
    is_ban = dev_id in STATE["banned_ids"]
    ban_inf = STATE.setdefault("bans_info", {}).get(dev_id, {"reason": "Нарушение правил проекта", "author": "Администратор", "ts": 0}) if is_ban else None
    return web.json_response({
        "ok": True,
        "motd": STATE["motd"],
        "config": STATE["config"],
        "banned": is_ban,
        "ban_info": ban_inf,
        "personal_message": pm_obj["text"] if pm_obj else "",
        "personal_msg_obj": pm_obj
    })

def classify_crash(log_text):
    low = log_text.lower()
    if "actual version: '[missing]'" in low or "mod id: 'minecraft'" in low:
        return "Minecraft [MISSING] (недокачан NeoForge/Forge)"
    if "outofmemoryerror" in low or "java heap space" in low:
        return "OutOfMemoryError (нехватка ОЗУ)"
    if "unsupportedclassversionerror" in low:
        return "Неверная версия Java (ClassVersion)"
    if "modresolutionexception" in low or "missing or unsupported mandatory dependencies" in low:
        return "Конфликт или нехватка зависимостей модов"
    if "opengl" in low or "glfw error" in low or "pixel format" in low:
        return "Ошибка видеодрайвера / OpenGL"
    if "ssl" in low or "connection timed out" in low or "connecttimeout" in low:
        return "Сетевой таймаут / блокировка зеркала"
    return "Прочая ошибка запуска (exit 1)"

async def report_crash(request):
    if is_rate_limited('crash_' + get_client_ip(request), 10, 60):
        return web.json_response({'ok': False, 'error': 'Rate limit'}, status=429)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)

    dev_id = str(data.get("id", "unknown"))[:64]
    nick = str(data.get("nick", ""))[:32]
    ver = str(data.get("v", ""))[:24]
    mc_ver = str(data.get("mc", ""))[:32]
    loader = str(data.get("loader", ""))[:32]
    log_tail = str(data.get("log", ""))[-4000:]
    reason = classify_crash(log_tail)

    crash_entry = {
        "id": f"CR-{now_ts()}-{dev_id[:4]}",
        "ts": now_ts(),
        "time": fmt_time(),
        "dev_id": dev_id,
        "nick": nick,
        "version": ver,
        "mc_ver": mc_ver,
        "loader": loader,
        "reason": reason,
        "log": log_tail
    }
    STATE["crashes"].insert(0, crash_entry)
    STATE["crashes"] = STATE["crashes"][:100]
    add_event("crash", f"Сбой у {nick or dev_id[:8]}: {reason}", dev_id)
    asyncio.create_task(send_tg(f"🔴 <b>Краш-репорт Harmony</b>\nИгрок: {nick or dev_id[:10]}\nПричина: <b>{reason}</b>\nСборка: {mc_ver} ({loader})"))
    trigger_gist_save()
    return web.json_response({"ok": True, "crash_id": crash_entry["id"], "reason": reason})
async def player_action(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Bad JSON"}, status=400)
    act = str(data.get("action", "")).strip()
    dev_id = str(data.get("id", "")).strip()[:32]
    nick = str(data.get("nick", "")).strip()[:32]
    text = str(data.get("text", "")).strip()[:500]
    if not dev_id or not text:
        return web.json_response({"ok": False, "error": "Empty fields"}, status=400)
    ts = now_ts()
    if act == "appeal":
        for ap in STATE.setdefault("appeals", []):
            if ap["id"] == dev_id and ap["status"] == "pending":
                ap["text"] = text
                ap["ts"] = ts
                add_event("appeal", f"Обновлена апелляция от {nick or dev_id[:10]}: {text[:45]}", dev_id)
                trigger_gist_save()
                return web.json_response({"ok": True, "updated": True})
        b_info = STATE.setdefault("bans_info", {}).get(dev_id, {})
        STATE.setdefault("appeals", []).insert(0, {
            "id": dev_id,
            "nick": nick or STATE["devices"].get(dev_id, {}).get("nick", ""),
            "text": text,
            "ban_reason": b_info.get("reason", ""),
            "banned_by": b_info.get("author", ""),
            "ts": ts,
            "status": "pending"
        })
        del STATE.setdefault("appeals", [])[100:]
        add_event("appeal", f"Апелляция от {nick or dev_id[:10]}: {text[:45]}", dev_id)
        trigger_gist_save()
        return web.json_response({"ok": True})
    elif act == "reply_pm":
        STATE.setdefault("user_replies", []).insert(0, {
            "id": dev_id,
            "nick": nick or STATE["devices"].get(dev_id, {}).get("nick", ""),
            "text": text,
            "ts": ts
        })
        del STATE.setdefault("user_replies", [])[100:]
        add_event("reply", f"Ответ игрока {nick or dev_id[:10]}: {text[:45]}", dev_id)
        return web.json_response({"ok": True})
    return web.json_response({"ok": False, "error": "Unknown action"}, status=400)

LOGIN_ATTEMPTS = {}
ADMIN_TOKENS = {}
API_RATE = {}

SESSIONS = {}
RATE_BUCKETS = {}

def is_rate_limited(key, limit, window):
    ts = now_ts()
    arr = [t for t in RATE_BUCKETS.get(key, []) if ts - t < window]
    if len(arr) >= limit:
        RATE_BUCKETS[key] = arr
        return True
    arr.append(ts)
    RATE_BUCKETS[key] = arr
    return False

def get_admins_db():
    db = {
        "Harmony0611": {"pass": os.environ.get("ADMIN_PASS_1", ""), "role": "Создатель"},
        "GhostiPeeK": {"pass": os.environ.get("ADMIN_PASS_2", ""), "role": "Администратор"},
    }
    if isinstance(STATE.get("admins"), dict):
        db.update(STATE["admins"])
    return db

def check_admin(request):
    tok = (request.headers.get("X-Admin-Token") or "").strip()
    if tok and tok in SESSIONS:
        sess = SESSIONS[tok]
        if now_ts() < sess.get("exp", 0):
            return sess["user"]
        SESSIONS.pop(tok, None)
    u = (request.headers.get("X-Admin-User") or "").strip()
    pw = (request.headers.get("X-Admin-Pass") or "").strip()
    db = get_admins_db()
    if u in db and db[u].get("pass") == pw:
        return u
    return None

async def login_api(request):
    ip = get_client_ip(request)
    ts = now_ts()
    att = LOGIN_ATTEMPTS.get(ip, {"count": 0, "until": 0})
    if ts < att.get("until", 0):
        left = int((att["until"] - ts) / 60) + 1
        return web.json_response({"ok": False, "error": f"Слишком много попыток. Подожди {left} мин."}, status=429)

    u = check_admin(request)
    if not u:
        att["count"] = att.get("count", 0) + 1
        if att["count"] >= 5:
            att["until"] = ts + 900
            add_event("security", f"Блокировка подбора пароля с IP {ip}")
            asyncio.create_task(send_tg(f"🚨 <b>Попытка взлома админки!</b>\nIP: <code>{ip}</code> заблокирован на 15 мин."))
        LOGIN_ATTEMPTS[ip] = att
        return web.json_response({"ok": False, "error": "Неверный логин или пароль"}, status=401)

    LOGIN_ATTEMPTS.pop(ip, None)
    token = secrets.token_urlsafe(32)
    SESSIONS[token] = {"user": u, "exp": ts + 43200}
    add_audit(u, "Вход в админ-панель", f"IP: {ip}")
    return web.json_response({"ok": True, "user": u, "role": get_admins_db()[u]["role"], "token": token})

async def stats_json(request):
    u = check_admin(request)
    if not u:
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)

    ts = now_ts()
    devices = STATE["devices"]
    online_now = sum(1 for d in devices.values() if ts - d.get("last_seen", 0) < 90)
    active_24h = sum(1 for d in devices.values() if ts - d.get("last_seen", 0) < 86400)
    retained_d1 = sum(1 for d in devices.values() if (d.get("last_seen", 0) - d.get("first_seen", 0)) >= 86400)
    total_runs = sum(d.get("runs", 1) for d in devices.values())

    sessions = [d.get("total_online_sec", 0) / max(1, d.get("runs", 1)) for d in devices.values() if d.get("total_online_sec", 0) > 0]
    avg_session_min = round((sum(sessions) / len(sessions)) / 60, 1) if sessions else 0

    mc_stats, loader_stats, crash_groups = {}, {}, {}
    for d in devices.values():
        mv = d.get("mc_ver") or "Не указана"
        ld = d.get("loader") or "Vanilla/Не указан"
        mc_stats[mv] = mc_stats.get(mv, 0) + 1
        loader_stats[ld] = loader_stats.get(ld, 0) + 1

    for c in STATE["crashes"]:
        r = c.get("reason", "Неизвестно")
        crash_groups[r] = crash_groups.get(r, 0) + 1

    rooms_list = [{
        "code": code,
        "host_id": r.get("host_id", ""),
        "players": 1 + len(r.get("guests", {})),
        "created_at": r.get("created_at", ts),
        "uptime_sec": ts - r.get("created_at", ts)
    } for code, r in list(ACTIVE_ROOMS.items())]

    admins_list = [{
        "user": name,
        "role": info.get("role", "Администратор"),
        "online": (ts - admin_last_seen.get(name, 0)) < 35,
        "active": info.get("active", True),
        "bypass_active": ts < info.get("bypass_until", 0)
    } for name, info in get_admins_db().items()]

    recent_history = [h for h in STATE["rooms_history"] if ts - h.get("closed_at", ts) < 86400]

    return web.json_response({
        "ok": True,
        "total_unique_users": len(devices),
        "online_now": online_now,
        "active_last_24h": active_24h,
        "retained_d1": retained_d1,
        "avg_session_min": avg_session_min,
        "active_rooms_count": len(rooms_list),
        "total_runs": total_runs,
        "devices": devices,
        "banned_ids": list(STATE.get("banned_ids") or []),
        "bans_info": STATE.setdefault("bans_info", {}),
        "appeals": STATE.setdefault("appeals", [])[:50],
        "user_replies": STATE.setdefault("user_replies", [])[:50],
        "user_messages": STATE["user_messages"],
        "active_rooms": rooms_list,
        "rooms_history": recent_history,
        "events": STATE["events"],
        "crashes": STATE["crashes"],
        "crash_groups": crash_groups,
        "mc_stats": mc_stats,
        "loader_stats": loader_stats,
        "hourly_peaks": STATE["hourly_peaks"],
        "motd": STATE["motd"],
        "config": STATE["config"],
        "admins": admins_list,
        "audit_log": STATE["audit_log"],
        "gist_enabled": bool(GIST_ID and GIST_TOKEN),
        "tg_enabled": bool(TG_BOT_TOKEN and TG_CHAT_ID),
        "uptime_sec": max(0, int(time.time()) - SERVER_STARTED_AT),
        "team_notes": STATE.setdefault("team_notes", {}),
        "motd_history": STATE.setdefault("motd_history", [])[:20],
        "maint_history": STATE.setdefault("maint_history", [])[:20]
    })

async def motd_json(request):
    return web.json_response(STATE["motd"])
async def admin_action(request):
    u = check_admin(request)
    if not u:
        return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Bad JSON"}, status=400)

    action = data.get("action", "")
    if action == "set_note":
        dev_id = data.get("id", "")
        note = str(data.get("note", ""))[:120]
        if dev_id in STATE["devices"]:
            STATE["devices"][dev_id]["note"] = note
            add_audit(u, "Изменил заметку", f"{dev_id[:10]} -> {note}")

    elif action == "set_motd":
        text = str(data.get("text", "")).strip()[:300]
        mtype = str(data.get("type", "info")).strip()
        STATE["motd"] = {"text": text, "type": mtype, "updated_at": now_ts(), "author": u}
        STATE.setdefault("motd_history", []).insert(0, {
            "time": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).strftime("%d.%m %H:%M"),
            "author": u,
            "type": mtype,
            "text": text
        })
        del STATE["motd_history"][30:]
        add_audit(u, "Обновил объявление (MotD)", text or "(скрыто)")
        add_event("motd", f"Объявление ({u}): {text[:45] or 'скрыто'}")
        trigger_gist_save()

    
        text = str(data.get("text", "")).strip()[:300]
        mtype = data.get("type", "info")
        STATE["motd"] = {"text": text, "type": mtype, "updated_at": now_ts(), "author": u}
        add_event("motd", f"Объявление ({u}): {text or 'снято'}")
        add_audit(u, "Обновил MotD", text or "Очищено")

    elif action == "set_config":
        cfg = data.get("config", {})
        if "flags" in cfg and isinstance(cfg["flags"], dict):
            STATE["config"]["flags"].update(cfg["flags"])
        if "min_version" in cfg:
            STATE["config"]["min_version"] = str(cfg["min_version"]).strip()[:20]
        if "maintenance" in cfg and isinstance(cfg["maintenance"], dict):
            STATE["config"]["maintenance"].update(cfg["maintenance"])
            _mc = STATE["config"]["maintenance"]
            STATE.setdefault("maint_history", []).insert(0, {
                "time": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).strftime("%d.%m %H:%M"),
                "author": u,
                "enabled": bool(_mc.get("enabled")),
                "reason": _mc.get("reason", ""),
                "eta": _mc.get("eta", "")
            })
            del STATE["maint_history"][30:]
            trigger_gist_save()
        if "max_room_players" in cfg:
            STATE["config"]["max_room_players"] = max(2, min(50, int(cfg["max_room_players"])))
        if "room_ttl_minutes" in cfg:
            STATE["config"]["room_ttl_minutes"] = max(10, min(1440, int(cfg["room_ttl_minutes"])))
        add_event("config", f"Конфиг обновлён ({u})")
        add_audit(u, "Изменил Remote Config", json.dumps(STATE["config"]["flags"]))

    elif action == "save_team_note":
        scope = str(data.get("scope", "")).strip()
        note = str(data.get("note", "")).strip()[:600]
        tn = STATE.setdefault("team_notes", {"motd": "", "motd_by": "", "maint": "", "maint_by": ""})
        if scope in ("motd", "maint"):
            tn[scope] = note
            tn[f"{scope}_by"] = f"{u} · {datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=3))).strftime('%d.%m %H:%M')}"
            add_audit(u, f"Обновил командную заметку ({scope})", note[:60] or "(очищено)")
            trigger_gist_save()

    elif action == "set_user_msg":
        dev_id = str(data.get("id", "")).strip()
        msg = str(data.get("message", "")).strip()[:500]
        if dev_id:
            if msg:
                STATE["user_messages"][dev_id] = {"text": msg, "author": u, "ts": now_ts()}
                add_audit(u, f"Отправил ЛС {dev_id}", msg[:60])
                add_event("msg", f"ЛС игроку {dev_id[:10]} ({u}): {msg[:45]}", dev_id)
            else:
                STATE["user_messages"].pop(dev_id, None)
                add_audit(u, "Удалил ЛС игрока", dev_id)
            trigger_gist_save()

    elif action == "ban_user":
        dev_id = str(data.get("id", "")).strip()
        reason = str(data.get("reason", "")).strip()[:250]
        if dev_id and reason:
            cur = STATE.get("banned_ids")
            if not isinstance(cur, set):
                STATE["banned_ids"] = set(cur or [])
            STATE["banned_ids"].add(dev_id)
            STATE.setdefault("bans_info", {})[dev_id] = {"reason": reason, "author": u, "ts": now_ts()}
            add_audit(u, f"Забанил {dev_id}", reason)
            add_event("ban", f"Блокировка {dev_id[:10]} ({u}): {reason}", dev_id)
            trigger_gist_save()

    
        dev_id = str(data.get("id", "")).strip()
        reason = str(data.get("reason", "")).strip()[:200] or "Нарушение правил проекта"
        if dev_id:
            STATE["banned_ids"].add(dev_id)
            STATE.setdefault("bans_info", {})[dev_id] = {"reason": reason, "author": u, "ts": now_ts()}
            add_audit(u, "Забанил ID", f"{dev_id[:10]}: {reason}")
            add_event("mod", f"Бан {dev_id[:10]} ({u}): {reason[:40]}", dev_id)

    elif action == "unban_user":
        dev_id = str(data.get("id", "")).strip()
        if dev_id:
            STATE["banned_ids"].discard(dev_id)
            STATE.setdefault("bans_info", {}).pop(dev_id, None)
            for ap in STATE.setdefault("appeals", []):
                if ap["id"] == dev_id and ap["status"] == "pending":
                    ap["status"] = "approved"
            add_audit(u, "Разбанил ID", dev_id)
            add_event("mod", f"Разбан {dev_id[:10]} ({u})", dev_id)

    elif action == "resolve_appeal":
        dev_id = str(data.get("id", "")).strip()
        decision = str(data.get("decision", "rejected")).strip()
        comment = str(data.get("comment", "")).strip()[:300]
        for ap in STATE.setdefault("appeals", []):
            if ap["id"] == dev_id and ap["status"] == "pending":
                ap["status"] = decision
                ap["resolved_by"] = u
                if comment:
                    ap["comment"] = comment
        if decision == "approved" and dev_id:
            STATE["banned_ids"].discard(dev_id)
            STATE.setdefault("bans_info", {}).pop(dev_id, None)
            if comment:
                STATE["user_messages"][dev_id] = {"text": f"Апелляция одобрена: {comment}", "author": u, "ts": now_ts()}
            add_audit(u, "Одобрил апелляцию и разбанил", f"{dev_id} {comment}".strip())
            add_event("appeal", f"Апелляция {dev_id[:10]} одобрена ({u})", dev_id)
        else:
            if dev_id in STATE.setdefault("bans_info", {}):
                STATE["bans_info"][dev_id]["appeal_reply"] = comment or "Отклонено администрацией"
                STATE["bans_info"][dev_id]["appeal_by"] = u
            add_audit(u, "Отклонил апелляцию", f"{dev_id}: {comment}".strip())
            add_event("appeal", f"Апелляция {dev_id[:10]} отклонена ({u})", dev_id)
        trigger_gist_save()

    elif action == "del_reply":
        idx = int(data.get("idx", -1))
        reps = STATE.setdefault("user_replies", [])
        if 0 <= idx < len(reps):
            reps.pop(idx)
            trigger_gist_save()

    
        dev_id = str(data.get("id", "")).strip()
        decision = str(data.get("decision", "rejected")).strip()
        for ap in STATE.setdefault("appeals", []):
            if ap["id"] == dev_id and ap["status"] == "pending":
                ap["status"] = decision
                ap["resolved_by"] = u
        if decision == "approved" and dev_id:
            STATE["banned_ids"].discard(dev_id)
            STATE.setdefault("bans_info", {}).pop(dev_id, None)
            add_audit(u, "Одобрил апелляцию и разбанил", dev_id)
            add_event("appeal", f"Апелляция {dev_id[:10]} одобрена ({u})", dev_id)
        else:
            add_audit(u, "Отклонил апелляцию", dev_id)

    elif action == "toggle_ban":
        dev_id = str(data.get("id", "")).strip()
        if dev_id:
            if dev_id in STATE["banned_ids"]:
                STATE["banned_ids"].remove(dev_id)
                add_audit(u, "Разблокировал ID", dev_id)
                add_event("mod", f"Разбан {dev_id[:10]} ({u})", dev_id)
            else:
                STATE["banned_ids"].append(dev_id)
                add_audit(u, "Заблокировал ID", dev_id)
                add_event("mod", f"Бан {dev_id[:10]} ({u})", dev_id)

    elif action == "send_user_msg":
        dev_id = str(data.get("id", "")).strip()
        msg = str(data.get("message", "")).strip()[:250]
        if dev_id:
            if msg:
                STATE["user_messages"][dev_id] = {"text": msg, "author": u, "ts": now_ts()} if msg else ""
                add_audit(u, "Личное пуш-сообщение", f"{dev_id[:10]}: {msg}")
            else:
                STATE["user_messages"].pop(dev_id, None)
                add_audit(u, "Удалил пуш-сообщение", dev_id[:10])

    elif action == "clear_crashes":
        STATE["crashes"] = []
        add_audit(u, "Очистил краш-логи")

    elif action == "clear_logs":
        if u != "Harmony0611":
            return web.json_response({"ok": False, "error": "Только Создатель"}, status=403)
        STATE["audit_log"] = []
        STATE["events"] = []
        add_audit(u, "Очистил журналы событий и аудита")

    elif action == "clear_tests":
        before = len(STATE["devices"])
        STATE["devices"] = {k: v for k, v in STATE["devices"].items() if not k.upper().startswith("TEST")}
        add_audit(u, "Удалил тестовые ID", f"Удалено: {before - len(STATE['devices'])}")

    elif action == "close_room":
        code = data.get("code", "")
        room = ACTIVE_ROOMS.pop(code, None)
        if room:
            if room.get("host_ws") and not room["host_ws"].closed:
                await room["host_ws"].close()
            for g_ws in list(room.get("guests", {}).values()):
                if not g_ws.closed:
                    await g_ws.close()
            add_audit(u, "Закрыл комнату", code)

    elif action == "manage_admin":
        if u != "Harmony0611":
            return web.json_response({"ok": False, "error": "Только Создатель может управлять командой"}, status=403)
        db = get_admins_db()
        sub = data.get("sub", "")
        target = str(data.get("target", "")).strip()
        if sub == "set_pass" and target in db:
            new_p = str(data.get("password", "")).strip()
            if len(new_p) >= 4:
                db[target]["pass"] = new_p
                for tk, sv in list(SESSIONS.items()):
                    if sv["user"] == target and target != u:
                        SESSIONS.pop(tk, None)
                add_audit(u, "Сменил пароль админу", target)
        elif sub == "bypass" and target in db:
            db[target]["bypass_until"] = now_ts() + 900
            db[target]["active"] = True
            add_audit(u, "Разрешил вход без пароля (15 мин)", target)
        elif sub == "toggle_active" and target in db and target != "Harmony0611":
            db[target]["active"] = not db[target].get("active", True)
            if not db[target]["active"]:
                for tk, sv in list(SESSIONS.items()):
                    if sv["user"] == target:
                        SESSIONS.pop(tk, None)
            add_audit(u, "Изменил доступ админа", f"{target} -> {db[target]['active']}")
        elif sub == "add_admin" and target and target not in db:
            new_p = str(data.get("password", "")).strip()
            role = str(data.get("role", "Администратор")).strip()[:24]
            if len(new_p) >= 4:
                db[target] = {"pass": new_p, "role": role or "Администратор", "active": True, "bypass_until": 0}
                add_audit(u, "Добавил нового админа", f"{target} ({role})")
        elif sub == "del_admin" and target in db and target != "Harmony0611":
            db.pop(target, None)
            add_audit(u, "Удалил админа", target)
    elif action == "import_json":
        imported = data.get("devices", {})
        if isinstance(imported, dict):
            STATE["devices"].update(imported)
            add_audit(u, "Импортировал базу JSON", f"Записей: {len(imported)}")

    trigger_gist_save()
    return web.json_response({"ok": True})
async def ws_host(request):
    code = request.match_info.get("code", "").upper()
    dev_id = request.query.get("id", "").strip()
    if not STATE["config"]["flags"].get("rooms", True) or (dev_id and dev_id in STATE["banned_ids"]):
        return web.Response(status=403, text="Forbidden")

    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    ACTIVE_ROOMS[code] = {"host_ws": ws, "host_id": dev_id, "guests": {}, "max_seen": 1, "created_at": now_ts()}
    add_event("room", f"Создана комната {code}", dev_id)
    asyncio.create_task(send_tg(f"🌐 <b>Создана комната {code}</b>\nХост: <code>{dev_id or 'неизвестен'}</code>"))

    try:
        async for msg in ws:
            if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                room = ACTIVE_ROOMS.get(code)
                if not room:
                    break
                for g_ws in list(room["guests"].values()):
                    if not g_ws.closed:
                        await (g_ws.send_str(msg.data) if msg.type == aiohttp.WSMsgType.TEXT else g_ws.send_bytes(msg.data))
    finally:
        room = ACTIVE_ROOMS.pop(code, None)
        if room:
            dur = now_ts() - room["created_at"]
            STATE["rooms_history"].insert(0, {
                "code": code, "host_id": room.get("host_id", ""), "max_players": room.get("max_seen", 1),
                "duration_sec": dur, "closed_at": now_ts(), "time": fmt_time()
            })
            STATE["rooms_history"] = STATE["rooms_history"][:100]
            for g_ws in list(room["guests"].values()):
                if not g_ws.closed:
                    await g_ws.close()
            add_event("room", f"Комната {code} закрыта ({dur}с)", dev_id)
            trigger_gist_save()
    return ws

async def ws_join(request):
    code = request.match_info.get("code", "").upper()
    dev_id = request.query.get("id", "").strip()
    if not STATE["config"]["flags"].get("rooms", True) or (dev_id and dev_id in STATE["banned_ids"]):
        return web.Response(status=403, text="Forbidden")
    room = ACTIVE_ROOMS.get(code)
    if not room:
        return web.Response(status=404, text="Room not found")
    if 1 + len(room["guests"]) >= STATE["config"].get("max_room_players", 8):
        return web.Response(status=429, text="Room is full")

    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    guest_key = f"{id(ws)}"
    room["guests"][guest_key] = ws
    room["max_seen"] = max(room["max_seen"], 1 + len(room["guests"]))
    add_event("room", f"Игрок вошёл в комнату {code}", dev_id)

    try:
        async for msg in ws:
            if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                host_ws = room.get("host_ws")
                if host_ws and not host_ws.closed:
                    await (host_ws.send_str(msg.data) if msg.type == aiohttp.WSMsgType.TEXT else host_ws.send_bytes(msg.data))
    finally:
        if code in ACTIVE_ROOMS:
            ACTIVE_ROOMS[code]["guests"].pop(guest_key, None)
    return ws

async def cleanup_loop():
    while True:
        await asyncio.sleep(60)
        ttl = STATE["config"].get("room_ttl_minutes", 180) * 60
        ts = now_ts()
        for code, room in list(ACTIVE_ROOMS.items()):
            if ts - room.get("created_at", ts) > ttl and room.get("host_ws") and not room["host_ws"].closed:
                await room["host_ws"].close()

async def on_startup(app):
    await gist_load()
    asyncio.create_task(cleanup_loop())

@web.middleware
async def cors_middleware(request, handler):
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as ex:
            resp = ex
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-User, X-Admin-Pass, X-Admin-Token"
    return resp

def create_app():
    app = web.Application(middlewares=[cors_middleware])
    app.on_startup.append(on_startup)
    app.router.add_get("/", health)
    app.router.add_get("/stats", stats_redirect)
    app.router.add_get("/config", get_config)
    app.router.add_get("/ping", ping_install)
    app.router.add_post("/crash", report_crash)
    app.router.add_post("/player/action", player_action)
    app.router.add_post("/api/login", login_api)
    app.router.add_get("/stats.json", stats_json)
    app.router.add_get("/motd.json", motd_json)
    app.router.add_post("/admin", admin_action)
    app.router.add_get("/host/{code}", ws_host)
    app.router.add_get("/join/{code}", ws_join)
    return app

if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=PORT)
