from collections import Counter
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from admin.app import seed
from database.database import Database
from database.models import Delivery
from services.demo import DemoChecko, DemoDestinations, DemoSheets
from services.errors import DeliveryError, DeliveryUncertain
from services.orchestrator import Orchestrator


@pytest.fixture
async def pipeline(tmp_path):
    db = Database("sqlite+aiosqlite:///" + str(tmp_path / "test.db"))
    await db.initialize()
    await seed(db)
    sheets = DemoSheets()
    destinations = DemoDestinations(sheets)
    runner = Orchestrator(db, sheets, destinations, DemoChecko())
    yield SimpleNamespace(
        db=db, sheets=sheets, destinations=destinations, runner=runner
    )
    await db.close()


async def records(p):
    async with p.db.sessions() as session:
        return (await session.scalars(select(Delivery).order_by(Delivery.id))).all()


@pytest.mark.asyncio
async def test_partial_failure_retries_only_failed_destination(pipeline):
    p = pipeline
    result = await p.runner.run()
    assert (result["sent"], result["failed"], result["marked"]) == (23, 1, 5)
    assert Counter(d.status for d in await records(p)) == {"sent": 23, "failed": 1}
    result = await p.runner.run()
    assert (result["sent"], result["marked"]) == (1, 1)
    assert len(p.destinations.calls) == 25
    assert sum(d.attempts for d in await records(p)) == 25
    assert len(p.sheets.exports) == 24
    await p.runner.run()
    assert len(p.destinations.calls) == 25


@pytest.mark.asyncio
async def test_source_mark_failure_does_not_repeat_deliveries(pipeline):
    p = pipeline
    original = p.sheets.mark

    async def fail(*args):
        raise DeliveryError("source_mark_failed")

    p.sheets.mark = fail
    result = await p.runner.run()
    assert result["source_errors"] == 1
    p.sheets.mark = original
    await p.runner.run()
    assert len(p.destinations.calls) == 25
    assert all(row["Обработано"] == "Да" for row in p.sheets.rows)


@pytest.mark.asyncio
async def test_uncertain_write_is_never_retried_automatically(pipeline):
    p = pipeline
    real_send = p.destinations.send

    async def ambiguous(route, leads, organizations):
        if route.kind == "google_sheet":
            raise DeliveryUncertain("network_outcome_unknown")
        return await real_send(route, leads, organizations)

    p.destinations.send = ambiguous
    result = await p.runner.run()
    assert result["uncertain"] == 6
    p.destinations.send = real_send
    await p.runner.run()
    assert not any(export["route"].startswith("Google") for export in p.sheets.exports)
    assert Counter(d.status for d in await records(p))["uncertain"] == 6
    assert not any(row["Обработано"] for row in p.sheets.rows)


@pytest.mark.asyncio
async def test_interrupted_attempt_is_recovered_as_uncertain(pipeline):
    p = pipeline
    async with p.db.sessions() as session:
        session.add(
            Delivery(
                source_id=1,
                route_id=1,
                lead_key="interrupted",
                phone_mask="7•••001",
                status="sending",
                attempts=1,
            )
        )
        await session.commit()
    await p.runner.recover()
    items = await records(p)
    assert items[0].status == "uncertain"
    assert items[0].error == "interrupted_delivery"


@pytest.mark.asyncio
async def test_checko_uses_input_inn_and_caches_within_run(pipeline):
    p = pipeline
    seen = []

    async def lookup(inn):
        seen.append(inn)
        return {"inn": inn, "name": "ООО Пример"}

    p.runner.checko.lookup = lookup
    await p.runner.run()
    assert seen == ["0000000000"]
    bitrix = [e for e in p.sheets.exports if e["route"].startswith("Bitrix")]
    assert len(bitrix) == 6
    assert all(e["organization"]["inn"] == "0000000000" for e in bitrix)
    assert all(
        e["organization"] is None
        for e in p.sheets.exports
        if not e["route"].startswith("Bitrix")
    )


@pytest.mark.asyncio
async def test_missing_inn_blocks_only_checko_route(pipeline):
    p = pipeline
    p.sheets.rows[0]["ИНН"] = ""
    await p.runner.run()
    failed = [d for d in await records(p) if d.error == "inn_required"]
    assert len(failed) == 1
    assert failed[0].route_id == 2
    assert len(await records(p)) == 24


@pytest.mark.asyncio
async def test_reordering_rows_keeps_delivery_identity(pipeline):
    p = pipeline
    await p.runner.run()
    p.sheets.rows.reverse()
    await p.runner.run()
    assert len(await records(p)) == 24
    assert len(p.destinations.calls) == 25
    assert all(row["Обработано"] == "Да" for row in p.sheets.rows)


@pytest.mark.asyncio
async def test_overlapping_run_is_rejected(pipeline):
    p = pipeline
    async with p.runner.lock:
        assert await p.runner.run() == {"busy": True}
    assert not await records(p)
