# JV Supply

Pagos actuales: [Wallet y USDT (BEP20), ambos en DEMO](docs/PAGOS_USDT_BEP20.md).
La cantidad válida abre el selector de ambos métodos. Wallet conserva saldo,
historial y recargas BEP20. Binance Pay permanece fuera del checkout público.

Último ajuste: [Tienda disponible y separación estricta del stock](docs/TIENDA_STOCK_CONFIRMADO.md).
Tienda abre productos disponibles con página y filtro en el texto. Categorías se
abre al elegirla y conserva su cuadrícula completa. Los listados tienen diez
productos por página, flechas utilizables y solo filtros Disponible/Agotado.
Las fichas mantienen su cita original y el regreso a su categoría, filtro y página.

[Fichas con cita nativa, Buy Now y consulta de compra desactivada](docs/FICHAS_CON_CITA_Y_CONSULTA.md).
La descripción original aparece con los datos principales cuando cabe en Telegram;
la consulta de cantidad y resumen termina sin métodos de pago habilitados.

[Entrada de tienda y navegación contextual por categorías](docs/NAVEGACION_CATEGORIAS.md).
Explorar categorías y Ver todos los productos son elecciones explícitas; las categorías conservan su contexto.

[Descripciones originales completas y solo presentación visual](docs/DESCRIPCIONES_SIN_CAMBIOS.md).
Se conservan los callbacks antiguos de Ver detalles, con un único regreso a ficha.

[Los seis comandos nativos de Telegram](docs/COMANDOS_NATIVOS.md).
Se conservan el menú de BotFather, las vistas y la preferencia de idioma.

Revisión de [stock cero, publicación de novedades y organizador de detalles](docs/STOCK_Y_DETALLES.md).
Conserva la cola y las reposiciones; las novedades agotadas se registran sin envío.
El catálogo mantiene la [interfaz pública y navegación contextual](docs/INTERFAZ_PUBLICA_FINAL.md).

Interfaz actual: [tienda y cuenta bilingües](docs/TIENDA_BILINGUE.md), con menú de
cinco opciones, categorías, vista clásica con filtros, historial privado e idioma
persistente. Conserva SQLite 7 y 641 pruebas definidas. La suite
ampliada debe ejecutarse desde PowerShell antes de arrancar el código actualizado.

Ampliación a dos proveedores: [estado Canboso / Bite Store](docs/INTEGRACION_PROVEEDORES.md).
El adaptador de Bite Store recupera todas las páginas y conserva el precio efectivo
de la API, con el 30 % configurado. La última captura completa contiene 147 productos
de Bite Store y 124 de Canboso: 271 ofertas. La validación Python y el arranque con
el código actualizado deben completarse desde PowerShell; ver el documento enlazado.

La fase 4 añade [avisos privados automáticos de reposiciones y productos nuevos](docs/NOTIFICACIONES.md)
a los chats que envían `/start`, con información en Información y `/ayuda`, y comandos `/silenciar` y
`/reanudar`. No hay menú de suscripciones. El canal es opcional y los tres
interruptores de publicación permanecen desactivados por defecto.
La [migración de destinatarios antiguos](docs/DESTINATARIOS_ANTIGUOS.md) recupera
interacciones privadas anteriores sin pedir otro `/start`, respetando bajas y bloqueos.
La instalación actual mantiene detección y avisos privados activados. Consulta
[diagnóstico del monitor](docs/DIAGNOSTICO_RESTOCK.md) para reconocer sus registros.

La fase 3 incorpora restock automático, inicialmente desactivado con
`RESTOCK_ENABLED=false`. Consulta [configuración, funcionamiento y pruebas](docs/RESTOCK.md)
antes de habilitar publicaciones en un canal.

Base modular de un bot de Telegram para productos digitales. Fase 1: navegación,
registro de perfiles, esquema SQLite, precios y pruebas locales. No se aceptan
pagos, no se recargan saldos y no se compran productos. El catálogo de demostración
solo se usa en pruebas y en la comprobación local; no aparece como oferta comercial.

## Requisitos y preparación en Windows (PowerShell)

Se requiere Python 3.12 o superior. Con Python 3.13, comprueba `py -3.13 --version` antes de empezar.
Si Python no está instalado, instala una distribución oficial y vuelve a abrir
PowerShell. No es necesario instalar dependencias globalmente.

