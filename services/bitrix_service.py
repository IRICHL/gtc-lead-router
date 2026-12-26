import copy
from typing import Any, Dict

import httpx

from services.errors import DeliveryUncertain


class BitrixService:
    def __init__(self, timeout=30):
        self.timeout = timeout

    async def send_lead(self, webhook_url: str, payload: Dict[str, Any]) -> bool:
        """Creates a lead or deal through a Bitrix24 incoming webhook."""
        if not webhook_url:
            return False

        request_payload = copy.deepcopy(payload)
        fields = request_payload.setdefault("fields", {})
        is_deal = "CATEGORY_ID" in fields and "STAGE_ID" in fields

        if is_deal:
            contact_id = await self._get_or_create_contact(webhook_url, fields)
            if contact_id is None:
                return False
            fields["CONTACT_ID"] = contact_id
            # Bitrix displays the phone on the contact, not on the deal itself.
            fields.pop("PHONE", None)

        method = "crm.deal.add" if is_deal else "crm.lead.add"
        result = await self._post_json(
            self._method_url(webhook_url, method), request_payload
        )
        if result is None:
            return False
        if not result.get("result"):
            raise DeliveryUncertain("invalid_bitrix_acknowledgement")

        return True

    async def _get_or_create_contact(
        self, webhook_url: str, deal_fields: Dict[str, Any]
    ) -> int | None:
        phone = self._extract_phone(deal_fields)
        if not phone:
            return None

        duplicate_url = self._method_url(webhook_url, "crm.duplicate.findbycomm")
        duplicate_result = await self._post_json(
            duplicate_url,
            {"entity_type": "CONTACT", "type": "PHONE", "values": [phone]},
        )
        if duplicate_result is None:
            return None

        duplicate_data = duplicate_result.get("result", {})
        contact_ids = (
            duplicate_data.get("CONTACT", [])
            if isinstance(duplicate_data, dict)
            else []
        )
        if contact_ids:
            contact_id = int(contact_ids[0])
            return contact_id

        contact_url = self._method_url(webhook_url, "crm.contact.add")
        contact_result = await self._post_json(
            contact_url,
            {
                "fields": {
                    "NAME": f"Контакт {phone}",
                    "PHONE": deal_fields["PHONE"],
                }
            },
        )
        if contact_result is None or not contact_result.get("result"):
            return None

        contact_id = int(contact_result["result"])
        return contact_id

    @staticmethod
    def _extract_phone(fields: Dict[str, Any]) -> str:
        for item in fields.get("PHONE", []):
            phone = str(item.get("VALUE") or "").strip()
            if phone:
                return phone
        return ""

    @staticmethod
    def _method_url(webhook_url: str, method: str) -> str:
        """Replaces the REST method while retaining the incoming webhook base path."""
        return f"{webhook_url.rsplit('/', 1)[0]}/{method}.json"

    async def _post_json(self, url, payload):
        from services.transport import request_write

        async with httpx.AsyncClient(
            timeout=self.timeout, follow_redirects=False
        ) as client:
            response = await request_write(client, "POST", url, json=payload)
            try:
                result = response.json()
            except ValueError:
                raise DeliveryUncertain("invalid_bitrix_response") from None
            if not isinstance(result, dict):
                raise DeliveryUncertain("invalid_bitrix_response")
            if result.get("error"):
                return None
            if "result" not in result:
                raise DeliveryUncertain("invalid_bitrix_response")
            return result
