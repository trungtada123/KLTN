import os
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("SSI_FCDATA_API_KEY")
api_secret = os.getenv("SSI_FCDATA_API_SECRET")

if not api_key or not api_secret:
    raise RuntimeError("Không đọc được SSI API Key/Secret")

url = "https://api.ssi.com.vn/api/v3/auth/token"

payload = {
    "apiKey": api_key,
    "apiSecret": api_secret,
}

response = requests.post(
    url,
    json=payload,
    timeout=30,
)

print("HTTP Status:", response.status_code)
print("Response:", response.text)