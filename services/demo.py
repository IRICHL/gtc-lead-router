from services.errors import DeliveryError


class DemoSheets:
    def __init__(self):
        self.rows = [
            {
                "ID": f"demo-{i}",
                "Номер": f"7000000000{i}",
                "Дата": "2026-01-15 10:30:00",
                "Проект": "Демонстрационная кампания",
                "ИНН": "0000000000",
                "Обработано": "",
            }
            for i in range(1, 7)
        ]
        self.exports = []

    async def read(self, source):
        return [dict(row) for row in self.rows]

    async def mark(self, source, indices):
        for index in indices:
            self.rows[index - 2]["Обработано"] = "Да"


class DemoChecko:
    async def lookup(self, inn):
        return {
            "inn": inn,
            "name": "ООО Пример (синтетические данные)",
            "status": "Действует",
            "address": "Демо-адрес",
            "registry_number": "0000000000000",
        }


class DemoDestinations:
    def __init__(self, sheets):
        self.sheets = sheets
        self.failed_once = False
        self.calls = []

    async def send(self, route, leads, organizations):
        self.calls.extend((route.id, lead.key) for lead in leads)
        if route.kind == "callresult" and not self.failed_once:
            self.failed_once = True
            raise DeliveryError("demo_temporary_rejection")
        self.sheets.exports.extend(
            {
                "route": route.name,
                "lead": lead.masked_phone,
                "organization": organizations.get(lead.key),
            }
            for lead in leads
        )
        return ["sent"] * len(leads)
