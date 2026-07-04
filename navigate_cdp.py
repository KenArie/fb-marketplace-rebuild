import asyncio
import json
import websockets
import urllib.request

async def main():
    req = urllib.request.Request("http://localhost:9223/json")
    with urllib.request.urlopen(req) as response:
        pages = json.loads(response.read())
    
    page = next(p for p in pages if p['type'] == 'page')
    ws_url = page['webSocketDebuggerUrl']
    
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({
            "id": 1,
            "method": "Page.navigate",
            "params": {
                "url": "https://www.facebook.com/"
            }
        }))
        await ws.recv()
        await asyncio.sleep(5)
        
        await ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {
                "expression": "document.body.innerText.substring(0, 500) + '\\nURL: ' + location.href"
            }
        }))
        resp = await ws.recv()
        
        while 'result' not in json.loads(resp):
            resp = await ws.recv()
            
        data = json.loads(resp)
        print(data.get('result', {}).get('result', {}).get('value', 'No value'))

asyncio.run(main())
