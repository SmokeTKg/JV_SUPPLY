# Integración Canboso / Bite Store

La ampliación posterior de interfaz está en [Tienda bilingüe](TIENDA_BILINGUE.md):
menú de cinco opciones, categorías y vista clásica, cuenta/historial e idiomas,
SQLite 7 y 457 pruebas definidas. Los recuentos de proveedores y el motor comercial
descritos aquí se conservan; el menú de siete botones corresponde a la versión anterior.

El adaptador de Bite Store está conectado al catálogo y al monitor existentes.
No se reconstruye el bot ni se añaden menús de proveedores. La comprobación real
de conectividad procede de las capturas obtenidas desde PowerShell; este entorno
no puede ejecutar Python ni abrir conexiones externas. Queda por ejecutar la suite
Python y comprobar el proceso del bot con el código actualizado.

## Cantidades comprobadas

Captura completa del **31 de octubre de 2026, 21:29 UTC**:

| Fuente | Resultado real |
| --- | --- |
| Canboso | 124 productos, 124 IDs únicos; 4 cantidades de stock sin confirmar. |
| Bite Store | 147 productos únicos: página 1 de 100 y página 2 de 47. |
| Catálogo combinado de esa captura | 271 ofertas; 28 páginas de 10 como máximo. |
| Moneda de Bite Store | USD en los 147 productos. |
| Stock de Bite Store | 116 con stock positivo, 31 agotados, ninguno desconocido. |
| Promociones activas observadas | Ninguna Flash Sale ni descuento porcentual activo. |
| Pedidos / anuncios durante la validación | Ninguno. |

La primera respuesta `.runtime/bite-products-live.json` declaraba **168** productos
y solo contenía los primeros 100. Una consulta posterior completa declaró **147**
y devolvió exactamente 100 + 47, sin duplicados. Son capturas de momentos distintos;
no se fija artificialmente el catálogo en 168 ni se presentan datos antiguos como
stock actual. Los totales pueden cambiar en nuevas consultas del proveedor.

Las respuestas y el manifiesto quedan locales en `.runtime/`. Los verificadores
solo muestran agregados; nunca claves, contenido privado ni nombres de clientes.
Las capturas no se importan al inventario como una sincronización fresca.

## Contrato y precios de Bite Store

Se consultaron las páginas oficiales `/docs`, `/api-docs/` y la especificación
OpenAPI enlazada por ellas. Las copias públicas son
`.runtime/bite-api-docs-live.html` y `.runtime/bite-openapi-live.json`.

GET `https://reseller.bite-store.com/v1/products` usa `X-API-Key`. OpenAPI documenta
`page` y `per_page` (100 por defecto, máximo 500), además de búsqueda/categoría.
El adaptador usa el tamaño predeterminado y valida `products`, `count`, `page`,
`perPage` y `total` de cada respuesta antes de solicitar las páginas restantes.
Un fallo, cambio de total/tamaño, página repetida o ID duplicado invalida toda la
consulta: no entrega un catálogo parcial para caché ni para detectar eventos.

| Campo de API | Uso |
| --- | --- |
| `id` | ID original, separado de Canboso mediante la identidad del proveedor. |
| `name` | Nombre completo sin prefijos, cambios de capitalización ni reconstrucción. |
| `description` | Texto original; las fichas y detalles conservan el diseño existente. |
| `currency` | Moneda explícita de la API; no se supone USD si falta. |
| `price` | Cotización efectiva entregada por el servidor. |
| `tierAppliedAtQuantity` | Debe confirmar una unidad; no se usa un precio mayorista como individual. |
| `normalPrice` | Precio de referencia, conservado como metadato. |
| `priceType`, `promotion` | Contexto del precio, conservado sin recalcular descuentos. |
| `stock`, `inStock` | Cantidad y disponibilidad verificadas; un dato desconocido no se convierte en cero. |
| `sold`, `categoryId`, `deliveryType`, `emoji` | Datos originales compatibles con el modelo existente. |

