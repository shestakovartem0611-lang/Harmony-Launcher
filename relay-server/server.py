import asyncio, base64, datetime, os, time
import aiohttp
from aiohttp import web, WSMsgType

ADMINS = {
    "Harmony0611": {"pass": "Harmonyadmin", "role": "Создатель"},
    "GhostiPeeK": {"pass": "GhostiPeeK12", "role": "Администратор"},
}
hosts, room_created, room_guests, devices, ip_geo_cache = {}, {}, {}, {}, {}

async def resolve_geo(ip, dev_id):
    if not ip or ip.startswith(("127.", "10.", "192.168.")):
        return
    if ip in ip_geo_cache:
        if dev_id in devices:
            devices[dev_id]["geo"] = ip_geo_cache[ip]
        return
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(f"http://ip-api.com{ip}?fields=status,country,countryCode,city", timeout=5) as r:
                d = await r.json()
                if d.get("status") == "success":
                    cc = d.get("countryCode", "")
                    flag = "".join(chr(127397 + ord(c)) for c in cc.upper()) if len(cc) == 2 else "🌍"
                    label = f"{flag} {d.get('country', '')}, {d.get('city', '')}".strip(", ")
                    ip_geo_cache[ip] = label
                    if dev_id in devices:
                        devices[dev_id]["geo"] = label
    except Exception:
        pass

async def health(r):
    return web.Response(text=f"Harmony Relay OK | Rooms: {len(hosts)} | Installs: {len(devices)}")

async def ping_install(r):
    dev_id = r.query.get("id", "").strip()[:32]
    ver = r.query.get("v", "unknown").strip()[:16]
    ip = (r.headers.get("X-Forwarded-For", "").split(",")[0].strip() or r.remote or "")
    if dev_id:
        now = int(time.time())
        if dev_id not in devices:
            devices[dev_id] = {"first": now, "last": now, "v": ver, "runs": 1, "geo": "🌍 Определяется…", "note": ""}
        else:
            devices[dev_id]["last"] = now
            devices[dev_id]["v"] = ver
            devices[dev_id]["runs"] = devices[dev_id].get("runs", 0) + 1
        asyncio.create_task(resolve_geo(ip, dev_id))
    return web.json_response({"ok": True, "total": len(devices)})

def check_auth(r):
    u = r.headers.get("X-Admin-User", "")
    p = r.headers.get("X-Admin-Pass", "")
    info = ADMINS.get(u)
    return (u, info) if info and info["pass"] == p else (None, None)

async def login_api(r):
    data = await r.json()
    u = (data.get("user") or "").strip()
    p = (data.get("pass") or "").strip()
    info = ADMINS.get(u)
    if info and info["pass"] == p:
        return web.json_response({"ok": True, "user": u, "role": info["role"]})
    return web.json_response({"ok": False, "error": "Неверный логин или пароль"}, status=401)

async def stats_json(r):
    u, _ = check_auth(r)
    if not u:
        return web.json_response({"error": "unauthorized"}, status=401)
    now = int(time.time())
    today = sum(1 for d in devices.values() if now - d["last"] < 86400)
    total_runs = sum(d.get("runs", 1) for d in devices.values())
    days_new, days_act = {}, {}
    for d in devices.values():
        k1 = datetime.datetime.fromtimestamp(d["first"] + 10800).strftime("%d.%m")
        k2 = datetime.datetime.fromtimestamp(d["last"] + 10800).strftime("%d.%m")
        days_new[k1] = days_new.get(k1, 0) + 1
        days_act[k2] = days_act.get(k2, 0) + 1
    all_days = sorted(set(list(days_new.keys()) + list(days_act.keys())), key=lambda s: tuple(map(int, reversed(s.split(".")))))
    timeline = [{"day": d, "new": days_new.get(d, 0), "active": days_act.get(d, 0)} for d in all_days]
    active_rooms = [{"code": c, "guests": len(room_guests.get(c, {})), "uptime_sec": now - room_created.get(c, now)} for c, w in list(hosts.items()) if not w.closed]
    return web.json_response({
        "total_unique_users": len(devices),
        "active_last_24h": today,
        "active_rooms_count": len(active_rooms),
        "total_runs": total_runs,
        "timeline": timeline,
        "active_rooms": active_rooms,
        "devices": devices,
        "admins": [{"user": k, "role": v["role"]} for k, v in ADMINS.items()],
    })

