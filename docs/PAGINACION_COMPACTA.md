# Paginación compacta y regresos contextuales

Documento de la etapa anterior. La interfaz vigente está descrita en
[Categorías juntas y flechas simples](NAVEGACION_TIENDA.md): reemplaza la paginación
de categorías y los contadores como botones que se describen a continuación.

Se conserva la presentación de los productos, sus colores y el tamaño de diez
ofertas por página. Los listados de productos utilizan una única fila de paginación:

| Situación | Controles |
| --- | --- |
| Primera de varias páginas | `1/3` · `➡️` |
| Página intermedia | `⬅️` · `2/3` · `➡️` |
| Última página | `⬅️` · `3/3` |
| Una página o listado vacío | Sin fila de paginación |

Los números son ejemplos: páginas y totales se calculan según el conjunto actual,
la categoría y el filtro. El contador tiene un callback real que vuelve a renderizar
su página mediante el servicio de catálogo existente. Utiliza la misma caché y
consulta precios/stock cuando corresponde; no fuerza solicitudes adicionales.

La selección de categorías adapta esa fila al móvil: con dos páginas muestra
únicamente **Siguiente página ➡️ · 1/2** o **⬅️ Página anterior · 2/2** como un
solo botón ancho, que abre la otra página. En inglés usa **Next page ➡️ · 1/2**
y **⬅️ Previous page · 2/2**. Con tres o más páginas conserva flechas utilizables
y contador; con una sola, no muestra paginación. Debajo sigue una única fila con
Volver a tienda y Menú principal. Los callbacks `shop:cats:<página>` no cambian.
Este ajuste solo modifica `store_ui.py`, sus traducciones y las expectativas de
categorías; la paginación de productos permanece intacta.

Se añadieron nueve pruebas en `tests/test_category_pagination.py` para los tres
casos, ambos idiomas, orden y nombres, callbacks, regreso a la página original y
edición del mismo mensaje. Se intentaron esas pruebas y la suite completa, pero
Python devuelve Acceso denegado en este entorno: no llegaron a ejecutarse.
El total actual es de **609 pruebas definidas**; la sección de validación inferior
documenta las 600 de la etapa anterior.

## Controles de regreso

- Listado general: **⬅️ Volver a tienda** y **Menú principal**, en una fila.
- Listado de una categoría: **⬅️ Volver a categorías** y **Menú principal**, en una fila.
- Selección de categorías: **⬅️ Volver a tienda** y **Menú principal**, en una fila.
- Ficha abierta desde un listado: un único regreso, **⬅️ Volver a productos**.

Los filtros Todos/Disponibles/Agotados siguen en el listado general, con la marca
✅ del activo. No se repiten en las fichas. Se conservan Consultar compra y los
pasos de consulta desactivada ya existentes; este ajuste elimina regresos
duplicados, no funciones del producto. Los callbacks de detalles y de consulta
siguen regresando al producto correcto.

Las rutas codifican categoría, filtro y página. El regreso a categorías conserva
también la página de su selección. Si disminuye el catálogo, la página se ajusta
al último índice válido del mismo conjunto. Un producto desaparecido ofrece
solo el regreso a su listado, sin abrir el catálogo general por accidente.

No aparece Vista clásica. Se retiró Actualizar productos de los listados porque
no ofrecía una operación distinta: usaba la misma consulta y caché. Sus callbacks
antiguos permanecen compatibles; no se modifica la frecuencia de las APIs.

Las etiquetas de regreso se traducen localmente al inglés. Las flechas, el
contador y los regresos mantienen estilo normal. Los colores de productos,
acciones y filtros no cambian.

## Fichas

Se retira la fila de estado añadida por el bot, incluida «Estado: Disponible ·
stock actualizado» y su equivalente inglés. Siguen visibles nombre original,
precio final, stock, vendidos fiables y la descripción original en cita HTML.
Un stock confirmado cero muestra `Stock: 0`; uno desconocido o no verificado
muestra `Stock: Por confirmar` / `Stock: Unconfirmed`. No se convierte en agotado.

No se filtra ni reescribe la descripción original, aunque contenga palabras como
Estado o Status: solo se elimina la etiqueta generada por nuestra interfaz.
Los formatos HTML, enlaces y alternativas para textos extensos se conservan.

Los avisos automáticos, Buy Now, sus callbacks, los destinatarios, la detección,
la cola y el control de envíos permanecen intactos. Las fichas abiertas desde
avisos conservan su navegación especial existente. Compras, pagos y recargas
continúan desactivados; no hay cambios en SQLite, migraciones ni configuración.

## Archivos y pruebas

Producción modificada:

- `jv_supply/catalog_ui.py`: paginación compartida, pie compacto y eliminación de la fila de estado.
- `jv_supply/store_ui.py`: uso de esa paginación, pie según el origen y regreso único de las fichas.
- `jv_supply/i18n.py`: traducción de los regresos con flecha.

Pruebas nuevas: `tests/test_compact_pagination.py`, con **17 métodos** para primera,
intermedia y última página, listados de una página y vacíos, filtros repetidos,
categorías, regresos, producto desaparecido, cambio del total, contador funcional,
edición del mismo mensaje, idiomas y conservación de datos comerciales.

Expectativas anteriores actualizadas, sin eliminar métodos:

- `tests/test_catalog_pages.py`, `tests/test_catalog_assets.py`, `tests/test_compact_catalog.py`.
- `tests/test_category_navigation.py`, `tests/test_storefront.py`, `tests/test_native_commands.py`.
- `tests/test_languages.py`, `tests/test_market_freshness.py`, `tests/test_public_catalog_ui.py`.
- `tests/test_product_summaries.py`, `tests/test_restock_integration.py`, `tests/test_restock_presentation.py`, `tests/test_stock_policy.py`.

También se actualizaron README y este documento. Los auxiliares locales
`.runtime/compact-pagination-before.json` y `.runtime/check-compact-pagination.cjs`
permiten comparar huellas y comprobar que los 583 métodos anteriores siguen
definidos. No contienen claves de API ni datos personales.

Hay **600 pruebas definidas**: las 583 anteriores más 17 nuevas. Se intentó ejecutar
el grupo de navegación, el archivo nuevo y la suite completa, pero el Python base
del entorno devuelve **Acceso denegado**. Ninguna prueba Python llegó a ejecutarse;
no se afirma que la suite pase.

Sí finalizaron correctamente los auxiliares Node de revisión léxica (91 archivos
Python; no es compilación), comparación de 61 componentes protegidos —incluidos
restock completo, Buy Now, comandos, entrega, proveedores, precios, esquemas y
.env—, conservación de los métodos anteriores, capturas y política de stock con
SQL en memoria. No sustituyen la suite ni una comprobación visual en Telegram.
El desarrollo no inició el bot, no publicó avisos y no abrió la base comercial.

## Validación desde PowerShell

Con el bot detenido y desde la carpeta del proyecto:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_compact_pagination tests.test_catalog_pages tests.test_category_navigation tests.test_storefront -v
if ($LASTEXITCODE -ne 0) { throw "Revisar la navegación antes de iniciar el bot" }

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "No iniciar JV Supply: la suite falló" }
```

Tras la validación y el arranque manual del propietario, revisar en español e
inglés: Tienda → Categorías → producto → Volver a productos → Volver a categorías.
Repetir en Ver todos los productos con cada filtro. Comprobar una categoría de
una página y otra de varias, sin generar reposiciones ni avisos de prueba.
