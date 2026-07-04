import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9222")
        contexts = browser.contexts
        if not contexts:
            print("No contexts")
            return
        
        page = contexts[0].pages[0]
        
        # Look for the selling page
        for ctx in browser.contexts:
            for p_ext in ctx.pages:
                if "selling" in p_ext.url or "marketplace" in p_ext.url:
                    page = p_ext
                    break

        print(f"Checking URL: {page.url}")
        
        # Run extraction snippet
        result = await page.evaluate("""() => {
            const spans = document.querySelectorAll('span[dir="auto"]');
            const data = [];
            for (const s of spans) {
                const txt = s.textContent || '';
                if (txt.includes('Rp')) {
                    let container = s;
                    for(let i=0; i<8; i++) {
                        if(container.parentElement) container = container.parentElement;
                    }
                    data.push({
                        spanText: txt,
                        containerTag: container.tagName,
                        containerClass: container.className,
                        containerText: container.textContent.substring(0, 50)
                    });
                }
            }
            return data;
        }""")
        print(f"Found {len(result)} items with Rp:")
        for r in result[:5]:
            print(r)
            
        # Check if div[role="button"] works better
        result2 = await page.evaluate("""() => {
            const divs = document.querySelectorAll('div[role="button"][aria-label]');
            const data = [];
            for (const d of divs) {
                const txt = d.textContent || '';
                if (txt.includes('Rp')) {
                    data.push({
                        label: d.getAttribute('aria-label'),
                        textLength: txt.length,
                        preview: txt.substring(0, 50)
                    });
                }
            }
            return data;
        }""")
        print(f"\\nFound {len(result2)} divs with Rp:")
        for r in result2[:5]:
            print(r)

asyncio.run(main())
