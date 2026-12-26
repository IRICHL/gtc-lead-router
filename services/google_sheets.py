import asyncio
import gspread
from services.errors import DeliveryError, DeliveryUncertain


class GoogleSheets:
    """All blocking SDK calls run outside the event loop. Output writes use RAW."""

    def __init__(self, credentials_file):
        self.credentials_file = credentials_file

    def _worksheet(self, sheet_id, title):
        client = gspread.service_account(filename=self.credentials_file)
        return client.open_by_key(sheet_id).worksheet(title)

    async def read(self, source):
        try:

            def fetch():
                values = self._worksheet(
                    source.sheet_id, source.worksheet
                ).get_all_values()
                if not values:
                    return []
                headers = values[0]
                if len(headers) != len(set(headers)) or not {
                    "Номер",
                    "Обработано",
                } <= set(headers):
                    raise DeliveryError("source_headers_invalid")
                return [dict(zip(headers, row)) for row in values[1:]]

            return await asyncio.to_thread(fetch)
        except DeliveryError:
            raise
        except Exception:
            raise DeliveryError("source_read_failed") from None

    async def append(self, config, rows):
        try:

            def write():
                ws = self._worksheet(
                    config["sheet_id"], config.get("worksheet", "Лиды")
                )
                ws.append_rows(rows, value_input_option="RAW")

            await asyncio.to_thread(write)
        except Exception:
            raise DeliveryUncertain("sheet_write_outcome_unknown") from None

    async def mark(self, source, row_indices):
        try:

            def update():
                ws = self._worksheet(source.sheet_id, source.worksheet)
                headers = ws.row_values(1)
                col = headers.index("Обработано") + 1
                updates = [
                    {"range": gspread.utils.rowcol_to_a1(row, col), "values": [["Да"]]}
                    for row in row_indices
                ]
                ws.batch_update(updates, value_input_option="RAW")

            if row_indices:
                await asyncio.to_thread(update)
        except Exception:
            raise DeliveryError("source_mark_failed") from None
