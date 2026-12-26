import asyncio
from datetime import datetime, timezone
from sqlalchemy import select, update
from database.models import Source, Route, Delivery
from services.normalizer import normalize, processed
from services.errors import DeliveryError, DeliveryUncertain

DONE = {"sent", "duplicate"}


class Orchestrator:
    def __init__(self, database, sheets, destinations, checko):
        self.database, self.sheets = database, sheets
        self.destinations, self.checko = destinations, checko
        self.lock = asyncio.Lock()
        self.last_run = None

    async def recover(self):
        async with self.database.sessions() as session:
            await session.execute(
                update(Delivery)
                .where(Delivery.status == "sending")
                .values(status="uncertain", error="interrupted_delivery")
            )
            await session.commit()

    async def run(self):
        if self.lock.locked():
            return {"busy": True}
        async with self.lock:
            summary = {
                "sent": 0,
                "failed": 0,
                "uncertain": 0,
                "invalid": 0,
                "marked": 0,
                "source_errors": 0,
                "finished_at": "",
            }
            organizations = {}
            async with self.database.sessions() as session:
                sources = (
                    await session.scalars(select(Source).where(Source.active.is_(True)))
                ).all()
                for source in sources:
                    routes = (
                        await session.scalars(
                            select(Route).where(
                                Route.source_id == source.id, Route.active.is_(True)
                            )
                        )
                    ).all()
                    if not routes:
                        continue
                    try:
                        rows = await self.sheets.read(source)
                    except DeliveryError:
                        summary["source_errors"] += 1
                        continue
                    leads = []
                    seen = set()
                    for index, row in enumerate(rows, 2):
                        if processed(row):
                            continue
                        try:
                            lead = normalize(row, index)
                        except ValueError:
                            summary["invalid"] += 1
                            continue
                        if lead.key in seen:
                            summary["invalid"] += 1
                            continue
                        seen.add(lead.key)
                        leads.append(lead)
                    records = {}
                    for lead in leads:
                        for route in routes:
                            delivery = await session.scalar(
                                select(Delivery).where(
                                    Delivery.source_id == source.id,
                                    Delivery.lead_key == lead.key,
                                    Delivery.route_id == route.id,
                                )
                            )
                            if delivery is None:
                                delivery = Delivery(
                                    source_id=source.id,
                                    lead_key=lead.key,
                                    route_id=route.id,
                                    phone_mask=lead.masked_phone,
                                    status="pending",
                                    attempts=0,
                                    error="",
                                )
                                session.add(delivery)
                            records[lead.key, route.id] = delivery
                    await session.commit()
                    for route in routes:
                        ready = []
                        for lead in leads:
                            delivery = records[lead.key, route.id]
                            if (
                                delivery.status in DONE
                                or delivery.status == "uncertain"
                            ):
                                continue
                            if route.checko:
                                try:
                                    if not lead.inn:
                                        raise DeliveryError("inn_required")
                                    if lead.inn not in organizations:
                                        organizations[lead.inn] = (
                                            await self.checko.lookup(lead.inn)
                                        )
                                except DeliveryError as error:
                                    delivery.status, delivery.error = "failed", str(
                                        error
                                    )
                                    summary["failed"] += 1
                                    continue
                            ready.append(lead)
                        await session.commit()
                        batches = (
                            [ready]
                            if route.kind == "google_sheet"
                            else [[lead] for lead in ready]
                        )
                        for batch in batches:
                            if not batch:
                                continue
                            entries = [records[lead.key, route.id] for lead in batch]
                            for entry in entries:
                                entry.status, entry.error = "sending", ""
                                entry.attempts += 1
                                entry.updated_at = datetime.now(timezone.utc)
                            # Commit the attempt BEFORE the external side effect.
                            await session.commit()
                            try:
                                orgs = {
                                    lead.key: organizations[lead.inn]
                                    for lead in batch
                                    if route.checko and lead.inn in organizations
                                }
                                states = await self.destinations.send(
                                    route, batch, orgs
                                )
                                if len(states) != len(batch) or any(
                                    state not in DONE for state in states
                                ):
                                    raise DeliveryUncertain(
                                        "invalid_delivery_acknowledgement"
                                    )
                            except DeliveryUncertain as error:
                                states = ["uncertain"] * len(batch)
                                for entry in entries:
                                    entry.error = str(error)
                            except DeliveryError as error:
                                states = ["failed"] * len(batch)
                                for entry in entries:
                                    entry.error = str(error)
                            except Exception:
                                # Unexpected adapter failure may follow a successful external write.
                                states = ["uncertain"] * len(batch)
                                for entry in entries:
                                    entry.error = "unexpected_outcome_unknown"
                            for entry, state in zip(entries, states):
                                entry.status = state
                                summary["sent" if state in DONE else state] += 1
                            await session.commit()
                    completed = [
                        lead.row
                        for lead in leads
                        if all(
                            records[lead.key, route.id].status in DONE
                            for route in routes
                        )
                    ]
                    try:
                        await self.sheets.mark(source, completed)
                        summary["marked"] += len(completed)
                    except DeliveryError:
                        summary["source_errors"] += 1
            summary["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.last_run = summary
            return summary
