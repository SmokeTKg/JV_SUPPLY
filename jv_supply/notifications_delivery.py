"""Distribuye la cola existente sin repetir detección ni formato de avisos."""

import asyncio
import logging
import time
from collections.abc import Callable

from .notifications_store import NotificationStore
from .restock import FRESH_SEND_WINDOW_SECONDS, MAX_SENDS_PER_CYCLE, RestockAnnouncer
from .restock_store import SEND_INTERVAL_SECONDS
from .restock_io import storage_call
from .preferences import UserPreferences


logger = logging.getLogger(__name__)


class DeliveryAttempt:
    """Adaptador del remitente existente a una entrega evento/destinatario."""
    def __init__(self, store: NotificationStore, row: dict) -> None:
        self.store, self.row, self.claimed = store, row, False

    def next_notification_at(self, channel: str) -> float:
        return self.store.due(self.row["delivery_id"])

    def claim_batch(self, event_ids: tuple[str, ...], channel: str, now: float):
        if event_ids != (self.row["event_id"],) or channel != self.row["recipient_id"]:
            return None
        batch = self.store.claim(self.row["delivery_id"], now, verified_at=self.row.get('verified_at'))
        self.claimed = batch is not None
        return batch

    def finish_batch(self, batch: str, status: str, **kwargs) -> None:
        self.store.finish(batch, status, **kwargs)


class NotificationDispatcher:
    def __init__(self, store: NotificationStore, bot, image, *, clock: Callable[[], float] = time.time,
                 sleep=asyncio.sleep, concurrency: int = 1) -> None:
        if type(concurrency) is not int or not 1 <= concurrency <= 4:
            raise ValueError('Concurrencia de avisos inválida.')
        self.store, self.bot, self.image, self.clock, self.sleep = store, bot, image, clock, sleep
        self.concurrency = concurrency

    async def prepare(self, products: tuple, now: float) -> None:
        await storage_call(self.store.prepare, now)
        eligible = await storage_call(self.store.eligible_count, now) if self.store.settings.restock_private_enabled else 0
        logger.debug("[RESTOCK] Destinatarios elegibles: %d | Proveedor: %s", eligible, self.store.restock.provider_id)

    async def publish(self, events: list[dict], items: tuple, now: float) -> None:
        if not self.store.settings.restock_enabled:
            return
        by_event = {event["id"]: event for event in events if self.store.recent(event['created_at'],self.clock())}
        if not by_event:
            return  # Nada reciente: conservar la cola sin una ráfaga histórica.
        by_product = {item.product.external_id: item for item in items}
        rows = await storage_call(self.store.ready)
        if self.concurrency > 1:
            await self._publish_concurrent(rows,by_event,by_product,now)
            return
        attempts = 0
        for row in rows:
            if not 0 <= self.clock() - now < FRESH_SEND_WINDOW_SECONDS or attempts >= MAX_SENDS_PER_CYCLE:
                return
            if await storage_call(self.store.global_due) > self.clock() + SEND_INTERVAL_SECONDS:
                return
            enabled = (self.store.settings.restock_channel_enabled if row["recipient_kind"] == "channel"
                       else self.store.settings.restock_private_enabled)
            if not enabled or row["event_id"] not in by_event:
                continue
            if await storage_call(self.store.due, row["delivery_id"]) > self.clock() + SEND_INTERVAL_SECONDS:
                continue
            event = by_event[row["event_id"]]
            item = by_product.get(event["product_id"])
            if item is None:
                continue
            row['verified_at'] = now
            adapter = DeliveryAttempt(self.store, row)
            language = (await storage_call(UserPreferences(self.store.database).language, row["user_id"])
                        if row["recipient_kind"] == "private" else "es")
            sender = RestockAnnouncer(adapter, self.bot, row["recipient_id"], self.image,
                                      private_chat=row["recipient_kind"] == "private", language=language, clock=self.clock, sleep=self.sleep)
            await sender.publish([event], (item,), now)
            attempts += int(adapter.claimed)

    async def _publish_concurrent(self, rows, by_event, by_product, now):
        """Máximo cuatro envíos en curso, siempre con reservas SQLite espaciadas."""
        slots = asyncio.Semaphore(self.concurrency)
        async def deliver(row,event,item):
            async with slots:
                language = (await storage_call(UserPreferences(self.store.database).language,row['user_id'])
                            if row['recipient_kind']=='private' else 'es')
                sender = RestockAnnouncer(DeliveryAttempt(self.store,{**row,'verified_at':now}),self.bot,row['recipient_id'],
                    self.image,private_chat=row['recipient_kind']=='private',language=language,clock=self.clock,sleep=self.sleep)
                await sender.publish([event],(item,),now)
        scheduled = 0
        async with asyncio.TaskGroup() as group:
            for row in rows:
                if scheduled >= MAX_SENDS_PER_CYCLE or not 0 <= self.clock()-now < FRESH_SEND_WINDOW_SECONDS:
                    break
                enabled = self.store.settings.restock_channel_enabled if row['recipient_kind']=='channel' else self.store.settings.restock_private_enabled
                event = by_event.get(row['event_id'])
                item = by_product.get(event['product_id']) if event else None
                if not enabled or item is None:
                    continue
                if await storage_call(self.store.global_due) > self.clock()+SEND_INTERVAL_SECONDS:
                    break
                if await storage_call(self.store.due,row['delivery_id']) > self.clock()+SEND_INTERVAL_SECONDS:
                    continue
                group.create_task(deliver(row,event,item))
                scheduled += 1
                # No se incrementa el caudal por paralelizar usuarios lentos.
                await self.sleep(SEND_INTERVAL_SECONDS)
