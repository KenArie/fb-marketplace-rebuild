import asyncio
import json
import websockets
import urllib.request
from playwright.async_api import async_playwright

async def main():
    with open('/home/abu/cookies_heesyam.json', 'r') as f:
        cookies = json.load(f)
    
    # Format cookies for playwright if needed, or directly inject via CDP
    # Let's use playwright connect_over_cdp
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9223")
        context = browser.contexts[0]
        
        # Playwright add_cookies expects specific format (url or domain required)
        formatted_cookies = []
        for c in cookies:
            cookie = {
                'name': c.get('name', ''),
                'value': c.get('value', ''),
                'domain': c.get('domain', '.facebook.com'),
                'path': c.get('path', '/'),
                'secure': c.get('secure', True),
            }
            # Handle expires if present and valid
            if 'expirationDate' in c:
                cookie['expires'] = c['expirationDate']
            elif 'expires' in c:
                cookie['expires'] = c['expires']
            
            # Remove any None values
            cookie = {k: v for k, v in cookie.items() if v is not None}
            formatted_cookies.append(cookie)

        await context.add_cookies(formatted_cookies)
        print(f"Injected {len(formatted_cookies)} cookies.")
        
        # Navigate again to see if it works
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://www.facebook.com/marketplace/you/selling/")
        print("Navigated to marketplace.")
        await asyncio.sleep(2)
        print("URL:", page.url)
        print("Title:", await page.title())
        await browser.close()

asyncio.run(main())
