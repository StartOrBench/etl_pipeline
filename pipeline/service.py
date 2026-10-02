import httpx
import time
import hmac
import hashlib
import os

SOB_API_URL = os.getenv('SOB_API_URL', 'http://localhost:8080')
service_token_url = "/service-auth/token"
def service_token(client: httpx.Client) -> str:
    """
    Exchanges an HMAC-SHA256 signature of the current epoch-millis timestamp (hex, keyed with STATS_SERVICE_KEY) for a
    short-lived SERVICE-role JWT -- the batch endpoints reject user tokens. The key itself never goes over the wire.
    """
    key = os.getenv('STATS_SERVICE_KEY')
    if not key:
        raise RuntimeError('STATS_SERVICE_KEY is not set')
    timestamp = int(time.time() * 1000)
    signature = hmac.new(key.encode(), str(timestamp).encode(), hashlib.sha256).hexdigest()
    response = client.post(SOB_API_URL + service_token_url,
                           json={'timestamp': timestamp, 'signature': signature},
                           timeout=10)
    response.raise_for_status()
    return response.json()['token']