import json
import httpx
from services.bitrix_service import BitrixService
from services.transport import request_write
from services.errors import DeliveryError, DeliveryUncertain


def payload(lead, config, organization=None):
    title = config.get("source_name") or lead.project or "Входящий лид"
    comments = "Источник: " + title
    if organization:
        comments += "\nОрганизация: " + json.dumps(organization, ensure_ascii=False)
    fields = {
        "TITLE": title,
        "PHONE": [{"VALUE": "+" + lead.phone, "VALUE_TYPE": "WORK"}],
        "COMMENTS": comments,
    }
    if config.get("entity") == "deal":
        fields.update(
            CATEGORY_ID=int(config["category_id"]), STAGE_ID=config["stage_id"]
        )
    else:
        fields["STATUS_ID"] = "NEW"
    return {"fields": fields, "params": {}}


class Destinations:
    def __init__(self, settings, sheets):
        self.settings = settings
        self.sheets = sheets

    async def send(self, route, leads, organizations):
        config = route.config
        if route.kind == "google_sheet":
            rows = [
                [
                    "+" + lead.phone,
                    lead.date,
                    lead.project,
                    lead.inn,
                    json.dumps(organizations.get(lead.key, {}), ensure_ascii=False),
                ]
                for lead in leads
            ]
            await self.sheets.append(config, rows)
            return ["sent"] * len(leads)
        # CRM calls are delivered individually by the orchestrator.
        lead = leads[0]
        data = payload(lead, config, organizations.get(lead.key))
        if route.kind == "bitrix":
            if not await BitrixService().send_lead(self.settings.bitrix_webhook, data):
                raise DeliveryError("bitrix_rejected")
            return ["sent"]
        async with httpx.AsyncClient(timeout=25, follow_redirects=False) as client:
            if route.kind == "recrutcrm":
                # Preserve the inbound-leads contract from the source project.
                data["fields"].pop("STATUS_ID", None)
                response = await request_write(
                    client,
                    "POST",
                    self.settings.recrutcrm_url,
                    headers={"X-Rop-Lead-Api-Key": self.settings.recrutcrm_api_key},
                    json=data,
                )
                if response.status_code == 409:
                    return ["duplicate"]
                try:
                    result = response.json()
                except ValueError:
                    raise DeliveryUncertain("invalid_destination_response") from None
                if result.get("error"):
                    raise DeliveryError("recrutcrm_rejected")
                return ["sent"]
            if route.kind == "callresult":
                params = {
                    "type": config.get("type", "lead"),
                    "phone": lead.phone,
                    "name": data["fields"]["TITLE"],
                }
                params.update(
                    {
                        k: str(config[k])
                        for k in ("utm_source", "utm_medium", "utm_campaign")
                        if k in config
                    }
                )
                response = await request_write(
                    client, "GET", self.settings.callresult_url, params=params
                )
                if response.status_code == 409:
                    raise DeliveryError("callresult_rejected")
                return ["sent"]
        raise DeliveryError("unknown_destination")
