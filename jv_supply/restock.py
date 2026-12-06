"""Restock periódico dentro del único proceso del bot; desactivado por defecto."""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, LinkPreviewOptions
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError

from .catalog import Product
from .catalog_media import CatalogImage
from .catalog_service import CatalogItem, CatalogService
from .catalog_ui import text_size
from .config import Settings
from .providers.base import CatalogProvider, ProviderError, ProviderRateLimited
from .restock_store import SEND_INTERVAL_SECONDS, RestockStore, added_units, new_product_ready
from .restock_io import storage_call
from .i18n import tr
from .buttons import button as styled_button


logger = logging.getLogger(__name__)
MAX_SENDS_PER_CYCLE = 10
FRESH_SEND_WINDOW_SECONDS = 60
PRODUCT_BOT_USERNAME = "JVSupplyBot"


class RestockPublisher(Protocol):
    async def prepare(self, products: tuple[Product, ...], now: float) -> None: ...
    async def publish(self, events: list[dict], items: tuple[CatalogItem, ...], now: float) -> None: ...


class DeliveryStore(Protocol):
    def next_notification_at(self, channel: str) -> float: ...
    def claim_batch(self, event_ids: tuple[str, ...], channel: str, now: float) -> str | None: ...
    def finish_batch(self, batch: str, status: str, *, message_id: int | None = None,
                     retry_at: float = 0, code: str | None = None) -> None: ...


def units_text(value) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def announcement(item: CatalogItem, event: dict, *, private_chat: bool = False, language="es") -> tuple[str, InlineKeyboardMarkup]:
    added = added_units(event)
    product = item.product
    is_new = event["kind"] == "new"
    if (event.get("provider_id", item.provider_id) != item.provider_id
            or event["product_id"] != product.external_id or product.market_current is not True or product.stock is None
            or product.stock < 0 or not new_product_ready(event, product)
            or (not is_new and (added is None or product.stock <= 0))):
        raise ValueError("El aviso requiere un evento y stock actual verificados.")
    price = ("$" if item.sale_price.currency == "USD" else "") + str(item.sale_price)
    heading = tr(language,"NUEVO PRODUCTO") if is_new else "RESTOCK"
    addition = "" if is_new else tr(language,"➕ Añadidas: {units}", units=units_text(added)) + "\n"
    text = (f"JV SUPPLY | {heading}\n\n{product.name}\n\n"
            f"{addition}" + tr(language,"Stock actual: {stock}", stock=units_text(product.stock)) + "\n" + tr(language,"Precio: {price}", price=price))
    button = (styled_button("Buy Now", callback_data=f"catalog:show:{item.key}", style="success") if private_chat else
              styled_button("Buy Now", url=f"https://t.me/{PRODUCT_BOT_USERNAME}?start=restock_{item.key}", style="success"))
    markup = InlineKeyboardMarkup([[button]])
    return text, markup