async def admin_action(r):
    u, _ = check_auth(r)
    if not u:
        return web.json_response({"error": "unauthorized"}, status=401)
    data = await r.json()
    act = data.get("action")
    if act == "clear_tests":
        for k in [k for k in devices if k.upper().startswith("TEST")]:
            devices.pop(k, None)
    elif act == "close_room":
        code = (data.get("code") or "").upper()
        ws = hosts.pop(code, None)
        if ws and not ws.closed:
            await ws.close()
    elif act == "set_note":
        did = data.get("id", "")
        if did in devices:
            devices[did]["note"] = (data.get("note") or "")[:40]
    elif act == "import_json":
        imp = data.get("devices")
        if isinstance(imp, dict):
            devices.update(imp)
    return web.json_response({"ok": True})

async def ws_host(r):
    code = r.match_info['code'].upper()
    ws = web.WebSocketResponse(heartbeat=15)
    await ws.prepare(r)
    hosts[code] = ws
    room_created[code] = int(time.time())
    room_guests[code] = {}
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY and len(msg.data) >= 3:
                cid = int.from_bytes(msg.data[:2], 'big')
                kind = msg.data[2]
                gws = room_guests.get(code, {}).get(cid)
                if gws and not gws.closed:
                    if kind == 1: await gws.send_bytes(msg.data[3:])
                    elif kind == 2: await gws.close()
    finally:
        if hosts.get(code) is ws:
            hosts.pop(code, None)
            room_created.pop(code, None)
        for gws in list(room_guests.pop(code, {}).values()):
            if not gws.closed: await gws.close()
    return ws

async def ws_join(r):
    code = r.match_info['code'].upper()
    hws = hosts.get(code)
    if not hws or hws.closed: return web.Response(status=404, text='Room not found')
    ws = web.WebSocketResponse(heartbeat=15)
    await ws.prepare(r)
    cid = id(ws) & 0xFFFF
    await hws.send_bytes(cid.to_bytes(2, 'big') + b'\x00')
    room_guests[code][cid] = ws
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY and not hws.closed:
                await hws.send_bytes(cid.to_bytes(2, 'big') + b'\x01' + msg.data)
    finally:
        room_guests.get(code, {}).pop(cid, None)
        if not hws.closed: await hws.send_bytes(cid.to_bytes(2, 'big') + b'\x02')
    return ws