Todos los productos reales capturados tienen `priceType=normal`, cantidad cotizada
1 y `price=normalPrice`. Las pruebas simulan promociones para comprobar que `price`
no recibe un segundo descuento; no se afirma haber observado una promoción activa
real. No se aplican a una unidad las tarifas de `quantityTiers`.

El motor monetario existente aplica el **30 %** global al precio efectivo, con
Decimal y redondeo por moneda. Conserva también sus reglas persistentes de precios;
no se editan reglas manuales ni se modifica la API original. Por ejemplo, el caso
simulado 7.25 USD produce 9.43 USD. El ejemplo nunca se publica como producto real.

## Catálogo y restock

- Canboso conserva su integración. En modo `auto` se mantiene el orden relativo de
  los productos históricos presentes y se añaden los nuevos en el orden de la API.
  La instantánea original de 123 productos permanece intacta. La comparación previa
  con los 124 IDs mostró 118 comunes, 6 adicionales y 5 ausentes, sin duplicados;
  no se fabricaron anuncios con esa comparación histórica.
- Bite Store conserva el orden entre páginas. IDs iguales o nombres iguales entre
  proveedores son ofertas independientes, identificables por proveedor.
- Continúan diez ofertas por página, ficha breve, Ver detalles, navegación mediante
  edición del mensaje, bienvenida limpia y los siete botones del menú.
- La caché SQLite por proveedor/cuenta sigue disponible durante fallos temporales,
  identificada como guardada y con disponibilidad sin confirmar.
- Ambos monitores se conectan al mismo ciclo de vida de la aplicación Telegram.
  No se inicia otro polling. Cada proveedor mantiene su inventario, referencia,
  eventos y cuota independientes.
- La primera sincronización **en vivo y completa** de Bite Store solo establece
  referencia. Las posteriores detectan aumentos reales y productos nuevos.
- Se reutiliza la cola persistente con identidad de evento/destinatario y enlaces
  profundos al producto. Los límites de Telegram se comparten entre proveedores,
  respetando Retry-After, silencios y bloqueos.
- La detección solo recibe respuestas HTTP exitosas recién verificadas. Ni la caché
  de navegación ni los archivos de captura generan reposiciones.
- Consulta inicial cada 60 segundos por proveedor. Entre páginas de Bite Store se
  deja un mínimo conservador de 2.01 segundos. HTTP 429 conserva Retry-After y no
  produce reintentos continuos; una exploración que excede 60 segundos se rechaza.
- INFO conserva arranque, cambios, entregas y errores relevantes; ciclos sin cambios
  y estadísticas repetitivas quedan en DEBUG y no se envían a clientes.

Compras, pagos, recargas y pedidos reales siguen desactivados. El adaptador solo
expone GET de productos; no se llama a balance ni a POST `/v1/orders`.

## Preparación comercial posterior — 5 de noviembre de 2026

El párrafo anterior describe el adaptador de catálogo. El cliente separado
`providers/bite_purchase.py` prepara POST `/v1/orders` con `Idempotency-Key` y
GET `/v1/orders/{id}`. Ambos permanecen desactivados por defecto. Solo admite
entrega `automatic`/`text`, unidades completas y coste Decimal autorizado.
Archivos, productos manuales y modos desconocidos no se habilitan automáticamente.

Los rechazos POST documentados 402, 403 y 422 se distinguen de un timeout,
respuesta inválida o error 5xx. Se registra un motivo controlado en la auditoría
existente; el pedido queda en revisión, sin otra compra ni entrega. Un ID conocido
se conserva transaccionalmente para recuperación por GET. Sin ID, un timeout no
permite repetir el POST. La API capturada no documenta búsqueda por clave de
idempotencia ni un límite de precio atómico: necesitan confirmación del proveedor.