class RestockAnnouncer:
    def __init__(self, store: DeliveryStore, bot: object, channel: str,
                 image: Callable[[Product], Awaitable[CatalogImage | None]], *,
                 private_chat: bool = False,
                 language="es",
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.store, self.bot, self.channel, self.image = store, bot, channel, image
        self.private_chat = private_chat
        self.language = language
        self.clock, self.sleep = clock, sleep

    async def prepare(self, products: tuple[Product, ...], now: float) -> None:
        """Punto de extensión para destinos; no modifica la detección existente."""

    async def publish(self, events: list[dict], items: tuple[CatalogItem, ...], now: float) -> None:
        """Cola individual: máximo diez envíos con la misma respuesta fresca."""
        by_id = {item.product.external_id: item for item in items}
        for event in events[:MAX_SENDS_PER_CYCLE]:
            if not 0 <= self.clock() - now < FRESH_SEND_WINDOW_SECONDS:
                return
            due = await storage_call(self.store.next_notification_at, self.channel)
            delay = max(0, due - self.clock())
            if delay > SEND_INTERVAL_SECONDS or self.clock() + delay - now >= FRESH_SEND_WINDOW_SECONDS:
                return
            if delay:
                await self.sleep(delay)
            item = by_id.get(event["product_id"])
            if (item is None or item.product.market_current is not True or item.product.stock is None
                    or item.product.stock < 0 or not new_product_ready(event, item.product) or (event["kind"] != "new" and
                    (item.product.stock <= 0 or added_units(event) is None))):
                continue
            text, markup = announcement(item, event, private_chat=self.private_chat, language=self.language)
            try:
                async with asyncio.timeout(10):
                    asset = await self.image(item.product)
            except Exception:
                # La imagen es opcional; nunca perder un evento por este recurso.
                logger.warning('[RESTOCK] Imagen no disponible | Se conserva aviso de texto')
                asset = None
            if asset is not None and text_size(text) > 1024:
                asset = None
            attempt_at = self.clock()
            if not 0 <= attempt_at - now < FRESH_SEND_WINDOW_SECONDS:
                return
            batch = await storage_call(self.store.claim_batch, (event["id"],), self.channel, attempt_at)
            if batch is None:
                return
            if text_size(text) > 4096:
                await storage_call(self.store.finish_batch, batch, "failed", code="message_too_long")
                continue
            if not await self._send(batch, text, markup, asset, attempt_at):
                return

    async def _send(self, batch: str, text: str, markup: InlineKeyboardMarkup,
                    asset: CatalogImage | None, now: float) -> bool:
        channel = int(self.channel) if self.channel.lstrip("-").isdigit() else self.channel
        try:
            async with asyncio.timeout(30):
                if asset is not None:
                    result = await self.bot.send_photo(chat_id=channel, photo=InputFile(asset.data, filename="restock.jpg"),
                                                       caption=text, reply_markup=markup, parse_mode=None)
                else:
                    result = await self.bot.send_message(chat_id=channel, text=text, reply_markup=markup, parse_mode=None,
                                                         link_preview_options=LinkPreviewOptions(is_disabled=True))
        except RetryAfter as error:
            seconds = error.retry_after.total_seconds() if hasattr(error.retry_after, "total_seconds") else float(error.retry_after)
            await storage_call(self.store.finish_batch, batch, "retry", retry_at=max(now, self.clock()) + max(60, seconds), code="telegram_429")
            logger.warning("[RESTOCK] Telegram limitado (429) | Reintento en: %.0f s", max(60, seconds))
        except Forbidden:
            await storage_call(self.store.finish_batch, batch, "failed", code="telegram_forbidden")
            logger.warning("[RESTOCK] Entrega rechazada (403) | Destinatario no disponible")
        except BadRequest:
            await storage_call(self.store.finish_batch, batch, "failed", code="telegram_rejected")
            logger.warning("[RESTOCK] Entrega rechazada por Telegram | Sin reintento automático")
        except asyncio.CancelledError:
            await asyncio.shield(storage_call(self.store.finish_batch, batch, "uncertain", code="interrupted"))
            logger.warning("[RESTOCK] Envío interrumpido | Entrega sin confirmar; no se reenvía automáticamente")
            raise
        except NetworkError as error:
            if isinstance(error.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                await storage_call(self.store.finish_batch, batch, "retry", retry_at=max(now, self.clock()) + 60, code="connection_not_sent")
                logger.warning("[RESTOCK] Conexión de envío fallida | Reintento seguro en: 60 s")
            else:
                await storage_call(self.store.finish_batch, batch, "uncertain", code="delivery_unknown")
                logger.warning("[RESTOCK] Entrega sin confirmar | No se reenvía automáticamente")
        except (TelegramError, OSError, TimeoutError):
            # Telegram no ofrece una clave de idempotencia para sendMessage.
            # Un timeout puede ocurrir después de publicar: no reenviar a ciegas.
            await storage_call(self.store.finish_batch, batch, "uncertain", code="delivery_unknown")
            logger.warning("[RESTOCK] Entrega sin confirmar | No se reenvía automáticamente")
        else:
            await storage_call(self.store.finish_batch, batch, "sent", message_id=result.message_id)
            logger.info("[RESTOCK] Entrega confirmada por Telegram")
            return True
        return False


class RestockService:
    def __init__(self, settings: Settings, store: RestockStore, provider: CatalogProvider | None,
                 pricing: CatalogService, *, announcer: RestockPublisher | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        settings.validate_restock()
        self.settings, self.store, self.provider, self.pricing = settings, store, provider, pricing
        self.announcer, self.clock = announcer, clock
        self.task: asyncio.Task | None = None
        self.delivery_task: asyncio.Task | None = None
        self._latest = None
        self._delivery_wakeup = asyncio.Event()
        self._delivery_lock = asyncio.Lock()
        self._failures = 0
        self._query_started_at = None
        self.last_query_seconds = None
        self.last_outcome = None
        self.last_event_count = None
        self.metrics = {'api_seconds':0.0,'sync_seconds':0.0,'products':0,'cycles':0,'api_errors':0}
        self._lock = asyncio.Lock()
        self.provider_label = {"canboso": "Canboso", "bite_store": "Bite Store"}.get(store.provider_id, "Proveedor")

    async def run_once(self) -> bool:
        if not self.settings.restock_enabled or self.provider is None:
            return False
        async with self._lock:
            started = time.perf_counter()
            interval = max(self.settings.restock_interval, self.settings.canboso_timeout + 5)
            token = await storage_call(self.store.claim_poll, self.clock(), interval)
            if token is None:
                return False
            self._query_started_at = self.clock()
            self.last_outcome = 'querying'
            try:
                # Proveedor HTTP directo. Nunca CachedProvider ni LiveSnapshotCatalogProvider.
                api_started = time.perf_counter()
                try:
                    async with asyncio.timeout(max(65, self.settings.canboso_timeout + 5)):
                        products = await self.provider.products()
                finally:
                    self.last_query_seconds = time.perf_counter()-api_started
                self.metrics['api_seconds'] = time.perf_counter()-api_started
                verified_at = self.clock()
                recorded_events = await storage_call(self.store.record, token, products, verified_at)
                if recorded_events is None:
                    self.last_outcome = 'superseded'
                    return False
            except ProviderRateLimited as error:
                self._latest = None
                self.metrics['api_errors'] += int(not getattr(error,'local',False))
                delay = max(interval, error.retry_after)
                local = getattr(error, "local", False)
                code = "provider_cooldown" if local else "api_429"
                self.last_outcome = code
                if local:
                    self.last_query_seconds = None  # El cupo local no es una consulta HTTP.
                await storage_call(self.store.fail_poll, token, self.clock(), delay, code)
                if local:
                    logger.debug("[RESTOCK] Cupo local de %s ocupado | Reintento en: %.0f s", self.provider_label, delay)
                else:
                    logger.warning("[RESTOCK] %s limitado (429) | Reintento en: %.0f s | Respeta Retry-After", self.provider_label, delay)
                return False
            except (ProviderError, TimeoutError):
                self.last_outcome = 'api_error'
                self._latest = None
                self._failures += 1
                self.metrics['api_errors'] += 1
                delay = interval if self._failures <= 2 else max(interval,min(3600, interval*2**min(5,self._failures-2)*random.uniform(1,1.1)))
                await storage_call(self.store.fail_poll, token, self.clock(), delay, "api_error")
                logger.warning("[RESTOCK] Error de consulta a %s | Reintento en: %.0f s", self.provider_label, delay)
                return False
            except (ValueError, ArithmeticError):
                self.last_outcome = 'unverified_or_invalid'
                self._latest = None
                self.metrics['api_errors'] += 1
                await storage_call(self.store.fail_poll, token, self.clock(), interval, "unverified_or_invalid")
                logger.warning("[RESTOCK] Respuesta no verificable o inválida | Sin anuncios | Reintento en: %.0f s", interval)
                return False
            except asyncio.CancelledError:
                self.last_outcome = 'interrupted'
                raise
            except Exception:
                self.last_outcome = 'internal_error'
                self.metrics['api_errors'] += 1
                self._latest = None
                await storage_call(self.store.fail_poll, token, self.clock(), interval, "internal_error")
                logger.error("[RESTOCK] Error interno de consulta | Reintento en: %.0f s", interval)
                return False
            finally:
                self._query_started_at = None
            self._failures = 0
            self.last_outcome = 'success'
            self.last_event_count = recorded_events
            self._latest = (products, verified_at)
            self.metrics.update(sync_seconds=time.perf_counter()-started,products=len(products),cycles=self.metrics['cycles']+1)
            logger.debug("[RESTOCK] Consulta completada | Productos: %d | Proveedor: %s", len(products), self.store.provider_id)
            summary = await storage_call(self.store.cycle_statistics, verified_at)
            log = logger.info if summary["new_products"] or summary["restocks"] else logger.debug
            log("[RESTOCK] Productos nuevos: %d | Reposiciones: %d | Proveedor: %s", summary["new_products"], summary["restocks"], self.store.provider_id)
            if self.announcer is not None:
                if self.delivery_task is not None and not self.delivery_task.done():
                    self._delivery_wakeup.set()
                else:
                    # Mantiene run_once determinista para diagnóstico/pruebas.
                    await self.dispatch_once()
            summary = await storage_call(self.store.cycle_statistics, verified_at)
            log = logger.info if summary["sent"] else logger.debug
            log("[RESTOCK] Mensajes enviados: %d | Proveedor: %s", summary["sent"], self.store.provider_id)
            if summary["retry"] or summary["uncertain"] or summary["failed"]:
                logger.info("[RESTOCK] Entregas del ciclo | Reintentos: %d | Sin confirmar: %d | Rechazadas: %d",
                            summary["retry"], summary["uncertain"], summary["failed"])
            return True

    async def dispatch_once(self) -> bool:
        async with self._delivery_lock:
            snapshot = self._latest
            if snapshot is None or self.announcer is None or not self.settings.restock_enabled:
                return False
            products, verified_at = snapshot
            if not 0 <= self.clock()-verified_at < FRESH_SEND_WINDOW_SECONDS:
                return False
            events = await storage_call(self.store.pending,products,now=self.clock(),max_age=self.settings.restock_event_max_age,
                                        verified_at=verified_at)
            await self.announcer.prepare(products,self.clock())
            if not events:
                return False
            items = await self.pricing.price_products(self.store.provider_id,products)
            await self.announcer.publish(events,items,verified_at)
            return True

    async def _deliver(self) -> None:
        while True:
            await self._delivery_wakeup.wait()
            self._delivery_wakeup.clear()
            while True:
                try:
                    pending = await self.dispatch_once()
                except Exception:
                    logger.error('[RESTOCK] Error de cola | Estado persistido conservado; reintento sin repetir envíos confirmados')
                    pending = self._latest is not None and 0 <= self.clock()-self._latest[1] < FRESH_SEND_WINDOW_SECONDS
                if not pending:
                    break
                await asyncio.sleep(SEND_INTERVAL_SECONDS)

    async def _run(self) -> None:
        while True:
            try:
                await self.run_once()
                state = await storage_call(self.store.status)
                delay = state["sync"].get("next_poll", self.clock() + self.settings.restock_interval) - self.clock()
            except Exception:
                logger.error("[RESTOCK] Error interno del monitor | Reintento en: %d s", self.settings.restock_interval)
                delay = self.settings.restock_interval
            logger.debug("[RESTOCK] Próxima consulta en: %.0f s | Proveedor: %s", max(0, delay), self.store.provider_id)
            await asyncio.sleep(max(1, min(60, delay)))

    async def start(self) -> None:
        if not self.settings.restock_enabled:
            logger.info("[RESTOCK] Monitor desactivado por configuración")
            return
        if self.provider is None:
            logger.error("[RESTOCK] Monitor no iniciado | Proveedor no configurado")
            return
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run(), name="jv-supply-restock")
            if self.announcer is not None and (self.delivery_task is None or self.delivery_task.done()):
                self.delivery_task = asyncio.create_task(self._deliver(),name='jv-supply-restock-delivery')
            logger.info("[RESTOCK] Monitor iniciado | Proveedor: %s | Intervalo mínimo: %d s | Privadas: %s | Canal: %s", self.store.provider_id,
                        max(self.settings.restock_interval, self.settings.canboso_timeout + 5),
                        "activadas" if self.settings.restock_private_enabled else "desactivadas",
                        "activado" if self.settings.restock_channel_enabled else "desactivado")

    async def stop(self) -> None:
        had_task = self.task is not None
        tasks = tuple(task for task in (self.task,self.delivery_task) if task is not None)
        for task in tasks:
            task.cancel()
        if tasks:
            results = await asyncio.gather(*tasks,return_exceptions=True)
            if any(isinstance(result,Exception) for result in results):
                logger.error('[RESTOCK] Una tarea terminó con error | Recursos de ambas tareas cerrados')
        self.task = self.delivery_task = None
        if had_task:
            logger.info("[RESTOCK] Monitor detenido")
        self._latest = None

    async def diagnostics(self) -> dict:
        """Solo lectura: salud de tareas locales y marcas persistentes del monitor."""
        state = await storage_call(self.store.status)
        sync = state['sync']
        now = self.clock()
        task_error = None
        if not self.settings.restock_enabled:
            health = 'disabled'
        elif self.provider is None:
            health = 'unavailable'
        elif self.task is None or self.task.cancelled():
            health = 'stopped'
        elif self.task.done():
            error = self.task.exception()
            task_error = type(error).__name__ if error is not None else None
            health = 'failed' if error is not None else 'stopped'
        elif self._query_started_at is not None:
            budget = max(65,self.settings.canboso_timeout+5)+20
            health = 'overdue' if now-self._query_started_at > budget else 'querying'
        elif sync.get('last_attempt') is None:
            health = 'starting'
        elif now-sync.get('next_poll',now) > max(self.settings.restock_interval, self.settings.canboso_timeout+5)+20:
            health = 'overdue'
        else:
            health = 'waiting' if now < sync.get('next_poll',now) else 'running'
        delivery = ('stopped' if self.delivery_task is None or self.delivery_task.cancelled() else
                    'finished' if self.delivery_task.done() else 'running')
        counts = await storage_call(self.store.catalog_counts,now)
        return {'state':state,'health':health,'delivery':delivery,'task_error':task_error,'catalog':counts,
                'last_outcome':self.last_outcome,'query_seconds':self.last_query_seconds,
                'query_products':self.metrics['products'] if self.metrics['cycles'] else None,
                'new_events':self.last_event_count if self.last_outcome=='success' else None}

    async def status_text(self, language="es") -> str:
        diagnostic = await self.diagnostics()
        state = diagnostic['state']
        sync, events = state["sync"], state["events"]
        age = max(0,self.clock()-sync['last_success']) if sync.get('last_success') is not None else None
        age_label,products_label,errors_label = (('Inventory age','Locally registered products','API errors (process)') if language=='en'
                                                else ('Edad inventario','Productos registrados localmente','Errores API (proceso)'))
        metrics = (f"\n{age_label}: {int(age) if age is not None else '?'} s"
                   f"\n{products_label}: {state['inventory']['products']} · {errors_label}: {self.metrics['api_errors']}")
        labels = ({'disabled':'disabled','unavailable':'provider unavailable','stopped':'stopped','failed':'failed',
                   'starting':'starting','querying':'querying','overdue':'delayed; investigate','waiting':'waiting','running':'running'}
                  if language=='en' else
                  {'disabled':'desactivado','unavailable':'proveedor no disponible','stopped':'detenido','failed':'fallido',
                   'starting':'iniciando','querying':'consultando','overdue':'retrasado; revisar','waiting':'en espera','running':'activo'})
        duration = '?' if diagnostic['query_seconds'] is None else f"{diagnostic['query_seconds']:.3f} s"
        outcome = diagnostic['last_outcome'] or '?'
        if outcome=='success':
            outcome = (f"successful; new alerts: {diagnostic['new_events']}" if language=='en' else
                       f"exitosa; avisos nuevos: {diagnostic['new_events']}")
        updated = state['inventory']['latest_verified_at']
        stamp = datetime.fromtimestamp(updated,UTC).strftime('%Y-%m-%d %H:%M:%S UTC') if updated is not None else '?'
        if language=='en':
            metrics += (f"\nMonitor health: {labels[diagnostic['health']]}\nLast result: {outcome}"
                        f"\nLast coordinated query: {duration}\nLast query products: {diagnostic['query_products'] if diagnostic['query_products'] is not None else '?'}"
                        f"\nInventory last verified: {stamp}\nDelivery worker: {diagnostic['delivery']}")
        else:
            metrics += (f"\nSalud del monitor: {labels[diagnostic['health']]}\nÚltimo resultado: {outcome}"
                        f"\nÚltima consulta coordinada: {duration}\nProductos de última consulta: {diagnostic['query_products'] if diagnostic['query_products'] is not None else '?'}"
                        f"\nÚltima verificación del inventario: {stamp}\nTarea de envíos: {diagnostic['delivery']}")
        if diagnostic['task_error']:
            metrics += '\nError de tarea: '+diagnostic['task_error']
        counts = diagnostic['catalog']
        shown = lambda key: counts[key] if counts[key] is not None else '?'
        if language=='en':
            metrics += (f"\nLatest stored snapshot: {shown('received')} · Historical/absent: {shown('absent')}"
                        f"\nAvailable: {shown('available')} · Sold out: {shown('exhausted')} · Unknown stock: {shown('unknown')}"
                        f"\nSnapshot: {'recent' if counts['fresh'] else 'unverified/stale'} · API coverage: {counts['coverage']}")
        else:
            metrics += (f"\nÚltima fotografía guardada: {shown('received')} · Históricos/ausentes: {shown('absent')}"
                        f"\nDisponibles: {shown('available')} · Agotados: {shown('exhausted')} · Stock desconocido: {shown('unknown')}"
                        f"\nFotografía: {'reciente' if counts['fresh'] else 'sin verificar/desactualizada'} · Cobertura API: "
                        +('no registrada' if counts['coverage']=='not_recorded' else 'no verificada'))
        if language == "en":
            date_en = lambda value: datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if value is not None else "No queries"
            return (f"Automatic restock: {'enabled' if self.settings.restock_enabled else 'disabled'}\n"
                    f"Worker: {'running' if self.task is not None and not self.task.done() else 'stopped'}\n"
                    f"Minimum interval: {self.settings.restock_interval} seconds\n"
                    f"Initial baseline: {'established' if sync.get('initialized') else 'pending'}\n"
                    f"Last query: {date_en(sync.get('last_attempt'))}\nLast successful query: {date_en(sync.get('last_success'))}\n"
                    f"Next allowed query: {date_en(sync.get('next_poll'))}\nAPI status: {sync.get('last_error') or 'No recorded errors'}\n\n"
                    f"Detected events: {sum(events.values())}\nPending: {events.get('pending',0)} · Sent: {events.get('sent',0)}\n"
                    f"Unconfirmed: {events.get('sending',0)+events.get('uncertain',0)}\nRejected: {events.get('failed',0)} · Suppressed: {events.get('suppressed',0)}"+metrics)

        def date(value: float | None) -> str:
            return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if value is not None else "Sin consultas"

        errors = {"api_429": "API limitada; esperando Retry-After", "provider_cooldown": "Esperando cupo local del proveedor", "api_error": "Consulta API fallida",
                  "unverified_or_invalid": "Respuesta sin inventario verificable", "internal_error": "Error interno de sincronización"}
        return (f"Restock automático: {'activado' if self.settings.restock_enabled else 'desactivado'}\n"
                f"Tarea: {'en ejecución' if self.task is not None and not self.task.done() else 'detenida'}\n"
                f"Intervalo mínimo: {self.settings.restock_interval} segundos\n"
                f"Referencia inicial: {'establecida' if sync.get('initialized') else 'pendiente'}\n"
                f"Última consulta: {date(sync.get('last_attempt'))}\n"
                f"Última consulta exitosa: {date(sync.get('last_success'))}\n"
                f"Próxima consulta permitida: {date(sync.get('next_poll'))}\n"
                f"Estado API: {errors.get(sync.get('last_error'), 'Sin errores registrados')}\n\n"
                f"Eventos detectados: {sum(events.values())}\n"
                f"Pendientes: {events.get('pending', 0)} · Enviados: {events.get('sent', 0)}\n"
                f"Envíos sin confirmar: {events.get('sending', 0) + events.get('uncertain', 0)}\n"
                f"Rechazados: {events.get('failed', 0)} · Suprimidos: {events.get('suppressed', 0)}"+metrics)
