#!/usr/bin/env python3
"""
Cron job: Scrape all listings daily at 00:00 WIB.
Run via: python -m app.cron.scrape_listings
Or schedule with cronjob tool.
"""
import asyncio
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from app.database import init_db
from app.services.listing_service import listing_service
from app.services.cloak_manager import cloak_manager
from app.services.account_service import AccountService


async def main():
    init_db()
    await cloak_manager.start()
    
    try:
        accounts = AccountService.get_all()
        print(f"[{__import__('datetime').datetime.now()}] Starting daily scrape for {len(accounts)} accounts")
        
        for account in accounts:
            if account.status != "running":
                print(f"  Skipping {account.name} (status: {account.status})")
                continue
            
            try:
                print(f"  Scraping {account.name} (id={account.id})...")
                listings = await listing_service.scrape_all_listings(account.id)
                print(f"    Found {len(listings)} listings")
            except Exception as e:
                print(f"    ERROR: {e}")
        
        print(f"[{__import__('datetime').datetime.now()}] Daily scrape completed")
    finally:
        await cloak_manager.stop()


if __name__ == "__main__":
    asyncio.run(main())