def build_ui():
    O, C = chr(60), chr(62)
    def t(tag, attrs="", inner=""):
        return f"{O}{tag}{' ' + attrs if attrs else ''}{C}{inner}{O}/{tag}{C}"
    def v(tag, attrs=""):
        return f"{O}{tag}{' ' + attrs if attrs else ''}{C}"

    css = (
        ":root{--bg:#060a10;--gl:rgba(15,23,36,.78);--gl2:rgba(21,32,50,.64);--b:rgba(255,255,255,.08);--bh:rgba(56,189,248,.38);--t:#eaf6f6;--m:#839bb0;--a:#38bdf8;--a2:#2dd4bf;--ok:#34d399;--d:#f87171}"
        "*{box-sizing:border-box;margin:0;padding:0}"
        "body{background:radial-gradient(circle at 10% 8%,rgba(56,189,248,.16),transparent 36%),radial-gradient(circle at 90% 90%,rgba(45,212,191,.12),transparent 40%),var(--bg);color:var(--t);font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Inter,Roboto,sans-serif;min-height:100vh;display:flex}"
        ".lock{position:fixed;inset:0;background:rgba(5,9,15,.94);backdrop-filter:blur(26px);z-index:99;display:grid;place-items:center;padding:16px}"
        ".lbox{width:100%;max-width:370px;background:var(--gl);border:1px solid var(--bh);border-radius:20px;padding:28px;text-align:center;box-shadow:0 24px 60px rgba(0,0,0,.65)}"
        ".lbox .star{margin:0 auto 14px;width:46px;height:46px;font-size:22px}"
        ".side{width:255px;background:rgba(10,16,26,.88);backdrop-filter:blur(22px);border-right:1px solid var(--b);padding:22px 14px;display:flex;flex-direction:column;gap:6px;flex-shrink:0}"
        ".brand{display:flex;align-items:center;gap:11px;padding:4px 10px 18px;border-bottom:1px solid var(--b);margin-bottom:10px}"
        ".star{width:36px;height:36px;border-radius:11px;background:linear-gradient(135deg,rgba(56,189,248,.28),rgba(45,212,191,.22));border:1px solid var(--bh);display:grid;place-items:center;color:#7dd3fc;font-size:18px;box-shadow:0 0 22px rgba(56,189,248,.22)}"
        ".brand h1{font-size:16px;font-weight:700}.brand small{display:block;font-size:11px;color:var(--m)}"
        ".nav{display:flex;align-items:center;gap:10px;width:100%;padding:11px 14px;border-radius:12px;border:1px solid transparent;background:transparent;color:var(--m);font-size:14px;font-weight:500;cursor:pointer;transition:.18s;text-align:left}"
        ".nav:hover{background:rgba(255,255,255,.04);color:var(--t)}.nav.active{background:linear-gradient(135deg,rgba(56,189,248,.18),rgba(45,212,191,.11));border-color:var(--bh);color:#fff}"
        ".nav span{width:18px;text-align:center;color:var(--a)}"
        ".foot{margin-top:auto;padding:13px 14px;border-radius:14px;background:var(--gl2);border:1px solid var(--b);font-size:12px;color:var(--m)}"
        ".dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--ok);margin-right:6px;box-shadow:0 0 8px var(--ok)}"
        ".main{flex:1;padding:28px 32px;max-width:1240px;overflow-y:auto}"
        ".top{display:flex;align-items:center;justify-content:space-between;margin-bottom:22px;gap:12px;flex-wrap:wrap}"
        ".top h2{font-size:22px;font-weight:700}.top p{font-size:13px;color:var(--m);margin-top:2px}"
        ".pill{padding:7px 14px;border-radius:999px;background:var(--gl);border:1px solid var(--b);font-size:12px;color:var(--m);display:inline-flex;align-items:center;gap:8px}"
        ".grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:20px}"
        ".grid2{display:grid;grid-template-columns:1.5fr 1fr;gap:14px;margin-bottom:20px}"
        ".card{background:var(--gl);backdrop-filter:blur(18px);border:1px solid var(--b);border-radius:16px;padding:18px 20px}"
        ".card small{display:block;font-size:11px;text-transform:uppercase;letter-spacing:.5px;color:var(--m);margin-bottom:8px}"
        ".card b{font-size:30px;font-weight:700;background:linear-gradient(135deg,#fff,#7dd3fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}"
        ".panel{background:var(--gl);backdrop-filter:blur(18px);border:1px solid var(--b);border-radius:16px;overflow:hidden;margin-bottom:18px}"
        ".phead{padding:15px 18px;border-bottom:1px solid var(--b);display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}"
        ".phead h3{font-size:15px;font-weight:600}"
        ".inp,select{background:rgba(7,12,20,.85);border:1px solid var(--b);color:var(--t);padding:9px 12px;border-radius:10px;font-size:13px;outline:none}"
        ".inp:focus,select:focus{border-color:var(--a)}"
        ".btn{background:linear-gradient(135deg,rgba(56,189,248,.24),rgba(45,212,191,.18));border:1px solid var(--bh);color:#e0f7ff;padding:8px 14px;border-radius:10px;font-size:13px;font-weight:500;cursor:pointer}"
        ".btn-d{background:rgba(248,113,113,.14);border-color:rgba(248,113,113,.35);color:#fecaca}"
        ".bars{display:flex;align-items:flex-end;gap:8px;height:135px;padding:18px 18px 10px;overflow-x:auto}"
        ".bcol{min-width:34px;flex:1;display:flex;flex-direction:column;align-items:center;gap:5px;height:100%;justify-content:flex-end}"
        ".bpair{display:flex;align-items:flex-end;gap:3px;width:100%;height:95px;justify-content:center}"
        ".b1{width:10px;min-height:4px;border-radius:5px 5px 2px 2px;background:var(--a)}.b2{width:10px;min-height:4px;border-radius:5px 5px 2px 2px;background:var(--a2)}"
        ".bcol span{font-size:10px;color:var(--m);white-space:nowrap}"
        ".vlist{padding:14px 18px;display:flex;flex-direction:column;gap:11px;max-height:175px;overflow-y:auto}"
        ".vrow{display:flex;align-items:center;justify-content:space-between;font-size:13px}"
        ".vtrack{height:6px;background:rgba(255,255,255,.06);border-radius:999px;overflow:hidden;margin-top:5px}.vfill{height:100%;background:linear-gradient(90deg,var(--a),var(--a2));border-radius:999px}"
        "table{width:100%;border-collapse:collapse;font-size:13px}th{text-align:left;padding:12px 16px;background:rgba(255,255,255,.02);color:var(--m);border-bottom:1px solid var(--b)}td{padding:11px 16px;border-bottom:1px solid rgba(255,255,255,.04)}"
        "code{background:rgba(56,189,248,.12);color:#7dd3fc;padding:3px 8px;border-radius:7px;font-family:Consolas,monospace}.badge{background:rgba(45,212,191,.14);color:#99f6e4;border:1px solid rgba(45,212,191,.28);padding:3px 9px;border-radius:999px;font-size:12px}"
        ".note{color:var(--a);cursor:pointer;border-bottom:1px dashed rgba(56,189,248,.4)}.tab{display:none}.tab.active{display:block}"
        ".srow{display:flex;align-items:center;justify-content:space-between;padding:15px 18px;border-bottom:1px solid rgba(255,255,255,.05);gap:16px}.srow p{font-size:12.5px;color:var(--m);margin-top:3px}"
        "@media(max-width:900px){body{flex-direction:column}.side{width:100%;flex-direction:row;overflow-x:auto}.grid,.grid2{grid-template-columns:1fr}}"
    )
