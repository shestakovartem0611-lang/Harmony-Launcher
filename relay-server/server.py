import asyncio, base64, datetime, os, time
import aiohttp
from aiohttp import web, WSMsgType

ADMINS = {
    "Harmony0611": {"pass": "Harmonyadmin", "role": "Создатель"},
    "GhostiPeeK": {"pass": "GhostiPeeK12", "role": "Администратор"},
}
hosts, room_created, room_guests, devices, ip_geo_cache, admin_seen = {}, {}, {}, {}, {}, {}

async def resolve_geo(ip, dev_id):
    ip = (ip or "").strip().split(":")[0]
    if not ip or ip.startswith(("127.", "10.", "192.168.")):
        return
    if ip in ip_geo_cache:
        if dev_id in devices:
            devices[dev_id]["geo"] = ip_geo_cache[ip]
        return
    try:
        async with aiohttp.ClientSession() as sess:
            for url in (f"https://ipinfo.io/{ip}/json", f"https://ipapi.co/{ip}/json/", f"https://ipwho.is/{ip}"):
                try:
                    async with sess.get(url, timeout=5, headers={"User-Agent": "HarmonyRelay/1.0"}) as r:
                        d = await r.json(content_type=None)
                        cc = (d.get("country_code") or d.get("countryCode") or (d.get("country") if len(str(d.get("country", ""))) == 2 else "")).upper()
                        country = d.get("country_name") or (d.get("country") if len(str(d.get("country", ""))) > 2 else cc)
                        city = d.get("city") or ""
                        if cc and len(cc) == 2:
                            flag = "".join(chr(127397 + ord(c)) for c in cc)
                            label = f"{flag} {country}, {city}".strip(", ")
                            ip_geo_cache[ip] = label
                            if dev_id in devices:
                                devices[dev_id]["geo"] = label
                            return
                except Exception:
                    continue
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
    admin_seen[u] = now
    today = sum(1 for d in devices.values() if now - d["last"] < 86400)
    online_now = sum(1 for d in devices.values() if now - d["last"] < 90)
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
        "online_now": online_now,
        "active_rooms_count": len(active_rooms),
        "total_runs": total_runs,
        "timeline": timeline,
        "active_rooms": active_rooms,
        "devices": devices,
        "admins": [{"user": k, "role": v["role"], "online": (now - admin_seen.get(k, 0)) < 35, "last": admin_seen.get(k, 0)} for k, v in ADMINS.items()],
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
        ".grid{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin-bottom:20px}"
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
    js = r"""
var O=String.fromCharCode(60),C=String.fromCharCode(62);
function el(tg,at,inH){return O+tg+(at?' '+at:'')+C+(inH||'')+O+'/'+tg+C}
var cache={devices:{},active_rooms:[],timeline:[],admins:[]},tm=null;
var auth={u:localStorage.getItem('hu')||'',p:localStorage.getItem('hp')||''};
var titles={overview:'Обзор и аналитика установок',geo:'Страны и версии лаунчера',rooms:'Активные комнаты через мост Harmony',settings:'Настройки и администраторы'};
function hdrs(){return {'Content-Type':'application/json','X-Admin-User':auth.u,'X-Admin-Pass':auth.p}}
async function doLogin(){
  var err=document.getElementById('lErr');
  err.textContent='Проверка...';
  var u=document.getElementById('lInp').value.trim(),p=document.getElementById('pInp').value.trim();
  try{
    var r=await fetch('/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({user:u,pass:p})});
    var d=await r.json();
    if(d.ok){err.textContent='';auth={u:u,p:p};localStorage.setItem('hu',u);localStorage.setItem('hp',p);document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=u+' · '+d.role;fetchStats();setRef(localStorage.getItem('hiv')!==null?Number(localStorage.getItem('hiv')):10000)}
    else{err.textContent=d.error||'Неверный логин или пароль'}
  }catch(e){err.textContent='Ошибка соединения: '+e}
}
function logout(){localStorage.removeItem('hu');localStorage.removeItem('hp');location.reload()}
function openTab(n,b){document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('active')});document.querySelectorAll('.nav').forEach(function(x){x.classList.remove('active')});document.getElementById('tab-'+n).classList.add('active');if(b)b.classList.add('active');document.getElementById('pageTitle').textContent=titles[n];location.hash=n}
function fmt(ts){return ts?new Date(ts*1000).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'}):'—'}
function renderBars(){
  var list=cache.timeline||[],box=document.getElementById('chartBars');
  if(!list.length){box.innerHTML=el('div','style="color:var(--m);font-size:13px;margin:auto"','График появится после первых запусков');return}
  var mx=Math.max.apply(null,list.map(function(x){return Math.max(x.new,x.active,1)}));
  box.innerHTML=list.map(function(x){var h1=Math.round((x.new/mx)*90)+4,h2=Math.round((x.active/mx)*90)+4;return el('div','class="bcol"',el('div','class="bpair"',el('div','class="b1" style="height:'+h1+'px" title="Новых: '+x.new+'"','')+el('div','class="b2" style="height:'+h2+'px" title="Активных: '+x.active+'"',''))+el('span','',x.day))}).join('');
}
function renderDist(mapObj,elId){
  var arr=Object.entries(mapObj).sort(function(a,b){return b[1]-a[1]});
  var tot=arr.reduce(function(s,x){return s+x[1]},0)||1,box=document.getElementById(elId);
  if(!arr.length){box.innerHTML=el('div','style="color:var(--m);font-size:13px"','Нет данных');return}
  box.innerHTML=arr.map(function(x){var pct=Math.round((x[1]/tot)*100);return el('div','',el('div','class="vrow"',el('span','',x[0])+el('b','',x[1]+' ('+pct+'%)'))+el('div','class="vtrack"',el('div','class="vfill" style="width:'+pct+'%"','')))}).join('');
}
function renderUsers(){
  var q=(document.getElementById('qInp').value||'').trim().toLowerCase();
  var arr=Object.entries(cache.devices||{}).sort(function(a,b){return (b[1].last||0)-(a[1].last||0)});
  var f=q?arr.filter(function(x){return (x[0]+(x[1].note||'')+(x[1].geo||'')+(x[1].v||'')).toLowerCase().indexOf(q)!==-1}):arr;
  var tb=document.getElementById('uBody');
  if(!f.length){tb.innerHTML=el('tr','',el('td','colspan="6" style="text-align:center;color:var(--m);padding:24px"','Пока нет записей'));return}
  var nowSec=Math.floor(Date.now()/1000);
  tb.innerHTML=f.map(function(x){
    var id=x[0],i=x[1],nt=i.note||'Подписать…';
    var isOn=(nowSec-(i.last||0))<90;
    var stH=isOn?el('span','class="badge"','● В сети'):el('span','style="color:var(--m)"','○ Офлайн ('+fmt(i.last)+')');
    return el('tr','',el('td','',el('code','',id))+el('td','',el('span','class="note" data-id="'+id+'"',nt))+el('td','',(i.geo||'🌍 Определяется…'))+el('td','',el('span','class="badge"','v'+(i.v||'?')))+el('td','',String(i.runs||1))+el('td','',stH));
  }).join('');
  tb.querySelectorAll('.note').forEach(function(sp){sp.onclick=function(){editNote(sp.getAttribute('data-id'))}});
}
function renderRooms(){
  var l=cache.active_rooms||[],tb=document.getElementById('rBody');
  if(!l.length){tb.innerHTML=el('tr','',el('td','colspan="4" style="text-align:center;color:var(--m);padding:24px"','Сейчас нет открытых комнат'));return}
  tb.innerHTML=l.map(function(r){return el('tr','',el('td','',el('code','',r.code))+el('td','',String(r.guests))+el('td','',Math.floor(r.uptime_sec/60)+' мин '+(r.uptime_sec%60)+' сек')+el('td','',el('button','class="btn btn-d" data-code="'+r.code+'"','Закрыть')))}).join('');
  tb.querySelectorAll('button').forEach(function(bt){bt.onclick=function(){clsRoom(bt.getAttribute('data-code'))}});
}
async function fetchStats(){
  try{
    var t0=performance.now();var r=await fetch('/stats.json',{headers:hdrs()});
    if(r.status===401){document.getElementById('lockScr').style.display='grid';return}
    var ms=Math.round(performance.now()-t0);cache=await r.json();
    document.getElementById('srvPing').textContent=ms+' мс';
    document.getElementById('stUsers').textContent=cache.total_unique_users||0;
    document.getElementById('stOnline').textContent=cache.online_now||0;
    document.getElementById('st24h').textContent=cache.active_last_24h||0;
    document.getElementById('stRooms').textContent=cache.active_rooms_count||0;
    document.getElementById('stRuns').textContent=cache.total_runs||0;
    document.getElementById('lastSync').textContent='Обновлено в '+new Date().toLocaleTimeString('ru-RU');
    var gMap={},vMap={};Object.values(cache.devices||{}).forEach(function(d){var g=d.geo||'🌍 Определяется…';gMap[g]=(gMap[g]||0)+1;var v='v'+(d.v||'?');vMap[v]=(vMap[v]||0)+1});
    renderBars();renderDist(gMap,'geoTop');renderDist(gMap,'geoFull');renderDist(vMap,'verFull');renderUsers();renderRooms();
    document.getElementById('admBody').innerHTML=(cache.admins||[]).map(function(a){var st=a.online?el('span','class="badge"','● В сети (в админке)'):el('span','style="color:var(--m)"','○ Офлайн');return el('tr','',el('td','',el('code','',a.user))+el('td','',a.role)+el('td','',st))}).join('');
  }catch(e){console.error(e)}
}
async function editNote(id){var cur=(cache.devices[id]&&cache.devices[id].note)||'';var v=prompt('Заметка для '+id+':',cur);if(v!==null){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'set_note',id:id,note:v})});fetchStats()}}
function setRef(ms){if(tm)clearInterval(tm);var v=Number(ms);localStorage.setItem('hiv',String(v));document.getElementById('ivLbl').textContent=v?(v/1000)+'с':'пауза';var sel=document.querySelector('select');if(sel)sel.value=String(v);if(v>0)tm=setInterval(fetchStats,v)}
async function clrTests(){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'clear_tests'})});fetchStats()}
async function clsRoom(code){await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'close_room',code:code})});fetchStats()}
function expJson(){var b=new Blob([JSON.stringify(cache.devices||{},null,2)],{type:'application/json'});var a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='harmony-users-backup.json';a.click()}
function impJson(inp){var f=inp.files[0];if(!f)return;var rd=new FileReader();rd.onload=async function(){try{var obj=JSON.parse(rd.result);await fetch('/admin',{method:'POST',headers:hdrs(),body:JSON.stringify({action:'import_json',devices:obj})});fetchStats()}catch(e){alert('Неверный JSON')}};rd.readAsText(f)}
var savedIv=localStorage.getItem('hiv');var initIv=savedIv!==null?Number(savedIv):10000;var hTab=(location.hash||'').replace('#','');if(['overview','geo','rooms','settings'].indexOf(hTab)!==-1){var nb=document.querySelector('.nav[onclick*="'+hTab+'"]');openTab(hTab,nb)}if(auth.u&&auth.p){document.getElementById('lockScr').style.display='none';document.getElementById('admBadge').textContent=auth.u;fetchStats();setRef(initIv)}
"""

    lock = t("div", 'class="lock" id="lockScr"', t("div", 'class="lbox"',
        t("div", 'class="star" style="padding:0;overflow:hidden"', '<img src="data:image/png;base64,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" style="width:100%;height:100%;border-radius:10px;object-fit:cover">') + t("h2", 'style="font-size:19px;margin-bottom:6px"', "Harmony Control") +
        t("p", 'style="font-size:13px;color:var(--m);margin-bottom:16px"', "Вход для администрации") +
        v("input", 'class="inp" id="lInp" placeholder="Логин" style="width:100%;margin-bottom:9px"') +
        v("input", 'class="inp" id="pInp" type="password" placeholder="Пароль" style="width:100%;margin-bottom:12px" onkeydown="if(event.key===\'Enter\')doLogin()"') +
        t("button", 'class="btn" style="width:100%" onclick="doLogin()"', "Войти") +
        t("div", 'id="lErr" style="color:var(--d);font-size:12px;margin-top:8px"')
    ))

    side = t("aside", 'class="side"',
        t("div", 'class="brand"', t("div", 'class="star" style="padding:0;overflow:hidden"', '<img src="data:image/png;base64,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" style="width:100%;height:100%;border-radius:10px;object-fit:cover">') + t("div", "", t("h1", "", "Harmony Control") + t("small", 'id="admBadge"', "Мост 443 и Аналитика"))) +
        t("button", 'class="nav active" onclick="openTab(\'overview\',this)"', t("span", "", "◈") + "Обзор и игроки") +
        t("button", 'class="nav" onclick="openTab(\'geo\',this)"', t("span", "", "🌍") + "Страны и версии") +
        t("button", 'class="nav" onclick="openTab(\'rooms\',this)"', t("span", "", "⌁") + "Активные комнаты") +
        t("button", 'class="nav" onclick="openTab(\'settings\',this)"', t("span", "", "⚙") + "Настройки и админы") +
        t("div", 'class="foot"', t("div", "", t("span", 'class="dot"') + 'Сервер 443 · Пинг ' + t("b", 'id="srvPing" style="color:#fff"', "—")) + t("div", 'style="margin-top:6px;font-size:11px" id="lastSync"', "Ожидание входа…"))
    )

    tab_ov = t("section", 'id="tab-overview" class="tab active"',
        t("div", 'class="grid"',
            t("div", 'class="card"', t("small", "", "Всего скачали (ID)") + t("b", 'id="stUsers"', "0")) +
            t("div", 'class="card"', t("small", "", "В сети сейчас") + t("b", 'id="stOnline" style="-webkit-text-fill-color:#34d399"', "0")) + t("div", 'class="card"', t("small", "", "Активны за 24ч") + t("b", 'id="st24h"', "0")) +
            t("div", 'class="card"', t("small", "", "Активных комнат") + t("b", 'id="stRooms"', "0")) +
            t("div", 'class="card"', t("small", "", "Всего запусков") + t("b", 'id="stRuns"', "0"))
        ) +
        t("div", 'class="grid2"',
            t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Новые и активные за всё время") + t("small", 'style="color:var(--m)"', t("span", 'style="color:var(--a)"', "■") + " Новые · " + t("span", 'style="color:var(--a2)"', "■") + " Активные")) + t("div", 'class="bars" id="chartBars"')) +
            t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Топ стран")) + t("div", 'class="vlist" id="geoTop"'))
        ) +
        t("div", 'class="panel"',
            t("div", 'class="phead"', t("h3", "", "Все устройства") + v("input", 'class="inp" id="qInp" placeholder="Поиск по ID, заметке, стране, версии…" oninput="renderUsers()"')) +
            t("table", "", t("thead", "", t("tr", "", t("th","","ID")+t("th","","Заметка")+t("th","","Страна / Город")+t("th","","Версия")+t("th","","Запусков")+t("th","","Статус / Вход"))) + t("tbody", 'id="uBody"'))
        )
    )

    tab_geo = t("section", 'id="tab-geo" class="tab"', t("div", 'class="grid2"',
        t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Распределение по странам")) + t("div", 'class="vlist" id="geoFull"')) +
        t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Распределение по версиям")) + t("div", 'class="vlist" id="verFull"'))
    ))

    tab_rooms = t("section", 'id="tab-rooms" class="tab"', t("div", 'class="panel"',
        t("div", 'class="phead"', t("h3", "", "Живые комнаты Harmony (порт 443)") + t("button", 'class="btn" onclick="fetchStats()"', "Обновить")) +
        t("table", "", t("thead", "", t("tr", "", t("th","","Код комнаты")+t("th","","Друзей")+t("th","","Время работы")+t("th","","Действие"))) + t("tbody", 'id="rBody"'))
    ))

    tab_set = t("section", 'id="tab-settings" class="tab"',
        t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Команда администраторов")) + t("table", "", t("thead", "", t("tr", "", t("th","","Логин")+t("th","","Роль")+t("th","","Статус"))) + t("tbody", 'id="admBody"'))) +
        t("div", 'class="panel"', t("div", 'class="phead"', t("h3", "", "Настройки и резервные копии")) +
            t("div", 'class="srow"', t("div","",t("b","","Интервал автообновления")+t("p","","Частота обновления данных с сервера")) + t("select",'onchange="setRef(this.value)"',t("option",'value="5000"',"5 сек")+t("option",'value="10000" selected',"10 сек")+t("option",'value="30000"',"30 сек")+t("option",'value="0"',"Пауза"))) +
            t("div", 'class="srow"', t("div","",t("b","","Экспорт базы (JSON)")+t("p","","Скачать файл со всеми ID, странами и заметками")) + t("button",'class="btn" onclick="expJson()"',"Скачать JSON")) +
            t("div", 'class="srow"', t("div","",t("b","","Импорт базы (JSON)")+t("p","","Восстановить статистику из сохранённого файла")) + t("label",'class="btn" style="display:inline-block"',"Загрузить JSON"+v("input",'type="file" accept=".json" hidden onchange="impJson(this)"'))) +
            t("div", 'class="srow"', t("div","",t("b","","Очистить тесты (TEST-...)")+t("p","","Удалить проверочные записи")) + t("button",'class="btn btn-d" onclick="clrTests()"',"Очистить"))
        )
    )

    main = t("main", 'class="main"',
        t("div", 'class="top"', t("div", "", t("h2", 'id="pageTitle"', "Обзор и аналитика установок") + t("p", "", "Реальное число игроков, стран, версий и активных комнат")) +
        t("div", 'class="pill"', t("span", 'class="dot"') + 'Обновление: ' + t("b", 'id="ivLbl" style="color:#fff"', "10с") + ' · ' + t("a", 'href="#" onclick="logout();return false" style="color:var(--a);text-decoration:none"', "Выйти"))) +
        tab_ov + tab_geo + tab_rooms + tab_set
    )

    head = t("head", "", v("meta", 'charset="utf-8"') + v("meta", 'name="viewport" content="width=device-width,initial-scale=1"') + t("title", "", "✦ Harmony Control") + v("link", 'rel="icon" type="image/png" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAd6UlEQVR4nJV7abBl11Xet89w5+HNr9/Q86BZii3JsrEjG5NgijgOSQrKPwAzpkIoiir4QxX8zR9+kaIqRQpTVKooD4CRgRgCCUaWhIQmu9UttVrdUs/95unO0xmob629z72vaURyq17fvveeYa+11/Ctb61j8P/xMp6XwgBI+Y8BjNH/Zgf4gGfsIQZI+Z9k/C7/cSekMEk6ca5+z+sZ+7VcO+Utea3UnmrkKl6ayvuh9WX3TZEmkfl/kgn/rNC+uzN4S/3fpPCeXXyq8jlh+OfxN4igaUJFpOPfkliUMr6eO93A8NqiMPeZh9plGF9UIL9TOVan8sYleKoAua5T5Icow3yo9LlCaqLRfQ+TG2WL93SX4ARUWeUrP1AB4hgQIcbCO2W5c+Uc+coTZYuCRLmetYbDi3ZKyLSA8YYYucfYRv4pJQT31YoXpGlAc/bU5OyFdDH30R9/97lIA+P7+pk7zlcSIw0CmFxOrSCK7HkqdmZBaaxuwd3PFOtbqdPx/63py1pSnstPzlq8CevJDFfXFBuaIdIkNh+qAOMFaj9xIjubeh5MnGS+ninBmqT7XixCTF7fZSHcdSqDCzL2VtZCDr2sNci1M2uyortdp+D8YC1PfF3ihdHL22vrZqX6O1UShkijyLqvB+N7aRqPzH0VYPwwdYFHr+cBoQckg8Nrdi6feYH15FwOJswj6XbUAiRaUSkeNa++m12EFqNxgwK76CLKc9e2AU022VqZsUoWQSdM3AVYXZrGES/MIRkN1fI8X+/BddDCrUsEhzZibAb6mTcvFESD6lP6nbid3QnxV5q+7LyPNI4Axg3ZLQ8IAvleXMEGQj3H+q3IaCO9tSxak+E5k1ofBwi1AmooScS803RkhXPuYuDli0gGfaS05DCn541GY0u61wIMtZJtsI3yNOFRBJPPI+33J/KT3UkX6RkvwrwsKB0ONQjZ+KHxIFYh7fHZAqhou5Mueo8zidsIu9POrfju+TBxJNfxuDbe16ZbKtfLF6zwkY0ddOlx4BXDMiZFkqpjqt873xynPBF4OACKBd1JCWApvCBw61bDC0JVQJ+mH6uQ7krWBah5+U3xxHhHbdDUNDeO6E5QXUwyEWBdNjWyJr9SRUwL5dq8FB5dsE/huQ5f3dhd/5AxSQBNRQFycd5QUpHN05KC7EmDoS7ULlx9Vq8hu89vIpqhFc6qmUIgl1eLoi/StOmOgiEMEhEq0HtFtBLiAoPU9yWWgDtIt+Fn7qS4UGKtLgcTBMgfWcJoMEQ67MMLQok/jDdMv6ItOYU7n1gDngRfqbqA+IWkEu4ZzclFe/3LorkNLrEFNFwABeTZEuR4U8+CFJ4fhjBhDmk0UrNNqegUsZgmA2woJpomkTqjRZgmoM/aj7Ixmk71t0Cvm8shqVZRfvJJNPsD+K0G0lZL15XLqTvGscpFyTMLoAwuGBt48AgqEznApRIXAHWLrc853xdw42tepwAU2vkq/+S3PLxiCV65AuTzMOUyEAb2CBVQFklhxPWsdflhFrDUJSRtaRbhd4Ev90xLJSRzc6h+5tP42V/8z6j+q88irtWQMB4Uikh93msiSyhwsDHXbqwsxlAFPjMpPVtxfJZLKbsvJi2fnYH4dhfyxXFgs1bCxXphgJhK4THlsqgw7fWBXk8twZqwl8sjycDSYZicZVc/UGvzDIJCEUG5gvz0NErLS1h65mn83I/9R+QX5nFzYwP/+w//BLdeehm9O3fQ39lB1G4iHQzU9SKiUItELU5wGc3QAmgI4vrOt2Ud/M7TDMCT6QYSKwyQLwD1KQVLo6GNF574NC3GW17Go089ha2bN7Dx9kUBUlbScVHDACfWY8aLk+OsNTJGDAYoLxxBoVxGc28PMbOJ7yOoVuEvLOCBz30OP/gTX8Sf/sFXcetbf4FofR1Js6kZi6mYLsB187pEmhJjnSuI4yIQkTPTGPtJFiooHAWmoPyWwalSAQL6oacm2e9KbCotH8Xnv/AF/PS/+wJWV4/hT/7+Vfzmr/8auhtrNneri4jg8k6rsxlhxAzDRTO3GyS9Ph792MfxpZ/6efyPr/wxCtNtdPa3MGg3MGgeYNRu4a1vfANBmuDKN54D7t6WPC/rpDVa3HLfl6toU0Bw71gr4xiQHceL2ZRC8CJR3t6IwtPfq0ureOpTz+KXv/STeOTECVy/s4G/eu0Cnv/bl1CeWcCwuYdRv69pjK5RKGr2cJ+JHSRHM9rrPcNSCfXFY/j2Cy+hv72JhROngCMr2NreRKd9gGFrH73dPVz7zovw93aQcJcd+mRMkixAJWg1mWESTzfXyRzwAEVlUktqKrS+mNLfuUsujjA65xnVIxvVUyyeO4snPvn9+I0f/0lsbmziv/3hn+PG+ga6aYr19XXkahX4uZykqmzXA4sQ8zmgVAK6fQtUrJfECfL1OjbX7mC918Oo28LB3Vs49uCjeOT7P4udVgtbnTZuvv4SWrdvI+31FKMw8jtQ7YfiLvxe5CGg85jhxpttjEGguV7DoGGSnqxwghApfdWbTHmwASzG0Y88gfrn/yWun7+M3/ry7+F2d4T9gwN0ez0E9TpMsQDPq453OrTBke5ACygV9X40VwFarBy1eOJ9fZ4Hg+FoALSbWLtxDdWZWRxbmMOVC99FafYIhq0Ghv1BBnEzFMs1+/ns+vycJswo1lLstgZZbpwA3oeiAdMXYafnw6tW4NP3qelWE/3REO23zqP56gW8995XUFk9geqZR5CsnEBvqo5CVEQJNRjuNM2cCmDq5F+5BJTKQKejVsFYQgFi1gBG8AMjf7/RQDIcYmQ8jAZdrN24jr/+2u+jVCqitHRU3ZMKFMir4Ivw2OSIMQzSNitBC9iYDVgNS8mtRVagFuHSmdWLpP9x2RkurSBcWUbc6yHa2kZMtDUaob+1g2h7E4XYoOsHaN++gc7aLZTOPozal34GwYkzMJt3YV4mqotVcDH9PECMwP8zoFIxwyHMMKeI0B/AFPLw6tNItncQCYoMMBoM8N5r38GwsYep+YeQhoXxVjGehnkRXsCTgC0Db2kZUeMA8e5OVmkKnpE/g+Ce4G/raIvIfA/hwgLyKysY7O1jtL0t/u/RnEhyhAHMKJLv6BJSI3geOlffQfAHX8azv/O7OHJyEf/9KwWYig/kQhiafaUq54vgvF9/CDBI0koGI8BvwZRKqJ55CPt37iCORgjyQHNrDZ29bQm83NFwZgHp2jVRrFcsimBxtyvXSWxMMO02cg8+KFkl7bZtRTqO954Yv6OxsmKItXSAoFpH3Gqh9cYbGN65nQUOURJNKrAYXZCgQSKAKYVfqqBx5xZaF97ED8zUMSoWYGplYGYKOLoKHF0BVpZgTp0ATp4Ajq0CKytIFxaRTtUFY8T5PJZPHEfpyCri0UjgsghPlEcBcgUEK8fh04IYm5JEiyCaOdEoN4gYhmROkWi0NM50E0kv0KhpU4NwcYqlWeFFe7sKkAhPeVeaMX1LcncCv5BHnFqwIZhd/SthSgtCXB+O8HqjibCYR5wrwJuZBmangZlpmFoFZmpKYCsaLWB7D9jbR3pQ1ALK83D11ZeQRgOEhZLk/oQpmW6UJkjKNUw/+hE03/ybjJyRqpSJhFlKMIYPU6/BVCpIuz0r3+FXYCHgWAk0a2bQTgceyQbfjJGgH8GYHAzxtknETL3QEpiSLidYHeOh0e/jL969jBEXVikCs3VgcRY4sgAsLADzcxoPdveBO+saGPkZBm2asDFYLOVxN00w7Lal2pNAl8QIZmbx1NNP4O5X6Fo5LeKSkQodGrECBu/C008i2d5F2uvewyCp7wdjRpVCaFJIhiNViNBRE3w9TZ0f86FYglevw0NZoWYuAGJbMXoeknyIc7Uqjnkh8s98HI3Ah78wCyzMw8zPIJybw1KlBh8eroVFDIMc4mIFSamCpDaFRS/AFx54DN/8vd9Fd2sNfqEoliV7GEU4sXIE+Q8uYm9/H2DAjGMBQ6xEvbAg1lJ6+hmUllew8/yLyhwRHmdVoRZ2gcPEFE7Sm+DxMXsn3FoQKM6n6bM48g1QLcObn4FnYngsOph6uIAkRZILMX3sOJKdLv7Fxx7D1fNXkbzzXYk4vBZdypSrCE+cxsNnTuHfzs9gqlxDsFBHp7aCnUYLly69iy//1m/j7tVLYl0SX2z64r06N97Hty69BZ9AigGOm0XrDQMk3PnHH8ORj38Ct7/2dYDrmwh+GfGTZjjA/iZMsPqxR5qb0V4Ybu5wTqO2EJ8h0kIeZnYappKHx8BTqyHtD8T0ZhaXEMclXNnr4laxhFfe+C5w5UIGQIL6FMrVGq5duoiXDEADDmzVGY1GGPT72F9fQxrmUC7kMbDVosD34Qil+QWs7+3iwPNRmplGr9UEhrx2iHQUITx7FtXHn8DtP/0zjNbWtAJl/LAuYJlfXYvrzGQskVVIQlMRNGVxtW/TGNNNIS8ozsxOwT+xhJCKuXxFLGA2KABxHnuNFurFAkYxebucKI5KnWL+77TQfv8SGoO+VcoE++lodNYDswuSXpUfiOGbAMWjx2CefRYrn/0UfmBpGd/+6teBzU0lU5MEwenTCJaXsPOXf4l0c1OElzKclaE1fynxZS9iWoClsLLaXj8rHHAUtCUT6QLFPFCtANM1eAuz8M+dQWluHqbZwPLVdQzWGjiIhvBrdfFz5HwkxRIKM3OoRkO0bn6AfrspSvWEQbLIz7bAMlaK4MdxBKMIuakKwpMnEZ0+hVyR1eMuzPIpBFyLF0hNETLFxin6L78iShaekADLQd9JrsHWRsHY32mCzgo012eGIrQ30SY5vhBmZgaYn0V1fg71xVX88PEH8c0rt3Hr729ilzTjdB2YmUO6uoy5Whm5lWVUblzC7tV3JTgxzYmVuQaqfgIi4vRYCxumsimDUZqgcO4kvJlZDJotpG+8in6vi8sXzuLK628g1y/A1OsIggDxzg6SzQ2tVunOApM1LjmW1jVPXb0TZDFByX7BAa6roooZwyZHlnhMaSuLKC4ewRdLs2he/gB33t7AwQOPY/HcKZw4cwrT0zV8dHURhfV1PJJE2EsNwpOnBDMoGerLn6Ra4yPIF1CsVFAulTFbr6HX2MPr3zuPuc9/Bq3r76P9wqtaNQYeTLGEsDtE8YM1RKtnZHnR2l2kzZYKHbOPMWaCJQOwNHafJcPZeJSSLRVGyLV7Jj5n9JB7t6iRO1SpYn5qGp+IfPzXToTa930Sq8US8oU8SvlAKsbN67fwzT/+M/z0v/4cns9XcOGdt9Bk9dZtS6SWam1mFjh6DLPLKzi1vIxnz5zGjz/5OL76zjvov/4i1l55Hu0XX1OILNCZvMkI6A8QdwdIWi2k29sa6Yn/LQOkhGhqaT2W7gPFM5YK0/YTWA67TVYbEcp6gjRRGtzGCV6U3RWa8EEbrbVN/P5+DgME2Lv8Aa69exlpt6vHlsuYn62htbeD517/DkqzZVSefgxBPkRcLiKtMY5MI5ifgykXUR6MEHf7uDxq4Ddf/Bv83bXrmH7qIbTefhPrUQyvWNCmi+uTEHOMYqSdrpAzWVUoRY7S51kbzWITSeN0szHvB6VqD710l2kgHhGd7zMk6QWDEH5tCunWrpCcN4p1XNm5JMMK+29+F15zF95oCK9QRG3rOvqv3MXJH/kRvPryC4iJxOYIhBaAE8eB6RJQLQBmBKzvChK8uLEN7O4KMsyHIZZuvYPu3h4wPYW03wMSgi3NGgH5Ai9AzMYNLYIxQ3ovbJDYzOX8fegIFzvfcQgKwyVC+j6JTbv9trujwSCBKZbhV2qINza1HpiZRnTtBrw7bYRLqzCDnlRhZHErwz5ab70heKHxdy+gXMihPRwB7R4QNIDCNtJhDNOLkFZKMActoNmC2W/C22sg3T9AbqqG/vV1+MMIhkXUPnesL7tOQVj6hvkShsL4agqUSs+SKKIAfsdGLZUU6TCGC4KuBxxkrbCMCbYKkXa3L3GDdblfrSBaX5Ma3tSqwP4Bkq0dcYV0bklrpZRwvoTRhVcwbDdRWVwS32ScSfoDeMWhuBDYwGBfodXWxki7A7O1hWR9A0mjIW6UlgqihJgLI51GkoLHk2KPY4kxYW0aONhRgRjoWGKzfyItNQO0W1mjNkupEyMNUEbI4nfxrQQmsVBXLMDAm56GX6shuqvCS9okB8d2SqMBrzfUjlAQIj8zh9z1d7C/cVfrcwFXnqA3IVGJFNttIUVNqS+7joMW0q0tpCQsmg3hBWjOQRrDe+AkYPJAoQIk1zTfex1Rql+uIje/BDR2x41UstcFArEE2NsBHNCykylK8o7pML7UAiwXIJCR3VX22Pi5WkGwuorRe+8pO8wzbApLMdC0ZHwJUJheQG33Jvbfuyg0OlMQ6TOfi+o0lY6S9jQAKqTRRNrkjvY0bbXbSNtt7frSZuIYX/wP/x6vX7qK5skHcLB8FHjpVXjejmyANz2PyqkHsXPrqu44uYlKTYRK1++qIuWDbdNbrkJEsB0qZOHdZQWH/OxhhUcfQdI4EBOkS0jdT5aVgYbCJAn8fBHxkSXUF+fR/97LEmSFJIGBH4YoVeo6DUa+n+mz00baaAAHBzDbW8DutkBZ+W7QF0qMx3bSBL+4+iieKVYRffv/4tjJ4yh/7oeQPvAYMLUA7/gZnPjY0wiJBAsFmGmizpxaEu/BNdKipbHKpqwDQ7b5azFOoGpyMUAnv6SpUK4iPz+P/sW3tdYnvWSZH1FWkiBfKiF96KN4+OHTOP+tr2O32YRHumvInJsiyBHc1DRK87se6fBQPqc7XfVPLoS/S/zykTBic8GdLp7fuo2t4RDt8xcxeu0iymfOoXT6YTQWVnH06Y/iRz96Fq9MkWCZFatKGaMovKzVtua5Yfzs5jFY5Ak0zlwA4zkfugDTJAXu99Hd3oZ/ZBHRteu2zrccAbWZRJibncZ/+qWfwnee+1/w+iN48ytImnvwcm5KC2jtbAmrKy7gpjjIBEvriswRe/46JJV0emplSFFq9/Ar//N3EO+0EBanMBy1MCD0vfgOzONP4ZHaJ/GpvAGmptTPaamSKhNBl4JZKDytTlse2QYeosSQmYCr/3Umj8Bi9NYFhKdOIX/2DBJGZunh2+4QGx83b+L5v/4/uNIb4KlPfwa9/Sdw7cJb2Lj6LuJBV3J0hybuhpv4zrTkIjI7S4wR/Kmp9LeytgniwRD5711Hr1TF6ORpRYJTU0jqsyi0Onjule9h/aCJ4fVrAKk74gyRI0HK6RCmPhvwZONk01xjZLJV7vtSaLuhJGV92PNTrK79gKo2RmTSwkZRkiSeh5lz53DsE9+H5tYBar0RFmpTGPb7uHH5Elrrt2XIqh8P0Wk2lVtkiOOwU6kCQw6BO8TFM2ixP0iOMYpRXVxA/cmnUDp7Fuf+zQ9jOl/EB3sNrL9xHrhxG7lKCTsX3sTu5XfhjQY234808k82RtMUPvENLVBT3aEhy2By+NDSBTbgaUZgtyg5OMiYVhldkZiQwivksXftOvZv3MQiEV51Bo31NVSKZZx6+DG87/mo14q4dvFN9XPeIAwEKUpLTDjp8fiLDlOyE5Ui6XSw8sijmFtawq8uLuKPLl7G8KVXkfvgKtprN7F++zb6UQKPMwPSBrfDWdkwliV3mK4tv6iTZdYqxjgAtksyntgS9kRIA2VRDP2UVuHMn2bL+QDOA1CjUYyNq+9LYT0zNw9/cQW7hRJ+4r/8Ap5/7mvobG/JwAQ5PSpXMJm4RQDUy0BxoOCI3wsfmaKzf4D4rfN49JmP4Re++g0M3n4b3QvncXDnJgYEQ8WiQPOETNBoYAkP58qumlFhxzXNeKTWvQwHB7UVpN0gbYxqE1O6ubLjBCCeTGgQ3pINZs8giUcaG4jUGNkZdGjKaYyp0+dQXzmKm6+9IqhNGqFcdK0OMzsDf3kF+TOn4U9Po3fjJmI2Obc2BQYTGYoPDwdYeuIjGDYO0Lj0NkbcZTJLzCSBL5bEvyQaIelxHYS8BF2sCm2z1FaHwgxlu++m0VK2xoQByOKgskJaS7OG1sEp2yqz5ALP4LSApDQqJ+9GZACvVhecPsyXER4/g9ydOxjtbSv7w0UHgfzuFwrILy4gmJvFcGdHYGzsBjDYPY49+A89hNFnn8XOCy/DP3UWfuNAKkKZRCkUZUIsX6tj0GwIcaKDFpxAoTVMYP7sH2fvYxIuONwSdWMj1Jj2zhRDE1DY4igxMPTnDrszkZS94hIMmkNqnp3dAH6coHvzhsadXk+7Np0A8UED2NkBNjfQ3dzWWLC1AayvA60mjNT1ZI3Yis+ju72D8NhR6VNI18djNooQJylG3a40TwVNDnrCEShA0xlCB4NVlonpc4f+IGnQzuLd7+WKByEl+YWiKx165o3yMEtLALm/O3eR9g6kV8jGBNvWOwd70tdjz4hRWKzLV8ZGeoE721pZsgCStGXNlgGWzDM70JcvwztzBmZ2VlIouUJ2m/3pWSR0u411nQqRqo1lsB3kkMm3yWcSLPgV63fhHvfMCtsfswapkAhkgHTA0Y2V6ORFqv64ekyOibvE9Jpe4k4bcZogyBfHs34yDa6dHdEmkSGhL7E/SRTZecsQ8548jNlmbxfRixuK96k0rpElMSnz02fQabfsbLJVLEfuZDLVzUK5oMggbmeUMuxjnAIODcnqMW46hODHzfnb+SYZgHRzRTu7QjnRzGm+wubKBAmrSjYyLexM3biNplcJrrwuUaKQGhpIM5DEKdATK4hurwF313UTZNCBhU8oCsvlC+iFLNzshknAs3Ego9vvaX9PwEBjUsm4tjc0NotMQcKtWd859LQHkaIuPtneQsISlzvASQ4hJO1i3RzwvYPOXJzwena0hcdYMpOls0ydRiMsHD+KQq2qFmKPkxTGdnynjfbtO7Y01wcrJGu5tdqJMEf3ZBXfPaP6wXjM3PYDHE0+2UqSk13XJDtCheX830RbTQYTLO1MHJFOPkNgiypFfUOFvrmC8owyIWejNo0kitG6eRcR2SJnxjEVZQuofg9xs6EpmFZqS21J2VpQWzr8HhrsHgowGH+vbXKHkHRYmq5ga+nsISguwj6hQAHpu/yd74fmcB20ttiCUgl3R/8lAGUfz80kM3i5UtyynlGE5rtXAUJoqpwC8lw3K8zqj5Ufo78EQW6AKiFL51y6NGzdgrJAlxlKwJFxbbnqQRoEJzKAG4qQSW3eJDpsytyRYTr27wlzT+99cIrBkxFaHgxhxaYp1hGWAokJbcVFIhjOC/R7ssuK9Gww5jWJ+Ul52SaIkDkuwE60wSa3fQyAxnIFzjUPP/9m1WMDiQpiT3bW4I4RpkcjryjI+R0F5q7JAxT2d7kZlcg3eX4HJuJxQ8EWEhSdpRFVMrYQ2TFICl2XRWFRgI6/sfVl44hTgmzWmAXWl8MBh9USTO68uriFxdlgvp38oFYdhJKmqR1VGeqIGtmeMdjg/aPx8DWDm5321tSq9YMJqBg7uGR7kNLHc1YmccYOak4q17qI7L7EDBv1s0HJcR/QBeJ7d98pJdDFJuyICHSQkXabDqUfYMfnnVmLPwras99Z6klvZOvxzKxsFTZBTOpCKRCVEsLQLdyUp8MMjC1SiVrFO4g7MfgtQIxgSTrXpMBpCY79dbOP43VP+r0gWxmDSdyjXGKyRp4MtUdleNmeMG6p88EF254i1TTpMo4tmnQT91iMbpV2XycgqizUPWOU7ZbujhAzWe1usYQjbNzjObZilXH6MdV32OQPtTitiNx03OehKTngUDyYIBMnCk21Fq25FXc7gVyh5RRxz2/u6VvXBZ6IJ46t1YJMnx5xLaysjHXXdJYnluP8PSvrxqDtPk/p6QiAbY7ikEskBnyuzqbEcRpw2tMbZObu/C+76T3P8woNZSN8Zo5WCJo240f2RIi6wXjklecMM5+fHGXKHsWVqfAxSzWGvfaZxknrzF7m0FOk5h8pRxTkKANdnOsWZQFSPvJJEh2hGbuB9X99TGLigs7+mO/dg752SjEjKm0KzWg3RnObQm07bHKSXWg1l3Zt4TMeArBs0KTV/BOP0Jr7KsD9yKfJDh05nhFQQtE9HWafJXTBx1HQ915+8mmUyVbchKEdeiDSPXpnH6g4hOqzwOag9mSas87k3OJDniY3H6aAf6SEibMcc6TCT9JQYyrKdZrHUeOeu2bP47rmrGvQTKBIp5BDZa293iF86xqeE3PP9pwPe3r8HwCJv2gzyJ8o0QAAAABJRU5ErkJggg=="') + t("style", "", css))
    body = t("body", "", lock + side + main + t("script", "", js))
    return f"{O}!doctype html{C}" + t("html", 'lang="ru"', head + body)

HTML_PAGE = build_ui()

async def stats_page(r):
    return web.Response(text=HTML_PAGE, content_type='text/html')

app = web.Application()
app.router.add_get('/', health)
app.router.add_get('/ping', ping_install)
app.router.add_post('/api/login', login_api)
app.router.add_get('/stats', stats_page)
app.router.add_get('/stats.json', stats_json)
app.router.add_post('/admin', admin_action)
app.router.add_get('/host/{code}', ws_host)
app.router.add_get('/join/{code}', ws_join)

if __name__ == '__main__':
    web.run_app(app, host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))
