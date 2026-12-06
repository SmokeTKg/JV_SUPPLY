# Corrección de una búsqueda obsoleta en Ver detalles

## Diagnóstico confirmado en el código

La prueba `tests.test_restock_integration.RestockIntegrationTests.test_new_product_link_and_details_work_without_inserting_into_123_products`
buscaba «Explorar tienda» directamente en el teclado de detalles mediante `next(...)`
sin valor predeterminado. Ese teclado ahora contiene únicamente «⬅️ Volver a ficha».
Al no encontrar el botón, la búsqueda produce `StopIteration`, que dentro de una
corrutina se presenta como `RuntimeError: coroutine raised StopIteration`.

Se contrastaron `CatalogView.render`, `from_notice` y el fallback de productos
guardados de `BotHandlers._catalog_screen`: la pantalla de detalles tiene el único
regreso solicitado y conserva el producto. «Explorar tienda» pertenece a la ficha
abierta desde un aviso. Esa implementación cumple el requisito y no se modifica.

El único registro disponible en el workspace, `.runtime/ultima_prueba.log`, contiene
el traceback de una ejecución anterior de **457** pruebas y un fallo administrativo.
No contiene el traceback de las 535 comunicado por el propietario. No se afirma
haber leído ese nuevo traceback ni reproducido la ejecución con Python. La búsqueda
obsoleta anterior sí está confirmada directamente en la prueba y el render actual.

## Corrección y regresiones

La prueba recorre ahora Ver detalles → Volver a ficha → Explorar tienda. Verifica:

- Descripción completa, comparando contenido salvo espacios/saltos de línea.
- Un único botón de detalles, con el callback de regreso al mismo producto.
- Recuperación exacta del texto y teclado de la ficha anterior.
- Exploración de la tienda desde la ficha, sin mensajes ni fotos duplicados.
- Conservación de los 123 originales y ausencia de pedidos o movimientos nuevos.

`tests/ui_assertions.py` añade `require_button` y `require_callback`. Si falta un
elemento, generan una aserción que identifica texto/prefijo esperado y botones
disponibles. Por ejemplo:

```text
Falta el botón con texto 'Explorar tienda'. Botones disponibles: ['⬅️ Volver a ficha']
```

Se utilizan en las pruebas relacionadas y sus helpers compartidos. Las otras
búsquedas con `next` conservan valor predeterminado; cuando buscan elementos
obligatorios, se añade una aserción antes de utilizarlos. Las búsquedas opcionales
para finalizar un recorrido siguen admitiendo `None`.

La prueba existente de regreso a la página del catálogo añade regresiones que
comprueban la ausencia de botones de sección y los diagnósticos explícitos del
helper. No se añade, elimina ni desactiva ningún método: continúan **535 pruebas**.

## Validación real disponible

Se intentó primero la prueba afectada y después la suite completa. Ambos comandos
fallaron antes de ejecutar tests porque Windows deniega el Python base de `.venv`.
**Cero pruebas Python ejecutadas aquí; no se afirma que las 535 hayan aprobado.**

Pasaron el control léxico auxiliar de los 12 archivos de pruebas modificados,
el recuento de 535 métodos, la integridad de la instantánea original y la comparación
de huellas de 63 componentes de producción/configuración. No se modificó ningún
archivo de producción, `.env`, dependencia ni base comercial. Estos controles
independientes no sustituyen ejecutar Python.

Desde PowerShell, sin iniciar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_restock_integration.RestockIntegrationTests.test_new_product_link_and_details_work_without_inserting_into_123_products -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Archivos modificados

- `tests/ui_assertions.py` (nuevo).
- `tests/test_restock_integration.py`.
- `tests/test_catalog.py`.
- `tests/test_catalog_pages.py`.
- `tests/test_native_commands.py`.
- `tests/test_compact_catalog.py`.
- `tests/test_description_presentation.py`.
- `tests/test_detail_sections.py`.
- `tests/test_restock_presentation.py`.
- `tests/test_storefront.py`.
- `tests/test_public_catalog_ui.py`.
- `tests/test_stock_policy.py`.
- Este documento.

El bot no se inició ni se reinició, no se enviaron anuncios y no se modificó SQLite
de producción.