js = (
        "var O=String.fromCharCode(60),C=String.fromCharCode(62);"
        "function el(tg,at,inH){return O+tg+(at?' '+at:'')+C+(inH||'')+O+'/'+tg+C}"
        "var cache={devices:{},active_rooms:[],timeline:[],admins:[]},tm=null;"
        "var auth={u:localStorage.getItem('hu')||'',p:localStorage.getItem('hp')||''};"
        "var titles={overview:'Обзор и аналитика установок',geo:'Страны и версии лаунчера',rooms:'Активные комнаты через мост Harmony',settings:'Настройки и администраторы'};"
        "function hdrs(){return {'Content-Type':'application/json','X-Admin-User':auth.u,'X-Admin-Pass':auth.p}}"
        "async function doLogin(){"
        "  var u=document.getElementById('lInp').value.trim(),p=document.getElementById('pInp').value.trim();"
        "  var r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:u,pass:p})});"
        "  var d=await r.json();"
        "  if(d.ok){auth={u:u,p:p};localStorage.setItem('hu',u);localStorage.setItem('hp',p);document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=u+' · '+d.role;fetchStats();setRef(10000)}"
        "  else{document.getElementById('lErr').textContent=d.error||'Ошибка входа'}"
        "}"
        "function logout(){localStorage.removeItem('hu');localStorage.removeItem('hp');location.reload()}"
        "function openTab(n,b){document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('active')});document.querySelectorAll('.nav').forEach(function(x){x.classList.remove('active')});document.getElementById('tab-'+n).classList.add('active');b.classList.add('active');document.getElementById('pageTitle').textContent=titles[n]}"
        "function fmt(ts){return ts?new Date(ts*1000).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}):'—'}"
        "function renderBars(){"
        "  var list=cache.timeline||[],box=document.getElementById('chartBars');"
        "  if(!list.length){box.innerHTML=el('div','style=\"color:var(--m);font-size:13px;margin:auto\"','График появится после первых запусков');return}"
        "  var mx=Math.max.apply(null,list.map(function(x){return Math.max(x.new,x.active,1)}));"
        "  box.innerHTML=list.map(function(x){var h1=Math.round((x.new/mx)*90)+4,h2=Math.round((x.active/mx)*90)+4;return el('div','class=\"bcol\"',el('div','class=\"bpair\"',el('div','class=\"b1\" style=\"height:'+h1+'px\" title=\"Новых: '+x.new+'\"','')+el('div','class=\"b2\" style=\"height:'+h2+'px\" title=\"Активных: '+x.active+'\"',''))+el('span','',x.day))}).join('');"
        "}"
        "function renderDist(mapObj,elId){"
        "  var arr=Object.entries(mapObj).sort(function(a,b){return b[1]-a[1]});"
        "  var tot=arr.reduce(function(s,x){return s+x[1]},0)||1,box=document.getElementById(elId);"
        "  if(!arr.length){box.innerHTML=el('div','style=\"color:var(--m);font-size:13px\"','Нет данных');return}"
        "  box.innerHTML=arr.map(function(x){var pct=Math.round((x[1]/tot)*100);return el('div','',el('div','class=\"vrow\"',el('span','',x[0])+el('b','',x[1]+' ('+pct+'%)'))+el('div','class=\"vtrack\"',el('div','class=\"vfill\" style=\"width:'+pct+'%\"','')))}).join('');"
        "}"
        "function renderUsers(){"
        "  var q=(document.getElementById('qInp').value||'').trim().toLowerCase();"
        "  var arr=Object.entries(cache.devices||{}).sort(function(a,b){return (b[1].last||0)-(a[1].last||0)});"
        "  var f=q?arr.filter(function(x){return (x[0]+(x[1].note||'')+(x[1].geo||'')+(x[1].v||'')).toLowerCase().indexOf(q)!==-1}):arr;"
        "  var tb=document.getElementById('uBody');"
        "  if(!f.length){tb.innerHTML=el('tr','',el('td','colspan=\"6\" style=\"text-align:center;color:var(--m);padding:24px\"','Пока нет записей'));return}"
        "  tb.innerHTML=f.map(function(x){var id=x[0],i=x[1],nt=i.note||'Подписать…';return el('tr','',el('td','',el('code','',id))+el('td','',el('span','class=\"note\" onclick=\"editNote(\\''+id+'\\')\"',nt))+el('td','',(i.geo||'🌍 Неизвестно'))+el('td','',el('span','class=\"badge\"','v'+(i.v||'?')))+el('td','',String(i.runs||1))+el('td','',fmt(i.last)))}).join('');"
        "}"
        "function renderRooms(){"
        "  var l=cache.active_rooms||[],tb=document.getElementById('rBody');"
        "  if(!l.length){tb.innerHTML=el('tr','',el('td','colspan=\"4\" style=\"text-align:center;color:var(--m);padding:24px\"','Сейчас нет открытых комнат'));return}"
        "  tb.innerHTML=l.map(function(r){return el('tr','',el('td','',el('code','',r.code))+el('td','',String(r.guests))+el('td','',Math.floor(r.uptime_sec/60)+' мин '+(r.uptime_sec%60)+' сек')+el('td','',el('button','class=\"btn btn-d\" onclick=\"clsRoom(\\''+r.code+'\\')\"','Закрыть')))}).join('');"
        "}"
        "async function fetchStats(){"
        "  try{"
        "    var t0=performance.now();var r=await fetch('/stats.json',{headers:hdrs()});"
        "    if(r.status===401){document.getElementById('lockScr').style.display='grid';return}"
        "    var ms=Math.round(performance.now()-t0);cache=await r.json();"
        "    document.getElementById('srvPing').textContent=ms+' мс';"
        "    document.getElementById('stUsers').textContent=cache.total_unique_users||0;"
        "    document.getElementById('st24h').textContent=cache.active_last_24h||0;"
        "    document.getElementById('stRooms').textContent=cache.active_rooms_count||0;"
        "    document.getElementById('stRuns').textContent=cache.total_runs||0;"
        "    document.getElementById('lastSync').textContent='Обновлено в '+new Date().toLocaleTimeString('ru-RU');"
        "    var gMap={},vMap={};Object.values(cache.devices||{}).forEach(function(d){var g=d.geo||'🌍 Неизвестно';gMap[g]=(gMap[g]||0)+1;var v='v'+(d.v||'?');vMap[v]=(vMap[v]||0)+1});"
        "    renderBars();renderDist(gMap,'geoTop');renderDist(gMap,'geoFull');renderDist(vMap,'verFull');renderUsers();renderRooms();"
        "    document.getElementById('admBody').innerHTML=(cache.admins||[]).map(function(a){return el('tr','',el('td','',el('code','',a.user))+el('td','',a.role)+el('td','',el('span','class=\"badge\"','Активен')))}).join('');"
        "  }catch(e){}"
        "}"
        "async function editNote(id){var cur=(cache.devices[id]&&cache.devices[id].note)||'';var v=prompt('Заметка для '+id+':',cur);if(v!==null){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'set_note',id:id,note:v})});fetchStats()}}"
        "function setRef(ms){if(tm)clearInterval(tm);var v=Number(ms);document.getElementById('ivLbl').textContent=v?(v/1000)+'с':'пауза';if(v>0)tm=setInterval(fetchStats,v)}"
        "async function clrTests(){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'clear_tests'})});fetchStats()}"
        "async function clsRoom(code){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'close_room',code:code})});fetchStats()}"
        "function expJson(){var b=new Blob([JSON.stringify(cache.devices||{},null,2)],{type:'application/json'});var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='harmony-users-backup.json';a.click()}"
        "function impJson(inp){var f=inp.files[0];if(!f)return;var rd=new FileReader();rd.onload=async function(){try{var obj=JSON.parse(rd.result);await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'import_json',devices:obj})});fetchStats()}catch(e){alert('Неверный JSON')}};rd.readAsText(f)}"
        "if(auth.u&&auth.p){document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=auth.u;fetchStats();setRef(10000)}"
    )
