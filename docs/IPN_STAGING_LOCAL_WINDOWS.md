# Receptor IPN local de staging — Windows

Preparado el 5 de noviembre de 2026. **Solo ensayo local; no se inició servidor,
túnel, polling, operación comercial ni tarea programada durante esta preparación.**

## Aislamiento implementado

- El lanzador usa `.venv\Scripts\python.exe -I -B` y un proceso independiente.
  Vacía el entorno del hijo y conserva únicamente variables básicas de Windows.
  No hereda claves, tokens, DATABASE_PATH, proxies, PYTHONPATH o banderas reales.
  Su directorio de trabajo es TEMP; no se carga `.env`.
- No utiliza la factory basada en variables comerciales. Configura directamente
  `ReceiverSettings` con API key vacía, todas las banderas reales falsas y un
  secreto **ficticio y público del fixture**, nunca una credencial comercial.
- `LocalStaging` crea un TemporaryDirectory propio fuera del proyecto y una
  SQLite nueva con nombre y marca exigidos por `ipn_server.py`. No acepta rutas
  de base, host, secretos o configuración financiera por argumentos.
- El receptor existente conserva firma HMAC SHA-512, límites de tamaño/plazo,
  transacciones, deduplicación y validación de contexto. Solo se publican
  `GET /healthz` y `POST /payments/nowpayments/ipn`; otras rutas no existen.
- Se siembra una sola factura ficticia para poder ensayar un POST válido.
  El esquema crea automáticamente una Wallet vacía para ese usuario sintético;
  no se crea crédito, débito, recibo financiero, pedido o purchase job.
- No se construyen clientes NOWPayments, RPC, Telegram, proveedores, conciliador
  o workers financieros. Un evento `finished` solo entra al inbox/cola temporal.
  El wake del receptor no tiene ningún consumidor financiero.
- Un audit hook adicional del hijo rechaza `.env`, otras SQLite y conexiones/DNS
  externos. Solo permite loopback para mecanismos internos de asyncio. No se
  instala al importar el módulo ni dentro del proceso de unittest.
- Escucha IPv4 únicamente en `127.0.0.1:8765`, un worker, sin WebSockets,
  reload, proxy headers ni access logs. En Windows reserva el socket de forma
  exclusiva; si está ocupado, falla sin buscar, detener o sustituir procesos.
- Los logs no imprimen cuerpos, firmas, mensajes arbitrarios o tracebacks. No
  contienen claves ni datos digitales de productos.

Estas son protecciones de aplicación y proceso, **no un sandbox de permisos de
Windows**: el hijo utiliza la cuenta actual. Si se exige aislamiento absoluto
ante una ejecución comprometida, hará falta una cuenta/entorno restringido que
no pueda leer datos comerciales. No se modificaron permisos ni ACL del proyecto.

El secreto del fixture está publicado en el código y **no identifica a
NOWPayments ni autoriza dinero real**. Nunca configurar esta URL o este secreto
en la cuenta comercial. No introducir claves reales en este proceso.

## 1. Comprobar dependencia sin abrir servidor ni base

En una terminal PowerShell de VS Code dedicada al IPN:

```powershell
Set-Location -LiteralPath 'C:\ruta\a\JV-Supply'
& .\scripts\Iniciar-IPN-Staging.ps1 -CheckOnly
```

Se reutiliza el extra `ipn-server` ya definido en `pyproject.toml`.
La inspección de archivos no encontró `uvicorn/__init__.py` en la carpeta habitual
de `.venv`; esto no sustituye una importación real. Si CheckOnly confirma que
falta Uvicorn, el propietario puede instalar el extra existente:

```powershell
& .\.venv\Scripts\python.exe -m pip install -e '.[ipn-server]'
```

No se instaló nada automáticamente. No iniciar `python -m jv_supply` para probar
el receptor y no usar `--env-file` ni el CLI comercial de inicialización.

## 2. Arrancar y detener desde VS Code

Terminal A, distinta de la del bot comercial:

```powershell
& .\scripts\Iniciar-IPN-Staging.ps1
```

Mantener abierta esa terminal. El mensaje inicial no sustituye el healthcheck.
Para detener, pulsar **Ctrl+C únicamente en la terminal A del IPN**. El lanzador
espera al hijo y su limpieza solo puede actuar sobre el proceso que creó.
No usar Stop-Process global ni detener Python por nombre.

