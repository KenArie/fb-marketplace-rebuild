import json
import asyncio
from app.services.mirror.browser_fleet import browser_fleet

async def main():
    with open('/home/abu/cookies_heesyam.json', 'r') as f:
        cookies = json.load(f)
    try:
        await browser_fleet.set_cookies(17, cookies)
        print("Cookies injected successfully via browser_fleet.")
    except Exception as e:
        print("Failed:", str(e))

asyncio.run(main())
