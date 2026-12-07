import hashlib
import os
from pathlib import Path

from dotenv import load_dotenv

# Resolve the repository-level .env regardless of the current working folder.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

api_key = os.getenv("SSI_FCDATA_API_KEY", "")
api_secret = os.getenv("SSI_FCDATA_API_SECRET", "")

print("API KEY length:", len(api_key))
print("API SECRET length:", len(api_secret))
print("API KEY fingerprint:", hashlib.sha256(api_key.encode()).hexdigest()[:16])
print("API SECRET fingerprint:", hashlib.sha256(api_secret.encode()).hexdigest()[:16])
