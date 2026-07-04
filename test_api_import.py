import requests
import json

with open('/home/abu/cookies_heesyam.json', 'r') as f:
    cookies = f.read()

resp = requests.post(
    "http://localhost:5001/api/accounts/17/cookies/import",
    files={"cookies_file": ("cookies_heesyam.json", cookies, "application/json")}
)
print("Status:", resp.status_code)
print("Response:", resp.text)