js = (
        "var O=String.fromCharCode(60),C=String.fromCharCode(62);"
        "function el(tg,at,inH){return O+tg+(at?' '+at:'')+C+(inH||'')+O+'/'+tg+C}"
        "var cache={devices:{},active_rooms:[],timeline:[],admins:[]},tm=null;"
        "var auth={u:localStorage.getItem('hu')||'',p:localStorage.getItem('hp')||''};"
        "var titles={overview:'Обзор и аналитика установок',geo:'Страны и версии лаунчера',rooms:'Активные комнаты через мост Harmony',settings:'Настройки и администраторы'};"
        "function hdrs(){return {'Content-Type':'application/json','X-Admin-User':auth.u,'X-Admin-Pass':auth.p}}"
        "async function doLogin(){"
        "  var u=document.getElementById('lInp').value.trim(),p=document.getElementById('pInp').value.trim();"
        "  var r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:u,pass:p})});"
        "  var d=await r.json();"
        "  if(d.ok){auth={u:u,p:p};localStorage.setItem('hu',u);localStorage.setItem('hp',p);document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=u+' · '+d.role;fetchStats();setRef(10000)}"
        "  else{document.getElementById('lErr').textContent=d.error||'Ошибка входа'}"
        "}"
        "function logout(){localStorage.removeItem('hu');localStorage.removeItem('hp');location.reload()}"
        "function openTab(n,b){document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('active')});document.querySelectorAll('.nav').forEach(function(x){x.classList.remove('active')});document.getElementById('tab-'+n).classList.add('active');b.classList.add('active');document.getElementById('pageTitle').textContent=titles[n]}"
        "function fmt(ts){return ts?new Date(ts*1000).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}):'—'}"
        "function renderBars(){"
        "  var list=cache.timeline||[],box=document.getElementById('chartBars');"
        "  if(!list.length){box.innerHTML=el('div','style=\"color:var(--m);font-size:13px;margin:auto\"','График появится после первых запусков');return}"
        "  var mx=Math.max.apply(null,list.map(function(x){return Math.max(x.new,x.active,1)}));"
        "  box.innerHTML=list.map(function(x){var h1=Math.round((x.new/mx)*90)+4,h2=Math.round((x.active/mx)*90)+4;return el('div','class=\"bcol\"',el('div','class=\"bpair\"',el('div','class=\"b1\" style=\"height:'+h1+'px\" title=\"Новых: '+x.new+'\"','')+el('div','class=\"b2\" style=\"height:'+h2+'px\" title=\"Активных: '+x.active+'\"',''))+el('span','',x.day))}).join('');"
        "}"
        "function renderDist(mapObj,elId){"
        "  var arr=Object.entries(mapObj).sort(function(a,b){return b[1]-a[1]});"
        "  var tot=arr.reduce(function(s,x){return s+x[1]},0)||1,box=document.getElementById(elId);"
        "  if(!arr.length){box.innerHTML=el('div','style=\"color:var(--m);font-size:13px\"','Нет данных');return}"
        "  box.innerHTML=arr.map(function(x){var pct=Math.round((x[1]/tot)*100);return el('div','',el('div','class=\"vrow\"',el('span','',x[0])+el('b','',x[1]+' ('+pct+'%)'))+el('div','class=\"vtrack\"',el('div','class=\"vfill\" style=\"width:'+pct+'%\"','')))}).join('');"
        "}"
        "function renderUsers(){"
        "  var q=(document.getElementById('qInp').value||'').trim().toLowerCase();"
        "  var arr=Object.entries(cache.devices||{}).sort(function(a,b){return (b[1].last||0)-(a[1].last||0)});"
        "  var f=q?arr.filter(function(x){return (x[0]+(x[1].note||'')+(x[1].geo||'')+(x[1].v||'')).toLowerCase().indexOf(q)!==-1}):arr;"
        "  var tb=document.getElementById('uBody');"
        "  if(!f.length){tb.innerHTML=el('tr','',el('td','colspan=\"6\" style=\"text-align:center;color:var(--m);padding:24px\"','Пока нет записей'));return}"
        "  tb.innerHTML=f.map(function(x){var id=x[0],i=x[1],nt=i.note||'Подписать…';return el('tr','',el('td','',el('code','',id))+el('td','',el('span','class=\"note\" onclick=\"editNote(\\''+id+'\\')\"',nt))+el('td','',(i.geo||'🌍 Неизвестно'))+el('td','',el('span','class=\"badge\"','v'+(i.v||'?')))+el('td','',String(i.runs||1))+el('td','',fmt(i.last)))}).join('');"
        "}"
        "function renderRooms(){"
        "  var l=cache.active_rooms||[],tb=document.getElementById('rBody');"
        "  if(!l.length){tb.innerHTML=el('tr','',el('td','colspan=\"4\" style=\"text-align:center;color:var(--m);padding:24px\"','Сейчас нет открытых комнат'));return}"
        "  tb.innerHTML=l.map(function(r){return el('tr','',el('td','',el('code','',r.code))+el('td','',String(r.guests))+el('td','',Math.floor(r.uptime_sec/60)+' мин '+(r.uptime_sec%60)+' сек')+el('td','',el('button','class=\"btn btn-d\" onclick=\"clsRoom(\\''+r.code+'\\')\"','Закрыть')))}).join('');"
        "}"
        "async function fetchStats(){"
        "  try{"
        "    var t0=performance.now();var r=await fetch('/stats.json',{headers:hdrs()});"
        "    if(r.status===401){document.getElementById('lockScr').style.display='grid';return}"
        "    var ms=Math.round(performance.now()-t0);cache=await r.json();"
        "    document.getElementById('srvPing').textContent=ms+' мс';"
        "    document.getElementById('stUsers').textContent=cache.total_unique_users||0;"
        "    document.getElementById('st24h').textContent=cache.active_last_24h||0;"
        "    document.getElementById('stRooms').textContent=cache.active_rooms_count||0;"
        "    document.getElementById('stRuns').textContent=cache.total_runs||0;"
        "    document.getElementById('lastSync').textContent='Обновлено в '+new Date().toLocaleTimeString('ru-RU');"
        "    var gMap={},vMap={};Object.values(cache.devices||{}).forEach(function(d){var g=d.geo||'🌍 Неизвестно';gMap[g]=(gMap[g]||0)+1;var v='v'+(d.v||'?');vMap[v]=(vMap[v]||0)+1});"
        "    renderBars();renderDist(gMap,'geoTop');renderDist(gMap,'geoFull');renderDist(vMap,'verFull');renderUsers();renderRooms();"
        "    document.getElementById('admBody').innerHTML=(cache.admins||[]).map(function(a){return el('tr','',el('td','',el('code','',a.user))+el('td','',a.role)+el('td','',el('span','class=\"badge\"','Активен')))}).join('');"
        "  }catch(e){}"
        "}"
        "async function editNote(id){var cur=(cache.devices[id]&&cache.devices[id].note)||'';var v=prompt('Заметка для '+id+':',cur);if(v!==null){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'set_note',id:id,note:v})});fetchStats()}}"
        "function setRef(ms){if(tm)clearInterval(tm);var v=Number(ms);document.getElementById('ivLbl').textContent=v?(v/1000)+'с':'пауза';if(v>0)tm=setInterval(fetchStats,v)}"
        "async function clrTests(){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'clear_tests'})});fetchStats()}"
        "async function clsRoom(code){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'close_room',code:code})});fetchStats()}"
        "function expJson(){var b=new Blob([JSON.stringify(cache.devices||{},null,2)],{type:'application/json'});var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='harmony-users-backup.json';a.click()}"
        "function impJson(inp){var f=inp.files[0];if(!f)return;var rd=new FileReader();rd.onload=async function(){try{var obj=JSON.parse(rd.result);await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'import_json',devices:obj})});fetchStats()}catch(e){alert('Неверный JSON')}};rd.readAsText(f)}"
        "if(auth.u&&auth.p){document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=auth.u;fetchStats();setRef(10000)}"
    )