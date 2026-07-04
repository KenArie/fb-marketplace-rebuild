import requests

url = "http://localhost:5001/api/accounts/17/cookies/import"
files = {
    'cookies_file': ('cookies_heesyam.json', open('/home/abu/cookies_heesyam.json', 'rb'), 'application/json')
}
data = {
    'import_method': 'file'
}
response = requests.post(url, files=files, data=data)
print(response.status_code)
print(response.text)
