# Catálogo local: cobertura verificada

Inventario de la instantánea API `6fcbfe0e02d44da3b29b0e3002eb52cb`, consultada en
modo de solo lectura sin modificar los originales de `data/extraction/`.

- Productos extraídos: **123**.
- Productos con imagen original del proveedor y SHA-256 coincidente: **9**.
- Archivos distintos utilizados por esos productos: **8**.
- Productos sin imagen local verificada: **114** (89 sin imagen declarada y 25 con descarga fallida o no decodificable).
- Nuevos logos oficiales incorporados: **0**; faltan fuentes y permisos revisados.

Dos productos de Adobe comparten un archivo: contar imágenes no equivale a contar
productos con imagen. La verificación acredita asociación con la API, evidencia de
extracción y coincidencia del SHA-256; no certifica independientemente titularidad
ni licencia de marca.

| Posición original (desde cero) | productId con imagen disponible |
| --- | --- |
| 7 | `6ae497d1d8eb770c7f2802d8` |
| 47 | `6ae3fa73ed8e0e40e4f24a48` |
| 64 | `6adb7355dc92dea24a3dd95a` |
| 65 | `6ae1da8159aa3172aad34279` |
| 83 | `6ae49542d8eb770c7f273337` |
| 87 | `6a9ff13fb0f7cc508012cf21` |
| 109 | `6adabe23bf238594813e6883` |
| 115 | `6adc8b952141666167235c0a` |
| 117 | `6ae1da3b59aa3172aad32fd3` |

La relación se obtiene de SQLite por cuenta, productId, posición y URL declarada;
no por similitud de nombres. Los archivos originales siguen en
`data/extraction/images/` y solo se normalizan en memoria para Telegram.

Productos muestra diez botones por página con el nombre original, precio final y stock,
sin categorías ni fotos grandes. La ficha compacta conserva el nombre completo,
precio final, stock, vendidos solo cuando se informa y estado de disponibilidad.
El encabezado uniforme es `JV Supply | Producto X de 123`. La descripción no se
muestra en la ficha principal: siempre está disponible en `Ver detalles`, incluso
cuando solo se puede indicar que el proveedor no la ha proporcionado.
Solo `name` aporta el nombre visible: el campo `emoji` puede contener códigos
como `chatgpt`, `apigpt`, `gmail` o `kiro` y no se concatena a la etiqueta ni a la ficha.
Los emojis que ya forman parte de `name` se conservan sin cambios.
Volver a productos conserva la
página mediante el callback, sin estado global compartido entre clientes.
Las fichas incluyen únicamente `Ver detalles` y `⬅️ Volver a productos`.
Los detalles muestran el nombre completo y la descripción original, sin repetir
el resumen ni añadir garantías o metadatos internos. Se dividen con navegación
por secciones respetando párrafos y líneas cuando es posible y conservando todos
los caracteres. Cada sección cabe en 4096 unidades UTF-16, incluido el encabezado.
`⬅️ Volver a ficha` y `Volver al catálogo` conservan la página original.

El modo `auto` utiliza la extracción como lista base y refresca costo, stock y
vendidos por ID desde la API, con caché de 60 segundos y espera por Retry-After.
Si no hay extracción, mantiene la consulta directa. `snapshot` fuerza lectura local
y `api` fuerza la API. Los originales no se escriben al actualizar.
La clave configurada debe corresponder al ámbito de la extracción: nunca se usa
la cuenta de otra clave como respaldo.

En modo local no se descargan imágenes durante la navegación. Se priorizan los
originales verificados, después los logos locales autorizados por ID exacto y,
si no hay ninguno, la ficha sin imagen. El manifiesto inicial está vacío en
`jv_supply/assets/official_logos.json`; su revisión se explica en
`jv_supply/assets/README.md`. No se asignan marcas por inferencia.

Se conservan los originales y la caché de imágenes, pero el formato compacto no
envía fotografías: muestra los nombres originales de la API. Listas y fichas se editan como
texto. Si Telegram no permite quitar la fotografía de un mensaje antiguo, se
envía texto y se retira su teclado. Compras y pagos siguen desactivados; el recargo
global inicial es 30%.

Una respuesta vigente reutilizada desde caché conserva su verificación hasta el
próximo refresco. Las instantáneas locales y los datos conservados tras una
actualización fallida se identifican como guardados, con el stock numérico marcado
`(guardado)`. Si un producto falta en la respuesta actual, su stock queda por
confirmar; no se reemplaza por cero ni se presenta como actualizado.

El inventario y los hashes se comprobaron con SQLite y archivos locales. Las pruebas
Python no pudieron ejecutarse desde esta sesión por «Acceso denegado» al intérprete
base de `.venv`; no se afirma que hayan pasado.

En la etapa de catálogo local se añadieron 18 pruebas de listas, retorno de página,
asociaciones locales, aislamiento por cuenta, originales y logos autorizados;
entonces había 150 pruebas declaradas. El formato compacto incorpora otras 17,
con 167 pruebas Python declaradas en total, pendientes de ejecución desde esta sesión.
Las comprobaciones locales confirmaron 123 IDs únicos,
13 páginas de datos, las 9 asociaciones a 8 imágenes y el SHA-256 del SQLite
original sin cambios antes y después de su lectura.

La versión compacta añade navegación «⬅️ página/total ➡️», actualización protegida
por caché, vendidos, nombres originales sin prefijos de otros campos y Comprar como aviso sin operación.
Las pruebas nuevas están en `tests/test_compact_catalog.py`; cubren edición sin
mensajes adicionales, ausencia de fotografías, caché, Retry-After, preservación
de los 123 productos y actualización de sus datos sin escribir los originales.
