import requests

with open('/home/abu/cookies_heesyam.json', 'r') as f:
    cookies = f.read()

resp = requests.post(
    "http://localhost:5001/api/accounts/17/cookies/import",
    data={"cookies_string": cookies}
)
print("Status:", resp.status_code)
print("Response:", resp.text)
