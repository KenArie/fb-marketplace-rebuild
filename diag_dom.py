"""
Quick diagnostic: connect to the running browser fleet and dump what's on the page.
"""
import asyncio
import sys
sys.path.insert(0, '.')

async def main():
    from app.services.mirror.browser_fleet import browser_fleet
    
    for account_id, inst in browser_fleet.instances.items():
        print(f"\n{'='*60}")
        print(f"Account {account_id}: status={inst.status}")
        if inst.status != "running" or not inst.browser_context:
            print("  -> Not running / no context")
            continue
        
        pages = inst.browser_context.pages
        print(f"  Pages: {len(pages)}")
        for i, page in enumerate(pages):
            print(f"  Page {i}: {page.url}")
        
        if not pages:
            print("  -> No pages")
            continue
        
        page = pages[0]
        print(f"  Current URL: {page.url}")
        
        # Check what's actually in the DOM
        result = await page.evaluate("""() => {
            const body = document.body;
            const allSpans = document.querySelectorAll('span[dir="auto"]');
            const rpSpans = [];
            for (const s of allSpans) {
                const t = s.textContent || '';
                if (t.includes('Rp')) {
                    rpSpans.push(t.substring(0, 80));
                }
            }
            
            // Check for "Opsi lainnya" buttons
            const opsiButtons = document.querySelectorAll('div[aria-label^="Opsi lainnya"]');
            
            // Check for any text containing "Ditawarkan" or "Terjual"
            const bodyText = body.textContent || '';
            const hasDitawarkan = bodyText.includes('Ditawarkan');
            const hasTerjual = bodyText.includes('Terjual');
            const hasMenunggu = bodyText.includes('Menunggu');
            const hasRp = bodyText.includes('Rp');
            
            // Get a snippet of body text
            const snippet = bodyText.substring(0, 500);
            
            return {
                totalSpans: allSpans.length,
                rpSpanCount: rpSpans.length,
                rpSpanSamples: rpSpans.slice(0, 5),
                opsiButtonCount: opsiButtons.length,
                hasDitawarkan,
                hasTerjual,
                hasMenunggu,
                hasRp,
                bodySnippet: snippet,
                url: window.location.href
            };
        }""")
        
        print(f"  DOM URL: {result['url']}")
        print(f"  Total span[dir=auto]: {result['totalSpans']}")
        print(f"  Spans with 'Rp': {result['rpSpanCount']}")
        print(f"  'Opsi lainnya' buttons: {result['opsiButtonCount']}")
        print(f"  Has 'Ditawarkan': {result['hasDitawarkan']}")
        print(f"  Has 'Terjual': {result['hasTerjual']}")
        print(f"  Has 'Menunggu': {result['hasMenunggu']}")
        print(f"  Has 'Rp': {result['hasRp']}")
        print(f"  Rp span samples: {result['rpSpanSamples']}")
        print(f"  Body snippet: {result['bodySnippet'][:300]}...")

asyncio.run(main())
