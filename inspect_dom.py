import asyncio
from playwright.async_api import async_playwright
import json

async def inspect():
    ws_url = "ws://localhost:9223/devtools/browser/1e9ed18a-c97b-42d4-bf32-32009b5aab54"
    
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(ws_url)
        context = browser.contexts[0]
        page = context.pages[0]
        
        # Evaluate to find a listing text and dump its parent tree
        data = await page.evaluate("""() => {
            const spans = Array.from(document.querySelectorAll('span[dir="auto"]'));
            const target = spans.find(s => s.innerText.includes('2026 Mitsubishi'));
            if (!target) return { error: "Not found" };
            
            // Go up 7 levels to get a big chunk of HTML
            let parent = target;
            for(let i=0; i<8; i++) {
                if(parent.parentElement) parent = parent.parentElement;
            }
            
            // Find all images within this parent
            const images = Array.from(parent.querySelectorAll('img')).map(img => img.src);
            
            // Find all buttons within this parent
            const buttons = Array.from(parent.querySelectorAll('[role="button"], button, [aria-label]')).map(b => ({
                role: b.getAttribute('role'),
                label: b.getAttribute('aria-label'),
                text: b.innerText,
                className: b.className
            }));
            
            return {
                html: parent.innerHTML,
                images: images,
                buttons: buttons
            };
        }""")
        
        with open("parent_dump.json", "w") as f:
            json.dump(data, f, indent=2)
            
        print("Dumped parent container info.")
        await browser.close()

asyncio.run(inspect())
