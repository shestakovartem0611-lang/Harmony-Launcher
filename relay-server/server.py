import asyncio, datetime, os, time
from aiohttp import web, WSMsgType

hosts = {}
room_guests = {}
devices = {}

async def health(r):
    return web.Response(text=f"Harmony Relay OK | Active rooms: {len(hosts)} | Unique installs: {len(devices)}")

async def ping_install(r):
    dev_id = r.query.get('id', '').strip()[:32]
    ver = r.query.get('v', 'unknown').strip()[:16]
    if dev_id:
        now = int(time.time())
        if dev_id not in devices:
            devices[dev_id] = {'first': now, 'last': now, 'v': ver, 'runs': 1}
        else:
            devices[dev_id]['last'] = now
            devices[dev_id]['v'] = ver
            devices[dev_id]['runs'] += 1
    return web.json_response({'ok': True, 'total': len(devices)})

async def stats_json(r):
    now = int(time.time())
    today = sum(1 for d in devices.values() if now - d['last'] < 86400)
    return web.json_response({
        'total_unique_users': len(devices),
        'active_last_24h': today,
        'active_rooms': len(hosts),
        'devices': devices
    })

async def stats_page(r):
    now = int(time.time())
    today = sum(1 for d in devices.values() if now - d['last'] < 86400)
    rows = []
    for did, info in sorted(devices.items(), key=lambda x: x[1]['last'], reverse=True):
        last_dt = datetime.datetime.fromtimestamp(info['last'] + 3*3600).strftime('%d.%m.%Y %H:%M')
        rows.append(f"<tr><td><code>{did}</code></td><td><span class='badge'>v{info['v']}</span></td><td>{info['runs']}</td><td>{last_dt} МСК</td></tr>")
    table_html = "".join(rows) if rows else "<tr><td colspan='4' style='text-align:center;color:#7f96a8;padding:24px'>Пока нет подключённых устройств — запустите Harmony Launcher v1.2.7</td></tr>"
    html = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta http-equiv="refresh" content="15"><title>✦ Harmony Stats</title>
<style>
body{{margin:0;background:#080d14;color:#e6f4f1;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;padding:32px 16px}}
.wrap{{max-width:860px;margin:0 auto}}
.head{{display:flex;align-items:center;justify-content:space-between;margin-bottom:24px}}
.logo{{font-size:22px;font-weight:700;letter-spacing:-0.3px}}
.logo span{{color:#38bdf8}}
.live{{font-size:12px;color:#34d399;background:rgba(52,211,153,.12);border:1px solid rgba(52,211,153,.3);padding:5px 12px;border-radius:999px}}
.grid{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:24px}}
.card{{background:rgba(18,28,42,.72);backdrop-filter:blur(16px);border:1px solid rgba(255,255,255,.08);border-radius:16px;padding:20px}}
.card small{{display:block;color:#8ba3b8;font-size:12px;margin-bottom:6px;text-transform:uppercase;letter-spacing:.5px}}
.card b{{font-size:32px;font-weight:700;background:linear-gradient(135deg,#fff,#7dd3fc);-webkit-background-clip:text;-webkit-text-fill-color:transparent}}
.panel{{background:rgba(18,28,42,.72);border:1px solid rgba(255,255,255,.08);border-radius:16px;overflow:hidden}}
table{{width:100%;border-collapse:collapse;font-size:14px}}
th{{text-align:left;padding:14px 18px;background:rgba(255,255,255,.03);color:#8ba3b8;font-weight:600;border-bottom:1px solid rgba(255,255,255,.06)}}
td{{padding:13px 18px;border-bottom:1px solid rgba(255,255,255,.05)}}
code{{background:rgba(56,189,248,.12);color:#7dd3fc;padding:3px 8px;border-radius:6px;font-family:Consolas,monospace}}
.badge{{background:rgba(255,255,255,.08);padding:3px 9px;border-radius:999px;font-size:12px}}
</style></head><body><div class="wrap">
<div class="head"><div class="logo"><span>✦</span> Harmony Launcher · Аналитика</div><div class="live">● Сервер активен (автообновление 15с)</div></div>
<div class="grid">
  <div class="card"><small>Всего скачали (Уникальные ID)</small><b>{len(devices)}</b></div>
  <div class="card"><small>Активны за 24 часа</small><b>{today}</b></div>
  <div class="card"><small>Активных комнат сейчас</small><b>{len(hosts)}</b></div>
</div>
<div class="panel"><table><thead><tr><th>ID устройства</th><th>Версия</th><th>Запусков</th><th>Последний вход</th></tr></thead><tbody>{table_html}</tbody></table></div>
</div></body></html>"""
    return web.Response(text=html, content_type='text/html')

async def ws_host(r):
    code = r.match_info['code'].upper()
    ws = web.WebSocketResponse(heartbeat=15)
    await ws.prepare(r)
    hosts[code] = ws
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
        if hosts.get(code) is ws: hosts.pop(code, None)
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

app = web.Application()
app.router.add_get('/', health)
app.router.add_get('/ping', ping_install)
app.router.add_get('/stats', stats_page)
app.router.add_get('/stats.json', stats_json)
app.router.add_get('/host/{code}', ws_host)
app.router.add_get('/join/{code}', ws_join)

if __name__ == '__main__':
    web.run_app(app, host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))