from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import re


@dataclass(frozen=True)
class Lead:
    key: str
    phone: str
    project: str
    date: str
    inn: str
    row: int

    @property
    def masked_phone(self):
        return self.phone[:1] + "•••••••" + self.phone[-3:]


def normalize(row, index):
    raw_phone = str(row.get("Номер", "")).strip()
    if not re.fullmatch(r"[+\d()\s-]+", raw_phone):
        raise ValueError("invalid_phone")
    phone = re.sub(r"\D", "", raw_phone)
    if len(phone) == 10:
        phone = "7" + phone
    if len(phone) == 11 and phone.startswith("8"):
        phone = "7" + phone[1:]
    if len(phone) != 11 or not phone.startswith("7"):
        raise ValueError("invalid_phone")
    date = str(row.get("Дата", "")).strip()
    if date:
        parsed = None
        for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(date, fmt).isoformat()
                break
            except ValueError:
                pass
        if parsed is None:
            try:
                parsed = datetime.fromisoformat(date).isoformat()
            except ValueError:
                raise ValueError("invalid_date") from None
        date = parsed
    project = str(row.get("Проект", "")).strip()
    inn = re.sub(r"\D", "", str(row.get("ИНН", "")))
    if inn and len(inn) not in (10, 12):
        raise ValueError("invalid_inn")
    identity = str(row.get("ID", "")).strip() or json.dumps(
        [phone, date, project], ensure_ascii=False
    )
    key = hashlib.sha256(identity.encode()).hexdigest()
    return Lead(key, phone, project, date, inn, index)


def processed(row):
    return str(row.get("Обработано", "")).strip().lower() in {"да", "yes", "true", "1"}
