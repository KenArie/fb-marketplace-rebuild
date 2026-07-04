import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp('ws://localhost:9239/devtools/page/FDA4B4EBA749E8FE7C80197894F8BB28')
        
        contexts = browser.contexts
        if contexts:
            pages = contexts[0].pages
            if pages:
                page = pages[0]
            else:
                page = await contexts[0].new_page()
        else:
            context = await browser.new_context()
            page = await context.new_page()
            
        await page.goto('https://www.facebook.com/marketplace/you/selling/', wait_until='networkidle', timeout=30000)
        await page.wait_for_timeout(3000)
        
        selector = '[data-testid="marketplace-surface-item"]'
        card_count = await page.evaluate(f'document.querySelectorAll(\'{selector}\').length')
        print(f"Card count: {card_count}")
        print("="*80)
        print("FIRST CARD HTML:")
        card_html = await page.evaluate(f"""() => {{
            const cards = document.querySelectorAll('{selector}');
            return cards.length > 0 ? cards[0].outerHTML : 'No cards';
        }}""")
        print(card_html[:3000])
        print("="*80)
        
        print("FIRST CARD TEXT:")
        card_text = await page.evaluate(f"""() => {{
            const card = document.querySelector('{selector}');
            return card ? card.innerText : 'No card';
        }}""")
        print(card_text)
        
        await browser.close()

asyncio.run(main())
