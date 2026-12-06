"""Acceso asíncrono acotado a las transacciones existentes de inventario."""

import asyncio
import sqlite3


async def storage_call(function, *args, **kwargs):
    # Cada operación abre/cierra su conexión y revierte si falla. Nunca reintenta
    # HTTP ni Telegram. Espera al hilo incluso al cancelar para no fugar conexiones.
    for attempt in range(4):
        worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            try:
                await worker
            finally:
                raise
        except sqlite3.OperationalError as error:
            code = getattr(error, 'sqlite_errorcode', 0) or 0
            busy = (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
            if not busy and 'locked' not in str(error).lower() and 'busy' not in str(error).lower():
                raise
            if attempt == 3:
                raise
            await asyncio.sleep(0.05 * 2**attempt)
