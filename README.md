# JV Supply

**[Español](#español) · [English](#english)**

Bot de Telegram para una **tienda de productos digitales**: catálogo con precios calculados, billetera interna, cuentas de usuario, notificaciones de reposición y pagos en cripto (USDT BEP20, NOWPayments). Interfaz bilingüe (español/inglés).
*Telegram bot for a **digital-goods store**: priced catalog, internal wallet, user accounts, restock notifications and crypto payments (USDT BEP20, NOWPayments). Bilingual (Spanish/English) UI.*

> Proyecto de portafolio. Los pagos reales están **deshabilitados por diseño**: todo el flujo de cobro corre en modo DEMO/staging aislado y el repositorio no contiene credenciales, direcciones ni datos reales.
> *Portfolio project. Real payments are **disabled by design**: the whole payment flow runs in DEMO/isolated staging, and the repository contains no real credentials, addresses or data.*

---

# Español

## Qué hace

- **Catálogo** de productos digitales obtenido de proveedores por API, con **margen global configurable**, categorías, paginación, filtros Disponible/Agotado y fichas con secciones.
- **Billetera interna** con saldo, historial y solicitudes de recarga.
- **Pagos en USDT (BEP20)** con verificación on-chain por RPC (confirmaciones finalizadas) y **QR validado** contra la dirección configurada; integración con **NOWPayments** (IPN) en un entorno aislado de pruebas.
- **Telegram Stars** como método adicional de compra.
- **Avisos de reposición** a canal o a usuarios, con control de antigüedad de eventos.
- **Panel de administración** dentro del bot, con permisos por ID.
- **Interfaz en español e inglés**, con preferencia de idioma por usuario.

## Aspectos técnicos destacados

- **Seguridad por defecto:** toda bandera que active cobros, créditos o entregas reales está en `false` y el código rechaza activarlas sin una fase explícita; los secretos nunca se versionan (`.env` ignorado).
- **Dinero sin errores de coma flotante** (`money.py`), reconciliación de importes y atribución de pagos.
- **Entregas idempotentes** y órdenes con estados verificables.
- **Migraciones SQLite** aditivas e idempotentes.
- **~26 000 líneas de pruebas** frente a ~15 000 de código (85 archivos, *fixtures* sintéticos): **1 813 pruebas pasan**; 46 están pendientes de actualizar tras cambios posteriores en la interfaz.
- Scripts de operación para Windows y plantillas de despliegue (`deploy/`: servicio, Caddy, copias de seguridad programadas).
- 60 documentos de arquitectura, auditoría y operación en [`docs/`](docs/).

## Tecnología

Python 3.13 · `python-telegram-bot` · SQLite · `httpx` · Pillow / zxing-cpp (QR) · `unittest`/pytest · PowerShell · systemd + Caddy.

## Cómo ejecutarlo

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .
copy .env.example .env      # completar TELEGRAM_BOT_TOKEN y ADMIN_IDS
.\.venv\Scripts\python -m jv_supply
```

Pruebas: `pip install pytest` y `python -m pytest tests`. El historial detallado de cambios está en [`docs/HISTORIAL_DE_CAMBIOS.md`](docs/HISTORIAL_DE_CAMBIOS.md).

---

# English

## What it does

- **Catalog** of digital goods fetched from suppliers via API, with a **configurable global markup**, categories, pagination, Available/Sold-out filters and sectioned product pages.
- **Internal wallet** with balance, history and top-up requests.
- **USDT (BEP20) payments** with on-chain verification over RPC (finalized confirmations) and a **QR code validated** against the configured address; **NOWPayments** (IPN) integration in an isolated test environment.
- **Telegram Stars** as an extra purchase method.
- **Restock alerts** to a channel or to users, with event-age checks.
- **In-bot admin panel** with ID-based permissions.
- **Spanish and English UI**, with a per-user language preference.

## Highlights

- **Safe by default:** every flag that would enable real charges, credits or deliveries is `false`, and the code refuses to enable them without an explicit phase; secrets are never committed (`.env` is ignored).
- **No floating-point money bugs** (`money.py`), amount reconciliation and payment attribution.
- **Idempotent deliveries** and orders with verifiable states.
- **Additive, idempotent SQLite migrations.**
- **~26,000 lines of tests** vs ~15,000 of code (85 files, synthetic fixtures): **1,813 tests pass**; 46 are pending an update after later UI changes.
- Windows ops scripts and deployment templates (`deploy/`: service, Caddy, scheduled backups).
- 60 architecture, audit and operations documents in [`docs/`](docs/) (in Spanish).

## Tech

Python 3.13 · `python-telegram-bot` · SQLite · `httpx` · Pillow / zxing-cpp (QR) · `unittest`/pytest · PowerShell · systemd + Caddy.

## Run it

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .
copy .env.example .env      # set TELEGRAM_BOT_TOKEN and ADMIN_IDS
.\.venv\Scripts\python -m jv_supply
```

Tests: `pip install pytest` then `python -m pytest tests`.

---

MIT © SmokeTKg