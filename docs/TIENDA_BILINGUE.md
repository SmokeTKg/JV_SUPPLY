# Tienda, cuenta e historial bilingües

Presentación vigente: [limpieza pública y navegación contextual](INTERFAZ_PUBLICA_FINAL.md).
Los proveedores, recuentos y datos de caché ya no se muestran como encabezados al
cliente. La ampliación descrita abajo se conserva internamente; la suite actual
cuenta con 475 pruebas definidas y no requiere otra migración de SQLite.

Se reutilizan los proveedores, precios, caché y motor de restock existentes. No se
ejecutó el bot ni se hicieron pedidos, pagos, recargas o anuncios reales durante
el desarrollo. `.env` y la base comercial no se modificaron desde estas herramientas.
La migración descrita aquí se aplicará cuando el propietario ejecute la nueva versión.

## Menú y tienda

El menú principal tiene cinco opciones: **Tienda, Mi cuenta, Mis pedidos, Mi saldo
e Idioma**, con sus equivalentes en inglés. Soporte no aparece ni se añade como
sección alternativa. Recargar saldo sigue accesible desde Mi saldo, mostrando que
permanece desactivado. Información está dentro de Mi cuenta y `/ayuda` sigue disponible.

Tienda abre categorías en dos columnas, con paginación de hasta 16 categorías.
Solo muestra grupos con ofertas existentes. La clasificación utiliza una copia
interna normalizada del nombre original y límites de palabra: no modifica nombres,
emojis, IDs, descripciones ni la categoría comercial utilizada por el motor de precios.
Un nombre con varias marcas reconocidas o sin coincidencia fiable se agrupa en Otros.
Las reglas están juntas en `product_categories.py`, sin consultas a servicios de IA.

Vista clásica mantiene el orden del catálogo completo y diez ofertas por página.
Todos incluye también datos sin confirmar; Disponibles y Agotados solo incluyen
stock numérico recién verificado, positivo o cero respectivamente. El stock guardado
o desconocido no se convierte en un agotado ni se anuncia como disponible.

Ambas vistas reutilizan los `CatalogItem` ya cotizados. El recargo configurado del
30 % se aplica una sola vez mediante las reglas existentes. Cada oferta conserva
su proveedor e ID original. Las fichas y detalles identifican al proveedor y mantienen
el nombre y la descripción del suministro, incluso cuando el idioma de interfaz cambia.

El contexto de categoría, filtro, página y sección se incluye en callbacks de menos
de 64 bytes. La última página clásica, la de cada categoría y la del índice de categorías
se recuerdan por usuario en SQLite. Un catálogo reducido ajusta la página al rango
disponible; un producto desaparecido ofrece regreso a la lista, sin abrir otra oferta.

Los callbacks anteriores de catálogo y avisos siguen admitidos. Los regresos antiguos
a Productos abren la vista clásica nueva. Las fichas abiertas desde restock conservan
su clave compuesta, posición global y mecanismo de disponibilidad guardada si solo
existen en inventario. No se añade `/start` a la navegación privada.

## Categorías observadas en la captura disponible

El control independiente sobre la última captura completa guardada encuentra **29
categorías no vacías** en **271 ofertas**: Canboso 124 y Bite Store 147. No se hizo
una consulta HTTP nueva en esta sesión. Los totales no se fijan en el código.

| Categoría | Ofertas |
| --- | ---: |
| ChatGPT | 39 |
| Grok | 13 |
| Netflix | 4 |
| Spotify | 2 |
| Canva | 5 |
| Gemini | 3 |
| Telegram | 2 |
| VPN | 17 |
| YouTube | 6 |
| Microsoft | 1 |
| Discord | 2 |
| Claude | 12 |
| Adobe | 5 |
| Apple / iCloud | 3 |
| CapCut | 6 |
| Perplexity | 2 |
| Google / Gmail | 15 |
| Duolingo | 1 |
| TikTok | 4 |
| Kiro | 2 |
| Cursor | 1 |
| Notion | 7 |
| Figma | 3 |
| LinkedIn | 1 |
| Grammarly | 2 |
| Freepik | 1 |
| Zoom | 1 |
| Lovable | 5 |
| Otros | 106 |