```powershell
cd "C:\ruta\a\JV-Supply"
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Si `py` no está disponible pero `python --version` muestra Python 3.13, usa
`python -m venv .venv`. Si acabas de instalar Python y una terminal existente no
lo encuentra, abre una PowerShell nueva y consulta `(Get-Command python).Source`.
También puedes invocar el ejecutable por su ruta completa con el operador `&`.

El proyecto utiliza versiones fijadas de python-telegram-bot, httpx, python-dotenv y Pillow;
las pruebas usan `unittest` de la biblioteca estándar. `pyproject.toml` es la única
fuente de dependencias. El resolvedor instala las dependencias transitivas compatibles.

Opcionalmente puedes activar el entorno con `.\.venv\Scripts\Activate.ps1`, pero
todos los comandos de esta guía funcionan sin activación y sin cambiar las políticas
de ejecución de Windows.

Ya se incluye un `.env` vacío de credenciales para desarrollo local. Para un clon
nuevo, créalo únicamente si falta:

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

Edita `.env` localmente:

| Variable | Uso |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Token entregado por BotFather; vacío permite las comprobaciones locales. |
| `ADMIN_IDS` | IDs numéricos de Telegram separados por comas. Vacío: nadie tiene permisos. |
| `DATABASE_PATH` | Ruta SQLite, relativa al directorio desde el que ejecutas el programa. |
| `GLOBAL_MARKUP_PERCENT` | Recargo sobre costo; inicialmente `30`. |
| `SUPPORT_CONTACT` | Texto de soporte en una línea, máximo 300 caracteres. |
| `LOG_LEVEL` | DEBUG, INFO, WARNING, ERROR o CRITICAL. |
| `CANBOSO_CATALOG_SOURCE` | `auto` (predeterminado), `snapshot` para usar solo extracción, o `api` para consulta en vivo. |
| `CANBOSO_EXTRACTION_PATH` | Directorio de la extracción; inicialmente `data/extraction`. |

El entorno del proceso tiene precedencia sobre `.env`. No compartas el archivo ni
guardes claves en SQLite. Para futuros proveedores, define sus secretos en `.env`
y carga la configuración en el adaptador correspondiente. No hay parámetros ni
autenticación Canboso implementados todavía.

## Comprobación sin credenciales

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply --check
```

`--check` valida la configuración, crea o abre el esquema local y calcula el precio
de un producto ficticio de costo 10.00 USD: con el recargo inicial resulta 13.00 USD.
No inserta pedidos ni movimientos. Los tests usan bases temporales y transporte HTTP
simulado; no llaman a Telegram ni a proveedores.

Para iniciar Telegram cuando hayas configurado el token:

```powershell
.\.venv\Scripts\python.exe -m jv_supply
```

Prueba `/start`, los siete botones y sus retornos, `/ayuda`, `/help` y `/admin`. `/admin`
requiere un ID autorizado y cada callback administrativo vuelve a verificarlo en
el servidor. Las seis secciones de administración son informativas en esta fase.
Los datos de cuenta se muestran solamente en chats privados. Detén el bot con Ctrl+C.

## Organización

```text
jv_supply/
  __main__.py          Inicio y comprobación local
  config.py            Variables de entorno y validación
  security.py          Autorización y logs JSON con redacción
  bot.py               Comandos y callbacks
  telegram_ui.py       Teclados y textos
  users.py             Registro y actualización de perfiles
  catalog.py           Modelo de producto y categoría
  catalog_service.py   Agregación, caché y aplicación de reglas de precios
  catalog_ui.py        Una ficha por producto, navegación y detalles
  catalog_media.py     Descarga, validación, caché y logos autorizados por ID
  catalog_delivery.py  Envío y transiciones entre fotografía y texto
  money.py             Monedas, importes y redondeo
  pricing.py           Reglas, cotizaciones y comisiones
  wallet.py            Consulta de movimientos por moneda
  orders.py            Estados y consulta de pedidos propios
  admin.py             Servicios administrativos protegidos
  db/
    database.py        Conexiones y versión de esquema
    schema.sql         Usuarios, proveedores, categorías, productos,
                       pedidos y movimientos
  providers/
    base.py            Contrato de catálogo y registro de adaptadores
    demo.py            Catálogo local de prueba
    canboso.py         Buyer API: autenticación por query y catálogo real
    transport.py       HTTP asíncrono de lectura con timeout
    cache.py           Caché por proveedor y espera tras errores o 429
tests/                 Precios, persistencia, permisos, navegación y REST
```

