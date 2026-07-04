from app.services.mirror.browser_fleet import browser_fleet as cloak_manager, BrowserInstance

async def start_account_browser(account_id: int, account_name: str, cdp_port: int, profile_path: str, proxy_config: dict = None):
    return await cloak_manager.start_browser(account_id, account_name, cdp_port, profile_path, proxy_config)

async def stop_account_browser(account_id: int):
    return await cloak_manager.stop_browser(account_id)

async def restart_account_browser(account_id: int):
    return await cloak_manager.restart_browser(account_id)

def get_browser_instance(account_id: int):
    return cloak_manager.get_instance(account_id)

def get_all_browser_instances():
    return cloak_manager.get_all_instances()

def get_running_browser_count():
    return cloak_manager.get_running_count()