Otros incluye también ofertas que mencionan varias marcas: no se asignan
arbitrariamente a la primera encontrada. Las reglas para marcas sin productos
actuales no generan botones vacíos. El validador Python de capturas vuelve a
calcular los grupos con el adaptador real y verifica ambas vistas e idiomas.

## Cuenta, historial y entregas

Mi cuenta consulta el perfil persistido, fecha original de registro, saldo por
moneda, número de pedidos y gasto neto real. Actualizar el nombre de Telegram no
reescribe la fecha de registro. No se muestran puntos ni referidos ficticios.

El saldo se suma con Decimal desde `wallet_movements`, como antes. El gasto neto
utiliza únicamente débitos y devoluciones asociados a pedidos; no suma los importes
de borradores o pagos pendientes. Las monedas se muestran separadas, sin conversiones
ni suma entre USD y otras divisas. Sin movimientos se informa que no hay datos
registrados, sin asignar una moneda o saldo ficticio.

Mis pedidos muestra cinco registros por página, cantidades, importe registrado,
fecha UTC y estado. Los filtros agrupan entregados (`completed`), pendientes
(`draft`, `pending`, `processing`), reembolsados, cancelados y todos. Los fallidos
siguen visibles en Todos. No se reconstruye una cantidad histórica inexistente:
aparece No registrada / Not recorded.

Una devolución completa registrada en el monedero, o el indicador de reembolso
del nuevo detalle, permite mostrar Reembolsado sin reescribir los estados históricos.
La marca de reembolso es metadato: no ejecuta una devolución ni modifica el saldo.

Ver entrega solo aparece si hay contenido real registrado y el pedido está
completado sin reembolso completo. El repositorio autoriza por comprador real,
ID de pedido y estado. Contenido y devoluciones se leen en una misma transacción
SQLite. Los callbacks de otros compradores y los chats no privados no reciben
datos. La entrega no se carga en listados ni se registra en logs; se divide en
secciones con saltos de línea intactos y previsualizaciones de enlaces desactivadas.

## Idiomas y restock

Solo existen `es` y `en`, con español por defecto. `i18n.py` contiene las traducciones
locales; los textos extensos de bienvenida, información y ayuda están junto a sus originales en
`telegram_ui.py`. No se utilizan traducciones de internet. El idioma se lee por
usuario, no se guarda en una variable global compartida.

Menús, filtros, cuenta, historial, fichas, mensajes propios, ayuda y controles de
avisos usan el idioma seleccionado. El texto del proveedor nunca se traduce ni
se sustituye buscando coincidencias dentro del mensaje completo.

Cada aviso privado de restock consulta el idioma del destinatario antes de preparar
su texto. Canal mantiene español, pues no representa la preferencia de un cliente.
Cambiar idioma no crea eventos, entregas ni destinatarios, y no deshace `/silenciar`.
Se conservan `/silenciar`, `/reanudar`, los dos monitores, su cola y Retry-After.
La revisión de imágenes de restock anterior permanece intacta; no se añaden imágenes.

## SQLite y compras pendientes

La migración **6 → 7** es aditiva y transaccional:

- `user_ui_settings`: idioma y contexto de navegación por usuario.
- `order_details`: cantidad, nombre histórico opcional, marca de reembolso y
  contenido de entrega opcional para un pedido existente.

No se reconstruyen tablas anteriores ni se cambian balances, usuarios, pedidos,
inventarios, eventos, entregas de restock o claves. Los datos históricos mantienen
sus valores. La migración es idempotente; una sentencia inválida revierte los
cambios y libera la conexión también en Windows. La versión 8 o superior se rechaza.

Compras, pagos y recargas siguen desactivados. Para habilitarlos en otra fase faltan
el flujo de compra autorizado, cantidad/cotización, cobro confirmado, creación
idempotente del pedido, débito transaccional y captura segura de la entrega del
proveedor. Esta interfaz lee los registros existentes y está preparada para que
ese futuro flujo escriba metadatos; no llama a POST de pedidos ni inventa entregas.

