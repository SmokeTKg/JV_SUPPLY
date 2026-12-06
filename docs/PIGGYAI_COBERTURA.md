# PiggyAi / Canboso: cobertura de extracción

## Estado de la evidencia

Este es un informe de implementación y de lagunas, no el resultado de una extracción
real. En esta sesión el Python de `.venv` no pudo abrir su intérprete base por
«Acceso denegado». No se ha leído la clave mediante herramientas, no se ha consultado
la cuenta y no se han creado archivos de ejemplo que aparenten ser datos reales.

El contrato de productos utilizado es el Buyer API 2.2.0 / OpenAPI 3.0.3 aportado
por el usuario desde `swagger-ui-init.js`. La interfaz pública
[Swagger](https://canboso.com/api/swagger/) no permitió recuperar aquí los demás
contratos. El índice público que pudo leerse mostraba una versión anterior; no se
utilizó para inventar autenticación ni estructuras adicionales.

| Área | Fuente y cobertura | Estado |
| --- | --- | --- |
| Catálogo | GET `/api/v2/telegram-buyer/products`, query `key`, clave propia desde `.env` | Extractor implementado; consulta real pendiente |
| Campos | Documento completo y cada elemento de `products`, incluidos campos desconocidos, duplicados y registros no estándar | Implementado sin el filtrado del catálogo comercial |
| Orden | Posición del array desde cero | Conservado en JSON y SQLite |
| Precios y monedas | Valores originales, Decimal y texto SQLite; sin conversión ni recargo en el archivo fuente | Implementado |
| Tipos, promociones, requisitos | Conservados como se reciben, sin deducir su semántica comercial | Implementado |
| Imágenes | Solo `product.image`, URL pública validada; bytes originales, SHA-256 y procedencia | Implementado, comprobación real pendiente |
| Autenticidad de marca | Asociación declarada por el proveedor y acceso público no prueban por sí solos titularidad ni licencias de marca | Requiere evidencia adicional para afirmaciones independientes |
| Saldo propio | Conocida la ruta GET `/api/v2/telegram-buyer/balance` | Falta verificar autenticación, parámetros y respuesta; no consultado |
| Historial propio | No se recibió una operación OpenAPI de historial | Falta ruta, método, autenticación, paginación y esquema; no consultado |
| Menús de PiggyAi | No se proporcionaron capturas ni descripciones de pantallas | Sin evidencia visual; no se infieren pantallas |
| Compras, pagos, recargas | No forman parte del extractor | Desactivados |
| Bases internas y funciones administrativas ajenas | No forman parte del diseño | Sin acceso |

## Archivos resultantes cuando se ejecute

Dentro de `data/extraction/`, excluido de Git:

- `piggyai.sqlite3`: instantáneas, proyección consultable, posiciones, estado de sincronización y evidencia de imágenes.
- `snapshots/<id>.json`: respuesta completa, preservando el texto original cuando no requiere redacción de credenciales.
- `snapshots/<id>.md`: informe generado con fecha, origen de evidencia, conteos, estructura observada y lagunas.
- `images/<sha256>.<formato>`: originales públicos válidos; no son las versiones JPEG normalizadas para Telegram.

SQLite es la fuente de recuperación: si la exportación JSON falla tras guardar una
instantánea, queda marcada pendiente y se reexporta en la siguiente ejecución.
Los registros se indexan por instantánea y posición, nunca por un ID supuestamente
único. No se borran versiones anteriores ni se reemplaza un catálogo anterior por
una respuesta de error. No se afirma acceso a páginas ocultas o productos fuera de
los devueltos por el endpoint; no se inventan parámetros de paginación de la API.

## Separación de evidencia

1. **API consultada realmente:** los datos que produzca una ejecución con la clave propia se etiquetan `api`, con fecha. El informe identifica las reutilizaciones de caché.
2. **Datos simulados:** las pruebas usan `simulado`, transportes HTTP locales y claves ficticias; sus archivos solo viven en directorios temporales.
3. **Evidencia visual:** pendiente de capturas o información proporcionadas por el titular. No se mezcla con campos API.
4. **Implementación propia:** menús de JV Supply, navegación, precios, persistencia y sincronización pertenecen a nuestro código; no prueban cómo funciona el bot original.

Para incorporar capturas posteriormente se necesitará: identificador de evidencia,
fecha, pantalla de origen, textos y botones visibles, acción realizada y destino
observable. Elementos no visibles, datos ocultos y comportamientos no probados deben
permanecer como desconocidos. No se incluyen contraseñas, códigos ni claves en esa
evidencia.

## Funcionalidades reproducibles con implementación propia

- Catálogo de la cuenta con nombres, orden y disponibilidad originales.
- Fichas e imágenes asociadas por el proveedor, sin sustituir marcas ni crear portadas.
- Precios finales calculados mediante el motor existente y recargo global inicial del 30%.
- Actualización periódica, navegación y detalle de atributos sin realizar compras.
- Informes de cobertura, comparación futura de instantáneas y diagnóstico de campos nuevos.

El diseño exacto de los menús de PiggyAi necesita evidencia visual. El saldo y el
historial necesitan sus contratos. La aplicación de promociones, garantías y
requisitos no se reproduce mediante suposiciones. Las compras y los pagos quedan
fuera de esta fase aunque haya un endpoint conocido de compra.

## Límites y protección de credenciales

Se reserva como máximo una consulta de catálogo por minuto en la base de extracción,
con reserva transaccional por cuenta y global. El bloqueo sobrevive reinicios y un
429 prolonga la espera según `Retry-After`. Esto no controla otros programas ni
instancias con distintas bases que compartan la misma IP o clave: coordínalos.

La clave solo se carga del entorno. No se acepta como argumento de consola ni se
guarda en documentos, informes, URLs de procedencia o columnas. Se redactan sus
apariciones conocidas si el proveedor la reflejara en la respuesta; esa excepción
se contabiliza y prima sobre conservar una credencial. La clave y el token Telegram
se excluyen también de los logs. SQLite utiliza una huella SHA-256 irreversible de
ámbito para aislar cuentas y cachés; no es una credencial y no se incluye en el JSON
ni en el informe. Una copia de esta base sigue siendo información privada de la cuenta.

Las imágenes solo se descargan con el origen declarado, sin adjuntar la clave del
catálogo. Si una URL incluye una credencial redactada, no se intenta usarla. Se
rechazan archivos locales, hosts no públicos, redirecciones inseguras y contenido
no decodificable. La validez técnica de un archivo se distingue de la autenticidad
independiente de la marca.

## Validación realizada

Se añadieron 18 pruebas Python para extracción, persistencia, sincronización e
imágenes, con 132 pruebas declaradas en total. Se intentó ejecutar tanto la suite
específica como la completa y el extractor; el intérprete base devolvió «Acceso
denegado» antes de ejecutar Python. No hay resultados aprobados de esas pruebas
en esta sesión ni datos reales extraídos.

Sí pasaron seis comprobaciones del esquema usando SQLite en memoria mediante Node,
disponible en el entorno: creación repetible de cuatro tablas, conservación de IDs
duplicados por posición, precisión decimal como texto, integridad referencial,
evidencia y caché negativa de imágenes, e integridad general SQLite. Se corrigió un
desfase de parámetros de inserción encontrado durante esta comprobación. Node no
es una dependencia de JV Supply y estas comprobaciones no sustituyen las pruebas Python.
