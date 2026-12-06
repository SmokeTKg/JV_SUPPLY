# Solo presentación de las descripciones originales

Esta revisión sustituye la navegación por secciones de Ver detalles. No cambia
descripciones en las APIs, el modelo, caché o SQLite; únicamente su presentación.

## Pantalla resultante

La pantalla conserva el nombre original completo y muestra el texto original
completo en el mismo mensaje. Solo tiene **⬅️ Volver a ficha**, traducido al inglés
si ese es el idioma de la interfaz. La descripción nunca se traduce.

Se retiran pestañas, encabezados generados, contadores, Anterior/Siguiente y el
acceso directo al catálogo desde los detalles. La ficha a la que se vuelve conserva
su navegación actual: categoría/página/filtro, o menú/tienda cuando procede de un
aviso. Los botones antiguos de secciones abren ahora el texto completo del mismo
producto. No se altera el callback Ver producto de las notificaciones.

`description_presentation.format_description` realiza exclusivamente operaciones de
espacios y saltos de línea. Conserva todos los caracteres no blancos y su orden,
incluidos idiomas, cifras, precios mencionados, repeticiones, puntuación, emojis,
advertencias y garantías. No interpreta ni elimina HTML/Markdown originales.

Separa párrafos existentes, bloques de listas, líneas de enlaces y encabezados que
ya existan en el texto (por ejemplo, líneas que ya contengan dos puntos). No crea
palabras como «Garantía», «Instrucciones» o «Descripción». Conserva la sangría de
listas; no divide frases ni enlaces dentro de una línea. Los enlaces se envían
completos como texto, con el parseo y la generación de enlaces de Telegram habituales.
Desactivar la vista previa no desactiva el enlace.

Cuando el proveedor no tiene descripción, permanece el estado neutral existente
«No hay una descripción disponible.»; no se inventa información del producto.

## Límite real de Telegram

Los métodos de texto utilizados por la versión instalada admiten 4096 caracteres
después del parseo; el bot conserva su comprobación conservadora en unidades UTF-16.
Documentación oficial: <https://core.telegram.org/bots/api#editmessagetext>.

Se inspeccionaron las capturas locales, sin consultar las APIs ni importar sus datos
al monitor:

| Conjunto | Productos | Máximo original con nombre, UTF-16 | Supera 4096 |
| --- | ---: | ---: | ---: |
| Canboso de la última captura | 124 | 1728 | 0 |
| Bite Store de la última captura completa | 147 | 1572 | 0 |
| Instantánea original Canboso, independiente | 123 | 2340 | 0 |

Las **271 ofertas de la captura combinada caben completas**, sin divisiones. Si los
espacios añadidos hicieran superar el límite, se muestra el original íntegro con
su espaciado original. No se recorta para hacer caber la propuesta visual.

Una descripción futura que por sí misma no quepa con su nombre no puede enviarse
completa por esos métodos en un solo mensaje. En ese caso el bot conserva el dato
original, registra una advertencia sin su contenido y muestra un aviso explícito
con el mismo botón Volver a ficha. No envía una versión parcial, archivos o páginas
sin autorización. Esto es una limitación de transporte; no es una descripción
reescrita. No afecta a ninguna oferta de las capturas revisadas.

## Pruebas y validación

Se conservan los 521 métodos anteriores y se agregan **14**, para **535 pruebas
definidas**. `tests/test_description_presentation.py` compara el original y el texto
presentado eliminando únicamente caracteres de espacio/salto de línea, con una
expectativa independiente del formateador. Comprueba enlaces exactos, símbolos,
repeticiones, precios mencionados, varios idiomas, listas, las 123 descripciones
originales, ambos proveedores, una sola pantalla y botón, regreso contextual y
edición desde avisos sin `/start`. También comprueba conservación de datos y la
protección explícita del límite de Telegram.

Las expectativas antiguas de páginas y pestañas se adaptan a esta nueva petición:
regreso a ficha y desde allí al catálogo. Los textos sintéticos que verifican una
pantalla válida tienen una longitud que cabe en Telegram; los casos que exceden
el límite se comprueban por separado, sin borrarlos silenciosamente ni fingir que
pueden enviarse completos. Las pruebas de paginación del catálogo y de las entregas
de pedidos mantienen su alcance anterior.

Se intentaron el grupo afectado y la suite completa. El entorno deniega el Python
base de `.venv` con «Acceso denegado»: **cero pruebas Python ejecutadas aquí**; no
se afirma que las 535 hayan aprobado. Pasaron el control léxico auxiliar, los
verificadores SQL independientes y la comprobación de integridad de la instantánea
original. Se compararon además huellas de 58 componentes existentes que no debían
cambiar: APIs, comandos, precios, stock, restock, cola, configuración y esquema.
Estos controles no sustituyen Python ni una comprobación visual en Telegram.

Desde PowerShell, sin iniciar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_description_presentation tests.test_detail_sections tests.test_product_summaries tests.test_public_catalog_ui -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

No hace falta modificar `.env`, migrar SQLite ni cambiar BotFather. Durante esta
intervención no se inició el bot, no se enviaron anuncios, ni se ejecutaron compras,
pagos o recargas. La base comercial no se abrió ni se modificó.

## Archivos

Producción: `jv_supply/description_presentation.py` (nuevo), `catalog_ui.py`,
`store_ui.py`, `notice_ui.py` e `i18n.py` (solo el aviso de límite de detalles).
Los cambios en `store_ui.py` y `notice_ui.py` se limitan al teclado de detalles;
las fichas, catálogos y anuncios conservan su teclado anterior.

Pruebas nuevas: `tests/test_description_presentation.py`. Adaptadas:
`test_catalog_pages.py`, `test_catalog_cards.py`, `test_compact_catalog.py`,
`test_languages.py`, `test_native_commands.py`, `test_product_summaries.py`,
`test_public_catalog_ui.py` y `test_detail_sections.py`. Se conservan los helpers
históricos de secciones para compatibilidad, sin utilizarlos en esta pantalla.
Documentación: este archivo y README.