## Pruebas y verificación desde PowerShell

El usuario confirmó las **412 pruebas anteriores**. Esta ampliación añade **45**,
para **457 pruebas definidas**. Se mantienen los métodos anteriores; solo se
actualizan expectativas del menú de cinco opciones y de la versión de esquema.
Los nuevos casos están en `test_storefront.py`, `test_account_history.py`,
`test_languages.py` y una prueba adicional en `test_notifications.py`.

Cubren categorías, ambigüedad de marcas, ambas vistas/proveedores, filtros, página
recordada, desaparición de productos, callbacks, moneda/nombres originales, cuenta
persistente, historial vacío y estados, cantidades válidas, propiedad de entregas,
secciones largas, reembolsos, idiomas individuales, avisos, conservación de saldos
y migración sin alterar inventarios ni destinatarios. Todos los datos son temporales
y los envíos son mocks. No se crean pedidos de ensayo en la base real.

Aquí se intentaron el grupo nuevo y la suite completa, pero el Python base del
entorno virtual devuelve acceso denegado: **cero pruebas Python ejecutadas aquí**.
No se afirma aprobación de las 457. Sí pasaron verificaciones independientes de
SQL en memoria (15 consultas nuevas y 68 del restock), migración, propiedad,
configuración activa, campos/hash originales y conteos de las capturas. El control
léxico auxiliar de delimitadores no sustituye la compilación ni las pruebas Python.

Con el proceso anterior detenido por el propietario, ejecutar desde la raíz:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_storefront tests.test_account_history tests.test_languages tests.test_notifications -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m jv_supply.verify_catalog_capture
node .runtime/check-storefront.cjs
```

Antes de aplicar la migración a la base comercial, crear un respaldo coherente
con la API de SQLite. Este bloque respeta `DATABASE_PATH`, no inicia Telegram ni
modifica el archivo de origen:

```powershell
@'
from contextlib import closing
from datetime import datetime
import sqlite3
from jv_supply.config import Settings
source = Settings.load().database_path.resolve()
destination = source.parent / "backups" / ("before-storefront-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".sqlite3")
destination.parent.mkdir(parents=True, exist_ok=True)
with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
    with closing(sqlite3.connect(destination)) as copy:
        original.backup(copy)
print("Respaldo creado:", destination)
'@ | .\.venv\Scripts\python.exe -
```

Solo después de obtener OK en la suite y guardar el respaldo, el propietario
puede aplicar la migración sin polling con:

```powershell
.\.venv\Scripts\python.exe -m jv_supply --check
```

Luego podrá arrancar su único proceso habitual y verificar manualmente los cinco
botones, ambas vistas, regreso desde fichas/detalles, cuenta sin pedidos, idiomas
independientes y recargas desactivadas. No debe provocar una reposición ficticia
ni mandar un anuncio de prueba para comprobar el idioma. No necesita variables
nuevas en `.env`; conservar claves, recargo y configuración de notificaciones.

## Archivos de la ampliación

Nuevos: `jv_supply/i18n.py`, `preferences.py`, `product_categories.py`, `store_ui.py`,
`account_ui.py` y `db/storefront.sql`.

Adaptados: `bot.py`, `telegram_ui.py`, `catalog_ui.py`, `users.py`, `orders.py`,
`admin.py`, `restock.py`, `notifications_store.py`, `notifications_delivery.py`,
`db/database.py` y `verify_catalog_capture.py`.

Pruebas nuevas: `tests/test_storefront.py`, `test_account_history.py` y
`test_languages.py`. Pruebas adaptadas: `test_notifications.py`, `test_bot.py`,
`test_database.py`, `test_notifications_ui.py`, `test_multiprovider.py` y
`test_restock_store.py`. Documentación: este archivo, README y el estado de la
integración. Auxiliares locales: `.runtime/check-storefront.cjs`,
`.runtime/check-python-delimiters.cjs` y `.runtime/storefront-category-summary.json`.
Se actualiza también el verificador en memoria `.runtime/check-multiprovider.cjs`
para recorrer la migración 5 → 6 → 7 y conservar la baja anterior del destinatario.
