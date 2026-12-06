# Tienda: elegir categorías o catálogo general

## Problema y corrección

«Vista clásica» usaba el mismo callback `shop:classic` en la cuadrícula y dentro de
los productos de una categoría. Ese callback abría siempre el conjunto general;
por eso TikTok perdía su contexto. También se restablecía el filtro a Todos al
volver a entrar en una categoría, aunque su página sí se hubiera recordado.

La entrada de **Tienda**, tanto por botón como por `/tienda`, ofrece ahora:

- **Explorar categorías** → cuadrícula de categorías actuales, en dos columnas.
- **Ver todos los productos** → catálogo general completo, desde Todos y página 1.
- Volver al menú.

En inglés: Browse categories / View all products / Back to menu. La cuadrícula
incluye Volver a tienda. Dentro de una categoría y sus fichas no se genera ningún
botón Vista clásica ni un acceso implícito al conjunto general. Se conserva Volver
a categorías y la navegación propia del producto.

Los botones antiguos `shop:classic` abren la pantalla de elección. No llevan
directamente al catálogo general desde un mensaje anterior. Los callbacks propios
de listados ya emitidos mantienen la categoría, filtro, página y producto.

## Contexto y páginas

Los callbacks continúan incluyendo categoría, filtro y página. Volver a ficha y
después a productos recupera el mismo conjunto y posición. Al abrir otra vez una
categoría se recuperan su filtro y página guardados; Volver a categorías conserva
la página de la cuadrícula. Se utiliza el almacenamiento de preferencias existente,
sin nuevas tablas ni migraciones.

Ver todos los productos es una elección explícita para abrir el catálogo completo,
con Todos seleccionado y la primera página. Los filtros Disponibles/Agotados y
sus conteos dinámicos permanecen; el stock desconocido no se considera agotado.
Las listas existentes conservan su filtro y página al regresar desde una ficha.

Se ocultan las flechas que solo repetirían la página actual: ninguna en un listado
de una sola página, ninguna flecha anterior en la primera y ninguna siguiente en
la última. Se conserva el contador en los listados y la paginación de diez ofertas.
La cuadrícula de categorías aplica los mismos límites a sus propias páginas.

El ajuste se hace en `StoreView`; no cambia la selección, clasificación, IDs, orden,
precios ni el render de las descripciones. Las 271 ofertas y 29 categorías de la
última captura, incluido TikTok con cuatro ofertas, siguen siendo una referencia
histórica; ningún total se fija en producción.

Los colores existentes de productos y filtros se conservan. Las dos entradas de
tienda usan azul y verde respectivamente, mediante el helper oficial existente.
Los regresos, flechas, contadores y categorías mantienen estilo normal.

## Pruebas y ejecución

Se agregan **15 pruebas** en `tests/test_category_navigation.py`, para un total de
**550 definidas**, conservando los 535 métodos anteriores. Cubren:

- Tienda → Categorías → TikTok → cuatro productos → Volver a categorías, en ES/EN.
- Ausencia de acciones hacia el catálogo general dentro de una categoría.
- Catálogo completo, filtros repetidos y stock desconocido.
- Una y varias páginas, sin flechas inactivas.
- Fichas/detalles con regreso a categoría, filtro y página.
- Regreso a la página de la cuadrícula, reentrada y reinicio.
- Categorías y productos desaparecidos; botones antiguos de Vista clásica.
- Totales posteriores variables, IDs iguales entre proveedores, precios y colores.
- Conservación de descripciones, idioma, datos comerciales y estado de restock.

Las pruebas antiguas se adaptan a la nueva pantalla de entrada y al retiro de
flechas inactivas. No se eliminan casos ni se reintroducen controles retirados.

Se intentaron el grupo afectado y la suite completa, pero el entorno sigue
denegando acceso al Python base de `.venv`: **cero pruebas Python ejecutadas aquí**.
No se afirma que las 550 hayan aprobado. Pasaron los controles independientes de
SQL en memoria, capturas y conservación de la instantánea original; también el
control léxico auxiliar. Se comprobaron huellas de 61 componentes existentes sin
cambios, incluidos APIs, comandos, precios, detalles, restock, configuración y
esquema. Esos controles no sustituyen Python ni validar Telegram en ejecución real.

Desde PowerShell, sin arrancar el bot:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_category_navigation tests.test_storefront tests.test_native_commands tests.test_languages -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

No hace falta modificar `.env`, BotFather o SQLite. No se inició el bot, no se
enviaron anuncios ni se modificó la base comercial durante esta intervención.

## Archivos

Producción: `jv_supply/store_ui.py`, `jv_supply/i18n.py`.

Pruebas nuevas: `tests/test_category_navigation.py`. Adaptadas:
`tests/test_storefront.py`, `test_public_catalog_ui.py`, `test_languages.py`,
`test_native_commands.py`, `test_compact_catalog.py`, `test_restock_integration.py`
y `test_restock_presentation.py`. Estos dos últimos solo actualizan la navegación
de prueba al abrir la tienda; los anuncios y el motor de restock no cambian.

Documentación: README y este archivo.
