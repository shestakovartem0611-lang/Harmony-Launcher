import asyncio, os
from aiohttp import web, WSMsgType
hosts = {}
room_guests = {}
async def health(r): return web.Response(text=f'Harmony Relay OK (rooms: {len(hosts)})')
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
app.router.add_get('/host/{code}', ws_host)
app.router.add_get('/join/{code}', ws_join)
if __name__ == '__main__': web.run_app(app, host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))