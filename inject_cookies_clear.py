import asyncio
import json
import websockets
import urllib.request
from playwright.async_api import async_playwright

async def main():
    with open('/home/abu/cookies_heesyam.json', 'r') as f:
        cookies = json.load(f)
    
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9223")
        context = browser.contexts[0]
        
        await context.clear_cookies()
        print("Cleared old cookies.")
        
        formatted_cookies = []
        for c in cookies:
            cookie = {
                'name': c.get('name', ''),
                'value': c.get('value', ''),
                'domain': c.get('domain', '.facebook.com'),
                'path': c.get('path', '/'),
                'secure': c.get('secure', True),
                'httpOnly': c.get('httpOnly', False),
                'sameSite': c.get('sameSite', 'None')
            }
            if 'expirationDate' in c:
                cookie['expires'] = c['expirationDate']
            elif 'expires' in c:
                cookie['expires'] = c['expires']
            
            cookie = {k: v for k, v in cookie.items() if v is not None}
            formatted_cookies.append(cookie)

        await context.add_cookies(formatted_cookies)
        print(f"Injected {len(formatted_cookies)} cookies.")
        
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto("https://www.facebook.com/marketplace/you/selling/", wait_until="networkidle", timeout=30000)
            print("URL:", page.url)
            print("Title:", await page.title())
        except Exception as e:
            print("Navigation error:", e)
            print("URL after error:", page.url)
            try:
                print("Title:", await page.title())
            except:
                pass
        
        await browser.close()

asyncio.run(main())