[Canboso Swagger](https://canboso.com/api/swagger/) sí anuncia POST
`/api/v2/telegram-buyer/purchase`, además de GET de productos y saldo. El índice
público consultado identifica Buyer API 2.1.0 y los esquemas `PurchaseRequest` y
`PurchaseResponse`, pero no permitió obtener sus campos. La captura anterior de
productos del proyecto corresponde a 2.2.0; no se supone compatibilidad. Falta el
OpenAPI actual completo, ubicación de autenticación, parámetros y ejemplos de
compra/errores, consulta y recuperación de pedidos e idempotencia. Por ello no se
implementa un transporte de compra inventado. El normalizador de entrega existente
no equivale a una integración de compra real.

Se añaden 17 pruebas en `tests/test_bite_purchase_connection.py`: HTTP Bite
simulado conectado al arnés existente Wallet/NOWPayments, autorización previa,
duplicados, stock agotado, rechazos, timeout, reinicio, recuperación por GET,
fallo de persistencia y entrega privada incierta. No se realizaron operaciones
externas ni se abrió SQLite comercial. La ejecución Python queda pendiente de
confirmación en PowerShell; no se presentan estas pruebas como aprobadas.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_bite_purchase_connection tests.test_stars tests.test_complete_demo -v
```

No se cambia la selección de métodos de pago en esta tarea. Los coordinadores
Wallet/NOWPayments usados por el ensayo siguen aislados y no autorizan compras
reales; un cliente Bite live no puede ejecutarse con su recibo `simulation`.
Además, [Telegram exige Stars para bienes digitales dentro del bot](https://core.telegram.org/bots/payments-stars):
no puede declararse habilitable comercialmente el recorrido Wallet/USDT solicitado
sin resolver ese requisito de plataforma. El restock y el bot activo no se tocaron.

### Continuación: contratos y conexiones de proveedores

Se conserva el trabajo anterior y no se cambian métodos de pago, checkout,
restock, credenciales, bases comerciales ni procesos activos. No se ejecutó
Python, por indicación del propietario. No se habilita ningún efecto comercial.

- **Canboso:** la documentación pública anuncia productos, balance y compra.
  El lector web no pudo obtener `swagger-ui-init.js`; los GET públicos de
  documentación desde el proceso local terminaron en `EACCES`. No hay un OpenAPI
  actual completo de compras verificado en el proyecto. Siguen pendientes
  `PurchaseRequest`, `PurchaseResponse`, `BalanceResponse`, autenticación de esas
  operaciones, errores e idempotencia. No se deduce un endpoint de recuperación
  ni la autenticación de compra a partir del GET de catálogo. El normalizador de
  cadenas de entrega existente no es una compra por API implementada.
- **Bite:** se reutiliza `.runtime/bite-openapi-live.json` (API 1.7.0), cuya
  descripción general documenta 401, 402, 403, 404, 409, 429 y 502. No se pudo
  revalidar su vigencia en línea. Los rechazos POST 401/404/409 ahora tienen
  motivos persistentes distintos de un timeout; 429 y 5xx permanecen inciertos,
  sin reintento de compra. El GET de recuperación conserva el ID aunque falle.
  Se añade `balance_document()` para GET `/v1/balance` con `x-api-key`; su
  respuesta OpenAPI tiene esquema `{}` y no se inventan nombres de campos ni
  se utiliza el documento como saldo USD disponible.
- **Unicidad:** la restricción histórica `UNIQUE(product_id,provider_order_id)`
  no impedía reutilizar una referencia entre productos distintos del mismo
  proveedor. Ahora se comprueba bajo `BEGIN IMMEDIATE`, antes de persistir
  contenido y durante la retención para revisión. Un conflicto queda auditado,
  no comparte entrega ni provoca otro POST. Referencias iguales de proveedores
  distintos permanecen independientes. No se modifica ninguna tabla o migración.
- **Pagos y rentabilidad:** los coordinadores Wallet/NOWPayments existentes
  siguen aislados: `CheckoutIntegration` exige simulación y el poller operativo
  conserva `finished` para revisión, sin emitir un recibo financiero real. No se
  conecta un recibo simulado a HTTP comercial. La autorización real sigue
  pendiente; no es una activación mediante una sola bandera. Se conserva el
  recargo coste × 1.30 y el evaluador Decimal de costes y comisiones, que bloquea
  tarifas desconocidas. Sin precio por cantidad verificable o garantía sobre
  cambios entre consulta y compra, no se declara habilitado el producto.

Se añaden **10 pruebas** y se amplían **3 existentes** del módulo Bite, que queda
con **27 métodos de prueba**. Cubren saldo sin esquema inventado, precisión
Decimal, 401/404/409 persistidos, cambios de precio antes/después del POST,
despachos concurrentes, referencias duplicadas entre productos, aislamiento entre
proveedores y comprador incorrecto. El caso Canboso añadido prueba solamente la
frontera normalizada del repositorio; no afirma validar un contrato HTTP ausente.
Pasaron 17 comprobaciones SQL con Node/SQLite **en memoria** y el control léxico
de 3 archivos; ninguno sustituye la ejecución Python, que queda pendiente.

Validación enfocada, desde la raíz del proyecto:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_bite_purchase_connection -v
```

Regresión del coordinador compartido, después de aprobar ese módulo:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_complete_demo tests.test_checkout_integration -v
```

Archivos de esta continuación: `providers/bite_purchase.py`, `orders.py`,
`tests/test_bite_purchase_connection.py` y este documento. La siguiente acción
externa concreta es aportar el OpenAPI vigente de Canboso, sin claves, con los
esquemas anteriores y cualquier operación de consulta/recuperación documentada.

### Canboso: avance verificable sin contrato de compra inventado

Los nombres de `PurchaseRequest` y `PurchaseResponse` confirmados por el
propietario no prueban tipos, valores predeterminados, nulabilidad ni la
estructura interna de `order`, `payment` y `delivery`. La búsqueda autónoma en
archivos y documentación pública no recuperó esos modelos; el navegador de esta
sesión tampoco pudo conectarse. POST, saldo y recuperación siguen bloqueados,
sin solicitar credenciales ni más inspecciones al propietario.

`CanbosoProvider.preflight_purchase()` reutiliza el GET de productos autenticado
ya verificado, sin caché, SQL ni cambios del monitor. Comprueba identidad, stock
y coste Decimal de una unidad. Retiene IDs ambiguos, moneda/coste diferentes,
stock desconocido, cantidades sin cotización verificable y datos de cliente no
modelados. Devuelve un `Product`, nunca una autorización ni una entrega ficticia;
no está registrado como adaptador de compra. El catálogo/restock conserva su
filtrado anterior. No se modifica Bite ni los métodos de pago.

Se añaden 17 pruebas sin SQLite en `test_canboso_purchase_connection.py`. Se
corrige además el fixture decimal de Bite: el modelo Money permite hasta seis
decimales; se compara `2.000123` con una respuesta diferente por `0.000001`, sin
reducir la exigencia de igualdad exacta. No se ejecutó Python en esta sesión.

Un único comando enfocado para PowerShell:

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_canboso tests.test_canboso_purchase_connection tests.test_bite_purchase_connection -v
```

## Configuración y arranque

No se ha modificado `.env` ni la configuración activa de notificaciones. La clave
ya está configurada localmente. Los valores existentes deben conservarse:

```dotenv
GLOBAL_MARKUP_PERCENT=30
RESTOCK_ENABLED=true
RESTOCK_PRIVATE_ENABLED=true
RESTOCK_INTERVAL_SECONDS=60
BITE_STORE_INTERVAL_SECONDS=60
BITE_STORE_TIMEOUT_SECONDS=15
```

Los dos últimos son opcionales, con esos valores por defecto. `BITE_STORE_API_KEY`
debe permanecer solo en `.env`; `.env.example` contiene la variable vacía. El canal
sigue siendo opcional. No hace falta habilitar un interruptor adicional para Bite.

Solo cuando la suite completa siguiente termine en **OK**, detener con Ctrl+C el
proceso actual y arrancar **ese único proceso** con `python -m jv_supply`; no abrir
una segunda instancia. Si hay fallos o la suite no puede ejecutarse, no iniciar el
bot. Con INFO deben aparecer los arranques de ambos proveedores.
La primera consulta completa de Bite fija referencia sin anunciar su inventario
existente. Los interruptores activos permiten anuncios de cambios reales posteriores;
no se deben fabricar incrementos ni mandar mensajes de prueba como eventos reales.

## Validación disponible

**412 pruebas Python definidas**, incluidas las 21 de `tests/test_bite_store.py`
y tres nuevas de fichas y numeración multiproveedor. Cubren contrato observado, nombres, moneda,
precio efectivo/promociones, paginación completa, páginas inconsistentes, 429,
stock desconocido, referencia intacta ante fallos, reposiciones sucesivas,
reinicios sin duplicados y conexión de ambos monitores al mismo arranque.

La ejecución de 393 pruebas comunicada por el usuario produjo 123 fallos de
subpruebas en una sola prueba de fichas. El conjunto simulado de esa prueba seguía
conteniendo 123 productos: su total era correcto. La expectativa antigua omitía
la línea `Proveedor: …` entre nombre y precio, presente en todas las fichas con
varios proveedores. Se conserva esa información y se corrige la expectativa.
No se cambia el render, el recargo, el inventario ni el motor de restock.

Las pruebas añadidas comprueban independientemente las 123 fichas originales de
Canboso (campos públicos de la instantánea en un fixture versionable), las 271
fichas combinadas y los totales 123, 124, 271, 272 y 262 en el mismo catálogo
simulado. Verifican ambos proveedores, detalles, nombres, monedas, precio con
30 %, stock, vendidos, disponibilidad y botones ya emitidos tras cambiar el total.
Las expectativas se calculan a partir de los productos de cada escenario; 271
no se convierte en un valor fijo de producción. Toda SQLite usada es temporal.

Se intentó ejecutar el grupo específico y la suite completa. En este entorno
Windows deniega el intérprete Python base al que apunta `.venv`: **cero pruebas
Python ejecutadas aquí**. El usuario confirmó posteriormente que las 396 anteriores
pasaron. La [corrección de imágenes y botones de restock](CORRECCION_AVISOS_RESTOCK.md)
añade 16 casos; no se afirma que las 412 hayan pasado. El bot no se inicia durante
esta corrección y debe permanecer detenido hasta aprobar la suite ampliada.

Sí se ejecutaron correctamente cuatro verificadores independientes con Node:
capturas completas/IDs/moneda/stock, aislamiento y cuotas SQLite, preparación de
68 sentencias SQL reales y conservación de la instantánea original con su hash.
Estos verificadores no sustituyen la suite Python ni una prueba del bot en Telegram.

Ejecutar desde PowerShell, en la raíz del proyecto:

```powershell
node .runtime/check-bite-capture.cjs
.\.venv\Scripts\python.exe -m jv_supply.verify_catalog_capture
.\.venv\Scripts\python.exe -m unittest tests.test_product_summaries -v
.\.venv\Scripts\python.exe -m unittest tests.test_bite_store tests.test_multiprovider tests.test_restock_diagnostics -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

El validador Python usa los adaptadores, precios y pantallas reales contra las
capturas completas. Verifica las 28 páginas y las 271 fichas en SQLite temporal;
no abre la base comercial, no consulta la API y no envía anuncios. Solo imprime
resúmenes. Una captura de otro momento puede producir cantidades distintas.

Para actualizar posteriormente la evidencia HTTP, sin compras ni mensajes:

```powershell
node .runtime/fetch-bite-catalog.cjs
```

## Archivos de esta finalización

`jv_supply/providers/bite_store.py`: decodificador y consultas paginadas.
`jv_supply/catalog.py` y `jv_supply/restock_store.py`: metadatos públicos de precios
sin pérdida decimal, compatibles con los registros anteriores. No se requiere
otra migración SQLite (continúa versión 6), ni se altera la base real.
`tests/test_bite_store.py` y `tests/test_multiprovider.py`: pruebas del contrato
verificado y conservación explícita del modo de inspección sin decodificador.
`jv_supply/verify_catalog_capture.py`: validación manual aislada.
Herramientas auxiliares locales en `.runtime/` y documentación en español actualizada.
