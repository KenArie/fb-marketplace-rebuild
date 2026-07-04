import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://localhost:9223")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else await context.new_page()
        print("URL:", page.url)
        print("Title:", await page.title())
        content = await page.content()
        print("Length:", len(content))
        if "facebook.com/login" in page.url or "masuk" in await page.title().lower() or "login" in await page.title().lower():
            print("STATUS: NEEDS LOGIN")
        else:
            print("STATUS: LOGGED IN")
        await browser.close()

asyncio.run(main())
