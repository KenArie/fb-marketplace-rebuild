import asyncio
import json
import websockets
import urllib.request
import base64

async def main():
    # Get CDP URL for port 9223
    req = urllib.request.Request("http://localhost:9223/json")
    with urllib.request.urlopen(req) as response:
        pages = json.loads(response.read())
    
    page = next(p for p in pages if p['type'] == 'page')
    ws_url = page['webSocketDebuggerUrl']
    
    async with websockets.connect(ws_url) as ws:
        # Enable Page domain
        await ws.send(json.dumps({"id": 1, "method": "Page.enable"}))
        await ws.recv()
        
        # Take screenshot
        await ws.send(json.dumps({"id": 2, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
        resp = await ws.recv()
        data = json.loads(resp)
        
        if 'result' in data and 'data' in data['result']:
            img_data = base64.b64decode(data['result']['data'])
            with open("screenshot.png", "wb") as f:
                f.write(img_data)
            print("Screenshot saved to screenshot.png")
        else:
            print("Failed to get screenshot:", data)

asyncio.run(main())
