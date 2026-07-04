#!/usr/bin/env python3
"""Inspect FB Marketplace DOM via CDP WebSocket - simplified"""
import asyncio
import json

async def inspect():
    import websockets
    
    ws_url = 'ws://localhost:9239/devtools/page/FDA4B4EBA749E8FE7C80197894F8BB28'
    
    async with websockets.connect(ws_url) as ws:
        # Navigate to marketplace selling
        await ws.send(json.dumps({
            "id": 1,
            "method": "Page.navigate",
            "params": {"url": "https://www.facebook.com/marketplace/you/selling/"}
        }))
        resp = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        print(f"Navigate: {resp.get('id')}")
        await asyncio.sleep(5)
        
        # Get card count and text from all cards
        script = """
        (function() {
            const cards = document.querySelectorAll('[data-testid="marketplace-surface-item"]');
            if (!cards.length) return 'No cards found';
            let out = 'CARD_COUNT=' + cards.length + '\\n';
            for (let i = 0; i < Math.min(3, cards.length); i++) {
                const card = cards[i];
                out += '\\n=== CARD ' + i + ' ===\\n';
                out += 'TEXT:\\n' + card.innerText.substring(0, 600) + '\\n';
                // Find time elements
                const times = card.querySelectorAll('time');
                out += '\\nTIME_ELEMENTS: ' + times.length + '\\n';
                for (const t of times) {
                    out += '  TAG=' + t.tagName + ' TEXT="' + t.innerText + '" DATETIME="' + t.getAttribute('datetime') + '"\\n';
                    out += '  HTML=' + t.outerHTML.substring(0, 200) + '\\n';
                }
                // Find elements with date/time classes
                const allEls = card.querySelectorAll('*');
                for (const el of allEls) {
                    const cls = typeof el.className === 'string' ? el.className : '';
                    const txt = (el.innerText || '').trim();
                    if ((cls.includes('date') || cls.includes('time') || cls.includes('publish') || cls.includes('ago')) && txt && txt.length < 100) {
                        out += '  DATE_EL: cls=' + cls.substring(0,80) + ' txt="' + txt + '"\\n';
                        out += '  HTML=' + el.outerHTML.substring(0, 200) + '\\n';
                    }
                }
            }
            return out;
        })()
        """
        
        await ws.send(json.dumps({
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": script}
        }))
        
        # Collect responses
        deadline = asyncio.get_event_loop().time() + 10
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                msg = json.loads(raw)
                if msg.get('id') == 2:
                    result = msg.get('result', {})
                    value = result.get('value', '')
                    print(value)
                    break
                elif 'method' in msg:
                    pass  # event, ignore
            except asyncio.TimeoutError:
                print("Timeout waiting for result")
                break

asyncio.run(inspect())