SQLite usa claves foráneas, WAL, consultas parametrizadas y conexiones breves con
timeout. Los handlers delegan consultas bloqueantes con `asyncio.to_thread`.
La versión de esquema está en `PRAGMA user_version`; futuras migraciones deberán
incrementarla, preservar datos y comprobarse antes de desplegar. No se modifica
una base marcada con una versión superior a la soportada.

Los importes se conservan como texto decimal, nunca REAL. El costo original y su
moneda se mantienen en las cotizaciones; el esquema prepara snapshots de venta,
comisión, ganancia y origen del precio para futuros pedidos. Las claves únicas
de idempotencia bloquean pedidos y movimientos duplicados en la base. Antes de
implementar compras se necesita además reconciliación con el proveedor y un flujo
transaccional de reserva de saldo: la unicidad local por sí sola no garantiza la
idempotencia de una compra externa.

## Precios

Prioridad: precio manual del producto → recargo del producto → categoría → proveedor
→ global. Se aplica solo la primera regla definida, sin acumular recargos; `0%` es
una regla válida. La configuración global comienza en 30% **sobre costo**, no margen
sobre venta. Los recargos particulares se pasan mediante `PricingRules`; el catálogo
lee las reglas existentes en SQLite. Su edición administrativa queda pendiente.

Se exige `Decimal`, valores finitos, un máximo de seis decimales de entrada y límites
de magnitud. El precio final y las comisiones se redondean con `ROUND_HALF_UP` según
la moneda. Se admiten inicialmente USD/HNL/EUR (2 decimales), JPY/VND (0) y KWD (3).
Agrega explícitamente otras monedas y su precisión antes de utilizarlas.

La comisión estimada es `precio_venta × porcentaje / 100 + comisión_fija`.
La ganancia neta estimada es `precio_venta - costo_original - comisión_redondeada`;
puede ser negativa y no representa una ganancia realizada. No incluye impuestos
ni gastos que no se hayan indicado. Se rechazan precios o comisiones de otra moneda;
no hay conversiones de divisas automáticas. Los saldos se agrupan por moneda,
sumando con Decimal en Python.

## Proveedores y próximos pasos

Cada adaptador implementa `CatalogProvider` y se registra con un identificador único.
El transporte compartido solo ofrece GET, exige HTTPS, no sigue redirecciones y
normaliza errores HTTP, timeouts y JSON inválido. Cada futuro adaptador definirá
su propia configuración, autenticación, validación de esquema y mapeo de catálogo.
No se reintentan compras y no existe un método de compra en esta fase.

