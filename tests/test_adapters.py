from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
import pytest
from services.bitrix_service import BitrixService
from services.checko_service import CheckoService
from services.destinations import Destinations, payload
from services.errors import DeliveryError, DeliveryUncertain
from services.normalizer import normalize
from services.transport import request_write

ROW = {
    "ID": "test-1",
    "Номер": "+7 (000) 000-00-01",
    "Дата": "15.01.2026 10:30:45",
    "Проект": "Пример",
    "ИНН": "0000000000",
}


def test_normalization_preserves_time_and_leading_zero_inn():
    lead = normalize(ROW, 2)
    assert lead.phone == "70000000001"
    assert lead.date == "2026-01-15T10:30:45"
    assert lead.inn == "0000000000"
    assert normalize(dict(ROW, Номер="8 000 000 00 01"), 4).key == lead.key


@pytest.mark.parametrize("phone", ["123", "", "bad data", "/inn 0000000000"])
def test_invalid_phone_rejected(phone):
    with pytest.raises(ValueError):
        normalize(dict(ROW, Номер=phone), 2)


@pytest.mark.asyncio
async def test_bitrix_deal_reuses_existing_contact():
    service = BitrixService()
    service._post_json = AsyncMock(
        side_effect=[{"result": {"CONTACT": [41]}}, {"result": 99}]
    )
    data = payload(
        normalize(ROW, 2), {"entity": "deal", "category_id": 1, "stage_id": "C1:NEW"}
    )
    assert await service.send_lead(
        "https://crm.example/rest/demo/crm.deal.add.json", data
    )
    calls = service._post_json.call_args_list
    assert calls[0].args[0].endswith("crm.duplicate.findbycomm.json")
    assert calls[1].args[1]["fields"]["CONTACT_ID"] == 41
    assert "PHONE" not in calls[1].args[1]["fields"]
    assert "PHONE" in data["fields"]


@pytest.mark.asyncio
async def test_bitrix_deal_creates_missing_contact():
    service = BitrixService()
    service._post_json = AsyncMock(
        side_effect=[{"result": {}}, {"result": 42}, {"result": 100}]
    )
    data = payload(
        normalize(ROW, 2), {"entity": "deal", "category_id": 0, "stage_id": "NEW"}
    )
    assert await service.send_lead(
        "https://crm.example/rest/demo/crm.deal.add.json", data
    )
    assert service._post_json.call_args_list[1].args[0].endswith("crm.contact.add.json")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected",
    [(400, DeliveryError), (500, DeliveryUncertain), (408, DeliveryUncertain)],
)
async def test_write_failures_are_classified_without_response_secrets(status, expected):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(status, text="sensitive server body")
        )
    ) as client:
        with pytest.raises(expected) as info:
            await request_write(
                client,
                "POST",
                "https://crm.example/secret-path",
                json={"phone": "70000000001"},
            )
        assert "secret" not in str(info.value)
        assert "70000000001" not in str(info.value)


@pytest.mark.asyncio
async def test_read_timeout_on_write_requires_reconciliation():
    def timeout(request):
        raise httpx.ReadTimeout("sensitive URL", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        with pytest.raises(DeliveryUncertain):
            await request_write(client, "POST", "https://crm.example/api")


@pytest.mark.asyncio
async def test_checko_company_mapping_and_inn_query():
    def respond(request):
        assert request.url.params["inn"] == "0000000000"
        assert request.url.path.endswith("company")
        return httpx.Response(
            200,
            json={
                "data": {
                    "НаимПолн": "ООО Пример",
                    "Статус": {"Наим": "Действует"},
                    "ЮрАдрес": {"АдресРФ": "Демо"},
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await CheckoService("test-only", client).lookup("0000000000")
        assert result["name"] == "ООО Пример"
        assert result["address"] == "Демо"


@pytest.mark.asyncio
async def test_recrutcrm_contract_and_duplicate():
    async def write(client, method, url, **kwargs):
        assert method == "POST"
        assert kwargs["headers"] == {"X-Rop-Lead-Api-Key": "test-only"}
        assert kwargs["json"]["fields"]["PHONE"][0]["VALUE"] == "+70000000001"
        assert kwargs["json"]["params"] == {}
        return httpx.Response(409)

    settings = SimpleNamespace(
        recrutcrm_url="https://crm.example/inbound-leads", recrutcrm_api_key="test-only"
    )
    route = SimpleNamespace(kind="recrutcrm", config={})
    with patch("services.destinations.request_write", write):
        assert await Destinations(settings, None).send(
            route, [normalize(ROW, 2)], {}
        ) == ["duplicate"]


@pytest.mark.asyncio
async def test_google_sheet_batch_uses_raw_values():
    from services.google_sheets import GoogleSheets

    sheets = GoogleSheets("not-used.json")
    worksheet = SimpleNamespace(append_rows=lambda rows, **kw: calls.append((rows, kw)))
    calls = []
    sheets._worksheet = lambda *_: worksheet
    await sheets.append({"sheet_id": "test-output"}, [["+70000000001", "=SUM(1,2)"]])
    assert calls[0][1] == {"value_input_option": "RAW"}