La base temporal se elimina al terminar normalmente. Cada arranque comienza con
otra base vacía y su factura ficticia: no es recuperación persistente comercial.
Un cierre abrupto puede dejar un temporal con datos exclusivamente sintéticos;
no se implementa limpieza global ni se borran archivos comerciales.

## 3. Salud y POST firmado, sin Internet

Terminal B:

```powershell
Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/healthz' -Method Get -TimeoutSec 5 -MaximumRedirection 0 | Select-Object StatusCode, Content
```

Esperado: HTTP 200 y `READY_STAGING`. No es una confirmación de pago.

Ensayo completo del transporte local:

```powershell
& .\scripts\Probar-IPN-Staging.ps1
```

El script tiene destino loopback fijo y no admite URLs externas. Comprueba salud,
envía dos veces el mismo IPN sintético firmado y exige HTTP 200; después exige
HTTP 400 para una firma inválida. No imprime payload, firma o secreto.
El cuerpo usa importes como strings y claves en orden ASCII, compatibles con la
canonicalización del verificador existente. La prueba unitaria comprueba además
inbox único y ausencia de efectos financieros; dos HTTP 200 por sí solos no
demuestran una compra ni entrega.

No cambia el estado a paid, no consume la cola ni comunica con NOWPayments.
Para repetir con una factura limpia, detener y volver a iniciar solo el servidor
de staging, nunca el bot comercial.

## 4. Pruebas y resultados reales de esta preparación

Se añadieron **17 pruebas** en `tests/test_ipn_local_staging.py`: aislamiento de
base/entorno, salud, POST válido/duplicado/inválido, pago desconocido, rutas,
JSON/tamaño, sesiones separadas, guardias de archivos/SQLite/red, configuración
loopback, CheckOnly y saneamiento de logs. ASGI en memoria, SQLite temporal,
sin puertos ni servicios reales. Se conserva el esquema y su trigger de Wallet.

Comando focalizado, **50 métodos esperados** (17 nuevos + 33 existentes):

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_local_staging tests.test_ipn_server -v
```

Regresión adicional de integración:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_checkout_integration tests.test_ipn_delivery_e2e tests.test_complete_demo tests.test_ipn_server -v
```

Suite completa, **1,570 métodos definidos por recuento estático**:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

Resultado en Codex: Python devolvió «Acceso denegado» antes de unittest. **0 pruebas
Python ejecutadas en esta fase**; no se insistió. Sí pasaron el análisis sintáctico
PowerShell de ambos scripts, el control de orden ASCII/tipo string del fixture
PowerShell y el control léxico de tres archivos Python. Este último no equivale
a compilación. No se ejecutaron los scripts de arranque o de peticiones locales.

## 5. Archivos y siguiente fase

Archivos nuevos únicamente:

- `jv_supply/ipn_local_staging.py`: runtime temporal y configuración local.
- `scripts/run_ipn_staging_local.py`: bootstrap de Python aislado.
- `scripts/Iniciar-IPN-Staging.ps1`: proceso independiente con entorno filtrado.
- `scripts/Probar-IPN-Staging.ps1`: salud e IPN ficticio por loopback.
- `tests/test_ipn_local_staging.py`: 17 pruebas.
- `docs/IPN_STAGING_LOCAL_WINDOWS.md`: esta guía.

No se modifican el receptor/verificador existentes, `.env`, la base comercial,
restock, checkout, Wallet comercial, procesos activos o entregas inciertas.

**La exposición pública sigue pendiente.** Antes de autorizarla: resolver Python/
Uvicorn, obtener OK en las pruebas, comprobar escucha exclusiva loopback y
ejecutar salud/IPN local. No se ha ensayado este servidor en Windows desde Codex
ni certificado aislamiento de permisos del sistema operativo. Ninguna URL pública
se inventó o registró; no se ejecutó cloudflared ni se abrió el firewall.

Las opciones de configuración local se verificaron contra la documentación de
[Uvicorn](https://uvicorn.dev/settings/). Cloudflare describe sus
[Quick Tunnels](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)
como herramientas de desarrollo y prueba sin garantía de disponibilidad; esa
tecnología no habilita pagos ni sustituye estas comprobaciones. El comando del
túnel queda fuera de esta fase y no se ejecuta desde ningún script nuevo.