`CanbosoProvider` implementa exclusivamente `GET /api/v2/telegram-buyer/products`,
según el contrato Buyer API 2.2.0 / OpenAPI 3.0.3 aportado por el usuario desde
`swagger-ui-init.js` de [Swagger](https://canboso.com/api/swagger/). La base es
`https://canboso.com` y la autenticación de productos usa el parámetro de consulta
`key`. No se utiliza `x-buyer-key`. No hay métodos de compra ni consultas de balance.

También quedan pendientes la persistencia automática del catálogo, edición administrativa,
compra y reconciliación de pedidos, acreditación de recargas,
reservas atómicas de saldo y reportes de ganancias realizadas por moneda.

## Seguridad operativa

`.gitignore` excluye `.env`, bases locales, entornos, cachés, logs y claves.
Los logs JSON omiten cuerpos externos, actualizaciones completas y trazas con datos
sensibles; se redacta el token conocido y los patrones de token Telegram. No registres
cabeceras de autenticación en nuevos adaptadores. No se guardan contraseñas de clientes.
Protege el directorio `data` y las copias de seguridad mediante permisos de Windows;
SQLite no está cifrado. Nunca envíes tu `.env` al soporte.

## Estado de la validación inicial

En el entorno de construcción no se encontró un intérprete Python en PATH, en el
registro ni en las ubicaciones habituales comprobadas. Se intentó instalar Python
3.12 con `uv`, manteniendo instalación y caché dentro del proyecto; Windows bloqueó
la conexión de descarga con el error de socket 10013. No se realizaron instalaciones
globales ni cambios fuera del proyecto.

Por ese motivo no se pudo crear `.venv`, instalar las dependencias ni ejecutar las
34 pruebas Python o `python -m jv_supply --check`. Su resultado está pendiente;
no deben considerarse aprobadas. Tampoco se probó la conexión real con Telegram.

Sí se ejecutaron siete comprobaciones locales mediante el SQLite integrado en
Node, ya disponible: creación repetible de las seis tablas, unicidad de pedidos,
claves foráneas, costo original y estado borrador, coincidencia de moneda entre
pedido y movimiento, ausencia de movimientos y creación de la base local vacía
con versión 1. Todas pasaron. Las inserciones de prueba fueron únicamente borradores
en memoria. `data/jv_supply.sqlite3` quedó sin usuarios, pedidos ni movimientos.
Node no es una dependencia del proyecto ni sustituye la validación de Python.

Después de disponer de Python, sigue los comandos de preparación y ejecuta las
pruebas y `--check` antes de configurar el token y arrancar el bot.

## Segunda fase: catálogo Canboso

El botón Productos utiliza `CatalogService` y `CatalogView`: abre una lista de diez
botones por página, sin categorías, filtros ni agrupaciones visuales. Cada botón
muestra icono, nombre, precio final y stock; la selección abre una ficha compacta
de texto con vendidos y descripción, sin fotografías grandes. El orden se conserva,
incluidos los productos sin existencias o con disponibilidad desconocida.
Los identificadores externos permanecen en el modelo; los callbacks utilizan una
referencia interna breve y no contienen costos ni claves. Un proveedor que falle
no impide mostrar el catálogo de los demás. El motor de precios existente aplica
el recargo global y las reglas manuales, de producto, categoría y proveedor ya
almacenadas para productos identificados en SQLite.

Cada proveedor utiliza una caché de 60 segundos, incluso cuando devuelve un catálogo
vacío. Un bloqueo asíncrono agrupa consultas simultáneas. Tras un error se espera al
menos 60 segundos antes de consultar de nuevo; un 429 amplía la espera conforme a
`Retry-After`, aceptando segundos o una fecha HTTP. No hay reintentos automáticos ni
catálogos vencidos mostrados como actuales. La caché es por proceso: usa una única
instancia del bot por clave; un despliegue con varias instancias requerirá un
limitador compartido. Los precios numéricos JSON se decodifican como Decimal.

Los límites confirmados son 30 consultas de productos por minuto por clave, 60
solicitudes totales por clave y 120 por IP. Esta aplicación solo utiliza productos
y hace como máximo una consulta por minuto por instancia, con errores y cachés vacías
incluidos. Esa política es conservadora frente a los tres límites; no controla
otros programas que compartan clave o IP. No ejecutes varias instancias con la misma
clave sin un limitador distribuido. Un 429 respeta `Retry-After` sin reintentos en bucle.

El adaptador conserva `productId`, nombre, descripción, imagen, emoji, `productType`,
precio original, moneda, texto original de precio, existencias, unidades vendidas,
promociones y requisitos opcionales. `productType` se conserva internamente para
las reglas existentes; no se utiliza para clasificar ni reagrupar la interfaz.
No se solicitan al cliente los requisitos de compra ni se aplican
promociones al precio sin conocer sus reglas.

La moneda se toma exclusivamente de `price.currency`; `walletCurrency` no sustituye
la moneda del producto. `price.amount` se decodifica como Decimal desde JSON, sin
pasar por float. Para VND el precio final se redondea a unidades enteras: un costo de
10000 VND resulta en 13000 VND con el recargo global del 30%. Un precio manual o un
recargo de producto/categoría/proveedor configurado conserva su prioridad.
Para productos remotos aún no registrados, las categorías pueden definirse en SQLite
con IDs iguales al `productType`; el margen por proveedor usa el ID `canboso`.

Stock `null` se muestra como disponibilidad por confirmar; cero se muestra como no
disponible. Productos sin precio válido, moneda soportada o campos esenciales se
omiten, registrando solamente su cantidad. Si todos son inválidos, se muestra un
error amigable; un catálogo vacío válido se conserva en caché. IDs duplicados no
generan fichas ambiguas. El cliente no ve costos, ganancias ni URLs de autenticación.

### Activación en Windows

Primero ejecuta las pruebas sin introducir credenciales de proveedor:

```powershell
cd "C:\ruta\a\JV-Supply"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply --check
```

`tests/test_canboso.py` usa exclusivamente claves ficticias y `httpx.MockTransport`,
con respuestas basadas en el esquema aportado. No se conecta a Canboso ni a Telegram.
El resto de pruebas conserva sus proveedores de prueba. `--check` sigue siendo local.

Tras aprobar la suite, edita `.env` con una clave nueva mediante tu editor:
configura `CANBOSO_API_KEY` sin compartir su valor. El archivo ya incluye el nombre
de la variable; no dupliques su declaración. Opcionalmente configura
`CANBOSO_TIMEOUT_SECONDS=15` (valor mayor que cero y máximo 120). Conserva
`GLOBAL_MARKUP_PERCENT=30` y el token de Telegram de tu bot.

```powershell
.\.venv\Scripts\python.exe -m jv_supply
```

Abre `/start` y pulsa Productos: solo entonces se consulta el catálogo mediante GET.
La presencia de `CANBOSO_API_KEY` registra automáticamente el adaptador; sin clave,
el menú muestra un mensaje informativo. Reinicia el bot tras cambiar la clave.
Los clientes HTTP se abren al primer acceso y se cierran al detener el bot. Se
descargan las imágenes indicadas por el producto, sin consultar balance ni compras.
El proveedor de demostración no se registra
en el catálogo de clientes.

Como Canboso exige la clave en la query, no copies URLs completas de solicitudes.
El arranque configura redacción del secreto en texto y en su forma codificada,
además de ocultar el parámetro `key` de los logs. No se almacenan URLs ni respuestas
completas; los errores externos se convierten en mensajes seguros.

### Presentación visual del catálogo

Productos abre diez filas de botones en el orden de Canboso. Cada botón contiene
el emoji original (o un icono neutro), nombre, precio final y stock. Los nombres
excepcionalmente largos se abrevian solo en el botón; la ficha conserva el nombre
completo. No se insertan archivos de imagen dentro de botones.

La navegación es «⬅️ 1/13 ➡️», seguida de Actualizar productos y Volver al menú.
Seleccionar un producto edita el mismo mensaje y muestra nombre, precio, stock,
vendidos y descripción original. Los textos largos continúan en Ver detalles,
con ID y tipo. El botón aparece solo cuando hay información adicional. No se
interpreta la aplicación de promociones ni se exponen costos o ganancias.

Volver a productos conserva la página de origen mediante su callback. Listas,
selección y detalles usan texto y se editan sin enviar fotografías ni mensajes
nuevos cuando Telegram permite editar. Ante un mensaje fotográfico antiguo o una
edición rechazada, el respaldo de texto retira los botones anteriores.

Los emojis Unicode se reutilizan sin asociar marcas por nombre. `CatalogView`
admite un mapa explícito de IDs de custom emoji revisados y la opción
`custom_icons_enabled=True` únicamente cuando el bot tiene permiso y la biblioteca
admite `icon_custom_emoji_id`
([documentación PTB](https://docs.python-telegram-bot.org/en/v22.8/telegram.inlinekeyboardbutton.html)).
La opción está desactivada por defecto: no se inventan IDs ni se convierten logos
en stickers. Las imágenes originales y su manifiesto siguen disponibles, sin
modificaciones; no se muestran como fotografías en este formato.

En modo `auto`, la extracción original fija el orden relativo de los productos
Canboso que siguen presentes. La API actualiza nombre, descripción, costo, stock
y vendidos, y añade los IDs nuevos en el orden recibido, sin escribir la extracción.
Bite Store se incorpora después en el orden de sus páginas completas. El motor
calcula el precio con la moneda del importe actual y las reglas existentes,
incluido el 30 % global.

La caché evita solicitudes repetidas y Actualizar productos la respeta. Se consulta
como máximo una vez por minuto por instancia; un 429 amplía la espera con Retry-After.
Si falla la API, los valores guardados se identifican como pendientes de verificar.
En modo `auto` los IDs ausentes de una respuesta verificada no se muestran como
ofertas actuales. Sus datos originales no se borran. `snapshot` conserva la función
histórica totalmente local; `api` consulta en vivo.

Comprar solo informa que las compras y los pagos siguen desactivados. No pide
cantidades, no crea pedidos ni descuenta saldo.

No se recibieron capturas de referencia en esta sesión: se implementó el formato
descrito por el usuario, sin afirmar una comparación visual píxel a píxel.

Las pruebas del formato están en `tests/test_compact_catalog.py`: 17 nuevas,
167 declaradas en total. La ejecución desde esta sesión quedó bloqueada por
«Acceso denegado» al intérprete; no se afirma aprobación de la suite. La lectura
local sí confirmó los 123 IDs, su orden y el archivo SQLite original sin cambios.

### Validación en esta sesión

Se intentó ejecutar la suite con `.venv\Scripts\python.exe`, pero Windows devolvió
«Acceso denegado» al abrir el Python 3.13 base al que apunta el entorno. No se han
ejecutado las nuevas pruebas desde esta sesión y no se afirma que hayan pasado.
Ejecuta el comando anterior desde tu PowerShell con acceso a Python. No se alteró
el entorno virtual ni se utilizaron claves reales o conexiones al proveedor durante
el desarrollo.

## Extractor autorizado de PiggyAi / Canboso

El extractor es una herramienta independiente, de solo lectura. No se inicia al
arrancar Telegram ni cambia la fuente activa del catálogo, el saldo, los pedidos
locales o las reglas del 30%. El informe inicial de cobertura está en
`docs/PIGGYAI_COBERTURA.md`; distingue contrato conocido, resultados reales pendientes,
pruebas simuladas y evidencia visual todavía no recibida.

Tras ejecutar las pruebas, configura únicamente tu propia `CANBOSO_API_KEY` en
`.env`; nunca la pases en la línea de comandos ni la pegues en capturas o logs.
Ejecuta desde la carpeta del proyecto:

```powershell
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply.extraction
```

Esto consulta únicamente GET `/api/v2/telegram-buyer/products`. Guarda todos los
campos y posiciones en `data/extraction/piggyai.sqlite3` y una copia JSON por
instantánea, con informe Markdown. Conserva también elementos no estándar y IDs
duplicados que el catálogo de venta debe validar antes de mostrar. No modifica
la base comercial. Los números no pasan por float y los importes no se convierten
de moneda ni reciben un recargo en la copia original.

Para guardar también los originales públicos declarados en `product.image`:

```powershell
.\.venv\Scripts\python.exe -m jv_supply.extraction --images
```

Se verifica cada imagen antes de guardarla, se mantiene su formato original y se
registra URL, SHA-256, posición y fecha. No se utilizan logos alternativos del registro
comercial en esta extracción. Una imagen asociada por el proveedor no se etiqueta
automáticamente como marca verificada de forma independiente. Las imágenes válidas
se reutilizan durante una hora, conservando la fecha original de comprobación;
los fallos se reutilizan durante dos minutos. Reiniciar el extractor no pierde ese
estado persistido. Las imágenes faltantes o inválidas quedan registradas sin inventar datos.

Para sincronizar en primer plano cada cinco minutos, deteniendo con Ctrl+C:

```powershell
.\.venv\Scripts\python.exe -m jv_supply.extraction --images --watch --interval 300
```

El mínimo es 60 segundos; la caché y las reservas transaccionales sobreviven a
reinicios y el 429 respeta `Retry-After`, sin reintentos continuos. No ejecutes otras
herramientas agresivas con la misma clave/IP. `--output` permite otra ubicación
únicamente dentro de `data/` del proyecto, que permanece excluido de Git.

No se consulta saldo ni historial todavía: el saldo necesita autenticación y
respuesta confirmadas, y el historial necesita su operación OpenAPI. No se prueban
rutas supuestas. Tampoco se ejecutan compras, pagos, recargas o funciones administrativas.

`SnapshotCatalogProvider`, en `jv_supply/extraction/sync.py`, implementa la interfaz
existente para leer la última instantánea de la misma cuenta. El modo `auto` utiliza
esa base y actualiza sus datos comerciales con la API, sin escribir los originales.
El modo `snapshot` conserva la lectura local sin consultas de mercado.
También se puede inyectar en `ProviderRegistry` y `build_application(..., registry=...)`.
La copia completa se conserva aunque este adaptador comercial
necesite omitir registros incompatibles con las validaciones actuales de venta.

Las pruebas de extracción, almacenamiento, recuperación, caché, 429 y originales
de imágenes están en `tests/test_extraction.py`. Usan solo claves ficticias y
respuestas simuladas. En esta sesión no pudieron ejecutarse por el bloqueo del
intérprete Python base, y no se realizó una extracción real.
