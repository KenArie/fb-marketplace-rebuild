#!/usr/bin/env python3
"""CDP inspect - check page state"""
import asyncio
import json

async def inspect():
    import websockets
    
    ws_url = 'ws://localhost:9239/devtools/page/FDA4B4EBA749E8FE7C80197894F8BB28'
    
    async with websockets.connect(ws_url) as ws:
        # First check current URL without navigating
        await ws.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": "window.location.href"}
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 1:
                    val = msg.get('result', {}).get('value', 'N/A')
                    print(f"Current URL: {val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting URL")
                break
        
        # Get page title
        await ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": "document.title"}
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 2:
                    val = msg.get('result', {}).get('value', 'N/A')
                    print(f"Page title: {val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting title")
                break
        
        # Get body text snippet
        await ws.send(json.dumps({
            "id": 3,
            "method": "Runtime.evaluate",
            "params": {"expression": "(document.body?.innerText || 'no body').substring(0, 500)"}
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 3:
                    val = msg.get('result', {}).get('value', 'N/A')
                    print(f"Body text:\\n{val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting body")
                break

asyncio.run(inspect())
