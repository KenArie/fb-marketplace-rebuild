#!/usr/bin/env python3
"""Simple CDP inspect"""
import asyncio
import json

async def inspect():
    import websockets
    
    ws_url = 'ws://localhost:9239/devtools/page/FDA4B4EBA749E8FE7C80197894F8BB28'
    
    async with websockets.connect(ws_url) as ws:
        # Navigate
        await ws.send(json.dumps({
            "id": 1,
            "method": "Page.navigate",
            "params": {"url": "https://www.facebook.com/marketplace/you/selling/"}
        }))
        
        # Wait for page load events
        deadline = asyncio.get_event_loop().time() + 15
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=1)
                msg = json.loads(raw)
                mid = msg.get('id')
                method = msg.get('method', '')
                if mid == 1:
                    print(f"Navigation initiated")
                elif method == 'Page.loadEventFired':
                    print("Load event fired")
                elif method == 'Page.domContentEventFired':
                    print("DOM content loaded, waiting more for JS...")
                    await asyncio.sleep(3)
                    break
            except asyncio.TimeoutError:
                break
        
        # Get URL
        await ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": "window.location.href"}
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 2:
                    val = msg.get('result', {}).get('value', 'N/A')
                    print(f"Current URL: {val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting URL")
                break
        
        # Check for cards
        await ws.send(json.dumps({
            "id": 3,
            "method": "Runtime.evaluate",
            "params": {"expression": "document.querySelectorAll('[data-testid=\"marketplace-surface-item\"]').length"}
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 3:
                    val = msg.get('result', {}).get('value', 0)
                    print(f"Cards found: {val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting card count")
                break
        
        # Get first card text if exists
        await ws.send(json.dumps({
            "id": 4,
            "method": "Runtime.evaluate",
            "params": {
                "expression": """(function() {
                    const cards = document.querySelectorAll('[data-testid="marketplace-surface-item"]');
                    if (!cards.length) return 'No cards';
                    return cards[0].innerText.substring(0, 800);
                })()"""
            }
        }))
        
        deadline = asyncio.get_event_loop().time() + 5
        while asyncio.get_event_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 4:
                    val = msg.get('result', {}).get('value', 'N/A')
                    print(f"\\nFirst card text:\\n{val}")
                    break
            except asyncio.TimeoutError:
                print("Timeout getting card text")
                break

asyncio.run(inspect())
