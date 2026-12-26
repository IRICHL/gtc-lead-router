from typing import Literal
from pydantic import BaseModel, Field, model_validator


class SourceInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    sheet_id: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z0-9_-]+$")
    worksheet: str = Field(default="Лиды", min_length=1, max_length=100)
    active: bool = True


class RouteInput(BaseModel):
    source_id: int
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["google_sheet", "bitrix", "recrutcrm", "callresult"]
    active: bool = True
    checko: bool = False
    config: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_config(self):
        allowed = {
            "sheet_id",
            "worksheet",
            "entity",
            "category_id",
            "stage_id",
            "source_name",
            "type",
            "utm_source",
            "utm_medium",
            "utm_campaign",
        }
        if set(self.config) - allowed:
            raise ValueError(
                "Unknown configuration keys; credentials belong in environment variables"
            )
        if any(
            not isinstance(value, (str, int)) or len(str(value)) > 200
            for value in self.config.values()
        ):
            raise ValueError("Configuration values must be short strings or integers")
        if self.kind == "google_sheet" and not self.config.get("sheet_id"):
            raise ValueError("Google Sheets destination needs sheet_id")
        if self.kind == "bitrix" and self.config.get("entity", "lead") not in {
            "lead",
            "deal",
        }:
            raise ValueError("Bitrix entity must be lead or deal")
        if self.kind == "bitrix" and self.config.get("entity") == "deal":
            if (
                not self.config.get("stage_id")
                or not str(self.config.get("category_id", "")).isdigit()
            ):
                raise ValueError("A deal needs category_id and stage_id")
        return self
