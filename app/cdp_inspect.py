#!/usr/bin/env python3
"""Inspect FB Marketplace DOM via CDP WebSocket"""
import asyncio
import json

async def inspect():
    import websockets
    
    ws_url = 'ws://localhost:9239/devtools/page/FDA4B4EBA749E8FE7C80197894F8BB28'
    
    async with websockets.connect(ws_url) as ws:
        # Navigate to marketplace
        await ws.send(json.dumps({
            "id": 1,
            "method": "Page.navigate",
            "params": {"url": "https://www.facebook.com/marketplace/you/selling/"}
        }))
        resp = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        print(f"Navigate response id: {resp.get('id')}")
        
        # Wait for load
        await asyncio.sleep(5)
        
        # Get page DOM structure - first card
        await ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {
                "expression": """
                (() => {
                    const cards = document.querySelectorAll('[data-testid="marketplace-surface-item"]');
                    if (!cards.length) return {error: 'no cards'};
                    const card = cards[0];
                    return JSON.stringify({
                        cardCount: cards.length,
                        cardHTML: card.outerHTML.substring(0, 4000),
                        cardText: card.innerText.substring(0, 1000)
                    });
                })()
                """
            }
        }))
        
        # Collect all responses including events
        responses = []
        deadline = asyncio.get_event_loop().time() + 10
        while asyncio.get_event_loop().time() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(msg)
                responses.append(msg)
                if msg.get('id') == 2:
                    break
            except asyncio.TimeoutError:
                break
        
        for r in responses:
            if r.get('id') == 2:
                if 'result' in r and 'value' in r['result']:
                    value = r['result']['value']
                    if isinstance(value, str):
                        data = json.loads(value)
                        print("Card count:", data.get('cardCount'))
                        print("\n=== CARD TEXT ===")
                        print(data.get('cardText', '')[:1000])
                        print("\n=== CARD HTML (first 3000 chars) ===")
                        print(data.get('cardHTML', '')[:3000])
                    else:
                        print(json.dumps(r['result']['value'], indent=2))
                else:
                    print(json.dumps(r, indent=2))
                break
        
        # Also get all text content from all cards to understand date format
        await ws.send(json.dumps({
            "id": 3,
            "method": "Runtime.evaluate",
            "params": {
                "expression": """
                (() => {
                    const cards = document.querySelectorAll('[data-testid="marketplace-surface-item"]');
                    if (!cards.length) return {error: 'no cards'};
                    const texts = [];
                    cards.forEach((card, i) => {
                        if (i < 5) {
                            texts.push({
                                index: i,
                                text: card.innerText.substring(0, 500)
                            });
                        }
                    });
                    return JSON.stringify(texts);
                })()
                """
            }
        }))
        
        responses = []
        deadline = asyncio.get_event_loop().time() + 10
        while asyncio.get_event_loop().time() < deadline:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(msg)
                responses.append(msg)
                if msg.get('id') == 3:
                    break
            except asyncio.TimeoutError:
                break
        
        for r in responses:
            if r.get('id') == 3:
                if 'result' in r and 'value' in r['result']:
                    value = r['result']['value']
                    if isinstance(value, str):
                        data = json.loads(value)
                        print("\n=== ALL CARD TEXTS ===")
                        for item in data:
                            print(f"\n--- Card {item['index']} ---")
                            print(item['text'][:500])
                break

asyncio.run(inspect())
