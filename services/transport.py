import httpx
from services.errors import DeliveryError, DeliveryUncertain


async def request_write(client, method, url, **kwargs):
    if not url.startswith("https://"):
        raise DeliveryError("https_endpoint_required")
    try:
        response = await client.request(method, url, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise DeliveryError("connection_failed") from None
    except httpx.HTTPError:
        raise DeliveryUncertain("network_outcome_unknown") from None
    if response.status_code >= 500 or response.status_code in (408, 425):
        raise DeliveryUncertain("server_outcome_unknown")
    if response.status_code == 409:
        return response
    if not 200 <= response.status_code < 300:
        raise DeliveryError("destination_rejected")
    return response
