import httpx
from services.errors import DeliveryError


class CheckoService:
    def __init__(self, api_key, client=None):
        self.api_key = api_key
        self.client = client

    async def lookup(self, inn):
        if not self.api_key:
            raise DeliveryError("checko_key_missing")
        endpoint = "company" if len(inn) == 10 else "entrepreneur"

        async def fetch(client):
            try:
                response = await client.get(
                    "https://api.checko.ru/v2/" + endpoint,
                    params={"key": self.api_key, "inn": inn},
                )
                response.raise_for_status()
                body = response.json()
                data = body.get("data")
                if body.get("meta", {}).get("status") == "error" or not isinstance(
                    data, dict
                ):
                    raise DeliveryError("checko_rejected")
                if not data:
                    raise DeliveryError("checko_not_found")
                address = data.get("ЮрАдрес", {})
                status = data.get("Статус", {})
                return {
                    "inn": inn,
                    "name": data.get("НаимПолн")
                    or data.get("НаимСокр")
                    or data.get("ФИО", ""),
                    "status": (
                        status.get("Наим", "")
                        if isinstance(status, dict)
                        else str(status)
                    ),
                    "address": (
                        address.get("АдресРФ", "")
                        if isinstance(address, dict)
                        else str(address)
                    ),
                    "registry_number": data.get("ОГРН") or data.get("ОГРНИП", ""),
                }
            except (httpx.HTTPError, ValueError):
                raise DeliveryError("checko_unavailable") from None

        if self.client:
            return await fetch(self.client)
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            return await fetch(client)
