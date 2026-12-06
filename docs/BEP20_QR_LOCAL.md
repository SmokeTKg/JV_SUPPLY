# QR local del checkout USDT BEP20

> Estado actual comunicado por el propietario: QR original validado, imagen
> encuadrada en memoria y **1193 pruebas aprobadas** antes de este ajuste.
> La presentación vigente del caption se describe a continuación. Los apartados
> de preparación y encuadre conservan el registro de las fases anteriores.

## Caption compacto estilo Piggy (ajuste actual)

### Dirección en bloque nativo de código

La dirección del destino compartido ya validado se presenta una sola vez como
`<pre>dirección</pre>`, con `parse_mode='HTML'`, debajo de la misma foto.
Todo el resto del caption se escapa como texto, incluidos referencia, avisos y
valores dinámicos. Se conserva una versión plana íntegra para las alternativas
de texto; las etiquetas no cuentan como contenido visible del límite del caption.
La imagen, su lectura y su encuadre permanecen intactos.

La [Bot API oficial](https://core.telegram.org/bots/api#html-style) admite `pre`;
[Telegram Tips](https://t.me/TelegramTips/401) documenta pulsar un bloque de código
para copiarlo de forma nativa. Por ese soporte documentado se retira el botón
independiente de copia: quedan Consultar pedido y Cancelar pago, con los mismos
callbacks y validaciones. El callback antiguo de dirección sigue disponible para
compatibilidad y aislamiento, pero no se anuncia mediante otro botón.

No se envió un mensaje real ni se probó el portapapeles del cliente del propietario.
La apariencia concreta de la opción de copia depende del cliente Telegram y queda
pendiente de comprobación visual allí; no se simula un botón de Telegram.

Se añaden **3 pruebas** de entidad `pre` íntegra y única, escape de HTML y ausencia
de bloques vacíos. Se actualizan las de envío, edición, alternativa de foto y
botones; se mantienen QR, precisión, DEMO, permisos y ausencia de operaciones
financieras. Recuento estático: **1206 métodos definidos**. Las focalizadas y la
suite completa no arrancaron por «Acceso denegado» del Python base del entorno:
**0 ejecutadas, 0 aprobadas en esta sesión**. Pasó únicamente el control léxico
auxiliar de cuatro archivos Python; no equivale a compilación ni unittest.

Archivos de este ajuste: `jv_supply/bep20_qr.py`, `tests/test_bep20_qr.py`,
`tests/test_bep20_qr_caption.py`, `tests/test_bep20_qr_framing.py` y este documento.
No se modifica `.env`, el original del QR ni lógica financiera. No se reinicia
el bot y no se activan operaciones reales.

Se conserva una única foto con su pie debajo, mediante
`show_caption_above_media=False`. No se añade texto a los píxeles ni una segunda
imagen. El lector, el centrado de 1200 × 1200, la doble validación del QR y la
imagen original permanecen intactos.

En DEMO, el pie muestra la advertencia visible «DEMO — No envíes dinero»,
el importe persistido si existe, la dirección completa una sola vez, la red,
una explicación hipotética del importe neto y las comisiones y la referencia
del pedido. Aclara que comprobar TXID no está disponible en esta vista previa.
No pide transferir fondos ni enviar un TXID. Los textos tienen versión española
e inglesa. Se retiran producto, total USD, vencimiento y detalles internos del
pie; la ficha y confirmación anteriores permanecen intactas.

El importe se lee de `amount_units` del depósito perteneciente al mismo intento
y usuario. El esquema existente solo admite cotizaciones de fuente `simulation`;
no se convierte el total USD ni se introduce una cotización nueva. Se formatea
con Decimal exacto, sin tolerancias, float ni redondeo. Se eliminan únicamente
ceros fraccionarios finales de presentación. Datos ausentes, incoherentes o no
canónicos muestran «pendiente de cotización USDT», dirección y red, sin importe
inventado, instrucciones de transferencia ni solicitud de TXID.

Tras el ajuste del bloque nativo se mantienen Consultar pedido y Cancelar pago,
una sola vez y en filas separadas. Consultar es el control existente para revisar el intento
pendiente antes de que exista una entrega en el historial; conserva comprobación
de usuario, chat, mensaje y caducidad. No consulta RPC ni aprueba pagos. La
copia la gestiona el cliente de Telegram desde el bloque. Tras cancelar o vencer,
se muestra el estado sin controles para pagar.

Cambios de esta fase: `jv_supply/bep20_qr.py`, `jv_supply/i18n.py`, ajustes de
caption en `tests/test_bep20_qr.py` y `tests/test_bep20_qr_framing.py`, este
documento y el archivo nuevo `tests/test_bep20_qr_caption.py`.

Se añaden **10 pruebas**: orden de párrafos en inglés, DEMO, cotización ausente,
precisión exacta, pertenencia de la cotización, datos inválidos, texto alternativo,
controles sin duplicación, cierre, imagen ausente e integración con cotización
persistida y un único mensaje foto/caption. Se mantienen las pruebas de geometría,
lectura nativa y callbacks existentes. Recuento estático: **1203 métodos definidos**.

Se intentaron las focalizadas y la suite completa. Python313 devolvió «Acceso
denegado» antes de arrancar: **0 pruebas Python ejecutadas y 0 aprobadas en esta
sesión**. Solo pasó el control léxico auxiliar de cinco archivos, que no sustituye
compilación ni unittest. No se hicieron envíos reales ni se reinició el bot.

Pendiente de ejecutar en el PowerShell del propietario:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_bep20_qr_caption tests.test_bep20_qr tests.test_bep20_qr_framing -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Preparación inicial (registro anterior)

La integración se limita a presentar el checkout. No cambia Wallet, catálogo,
precios, proveedores, restock, ledger, conciliación, SQLite ni entregas.
La ruta nueva es `BEP20_QR_IMAGE_PATH=` en `.env.example`, vacía. `.env` real
no se modifica. La dirección sigue siendo `BEP20_RECEIVE_ADDRESS`.

Se creó `assets/README.md` para alojar la imagen original del propietario, por
ejemplo `assets/bep20_qr.png`. Ese nombre es una ubicación sugerida, no una ruta
configurada ni un archivo generado. No se identificó una imagen QR del propietario
ni una ruta de QR previamente configurada. No se sustituyó por una imagen inventada
ni por imágenes del catálogo presentes en `data/extraction/images`.

Pasos pendientes del propietario, cuando disponga del archivo:

1. Colocar su QR original PNG/JPEG en una ubicación local conocida.
2. Completar localmente `BEP20_QR_IMAGE_PATH` con esa ruta y conservar la dirección
   real en `BEP20_RECEIVE_ADDRESS`. Las rutas relativas parten de la raíz del proyecto.
3. Disponer del extra opcional de lectura local:

   ```powershell
   .\.venv\Scripts\python.exe -m pip install ".[bep20-qr]"
   ```

   Se declara `zxing-cpp==3.1.1` como extra; no se instaló ni se modificó `.venv`
   durante esta tarea. Su ausencia no impide arrancar el bot: impide publicar QR.
4. Validar la imagen real antes de considerar utilizable la vista. El proceso del
   bot que ya está abierto no carga los cambios de código automáticamente; no se
   detuvo ni reinició para esta preparación.

No es necesario proporcionar claves privadas ni usar servicios de decodificación
externos. La imagen y su contenido no se envían a un proveedor de QR ni a logs.

## Condiciones para publicar una imagen

Se abre una sola copia de los bytes, con límite de 2 MB, PNG/JPEG, una sola imagen,
dimensiones acotadas y sin transparencia ambigua. El lector local debe detectar
exactamente un QR. Se comprueba su destino contra **dos valores**: la dirección
actual configurada y la dirección persistida para el intento. Si difieren, no se
publica una nueva imagen. Ahora se prepara un encuadre en memoria y se vuelve a
decodificar antes de enviarlo. Si no se puede comprobar el derivado se conserva
el original ya validado. No se vuelve a abrir la ruta entre la lectura inicial
y el envío ni se escribe sobre el archivo del propietario.

Se admiten direcciones EVM simples, URI `ethereum:direccion@56` y peticiones
ERC-681 al contrato fijado USDT BSC cuyo único parámetro de `transfer` sea `address`.
Se rechazan otras redes, otros tokens, destinatarios distintos, enlaces externos,
varios códigos y peticiones que incorporen importes, gas o instrucciones adicionales.
Un QR de dirección simple no demuestra red ni token; la pantalla exige comprobar
USDT y BNB Smart Chain (BEP20). No se afirma compatibilidad con todos los formatos
de todos los proveedores de wallets.

Referencia de formatos: [ERC-681](https://eips.ethereum.org/EIPS/eip-681).
API del lector: [ZXing-C++ Python](https://github.com/zxing-cpp/zxing-cpp/tree/v3.1.1/wrappers/python).
El adaptador usa su soporte documentado de imágenes Pillow y símbolos válidos.

Si falta el archivo, el decoder, la dirección, o no puede verificarse el contenido,
el comprador recibe el checkout de texto con una razón breve. No se publica el QR
como un destino válido basándose solo en el nombre del archivo o en el aspecto.

## Presentación y botones iniciales (sustituida por el caption compacto)

Al seleccionar USDT BEP20, un QR comprobado se envía como foto con referencia,
producto cuando cabe, importe USDT guardado, total USD original, red, dirección,
estado, vencimiento y advertencia DEMO. La foto transforma el mensaje de confirmación
existente mediante `edit_message_media`; solo un rechazo explícito permite una
respuesta con foto nueva y retirada del teclado anterior. Un timeout no provoca
un segundo envío automático, porque el resultado podría ser incierto.

El pie respeta el límite de 1024 caracteres/unidades comprobadas por el proyecto.
Si el nombre completo no cabe, se conserva la referencia del pedido; no se altera
la ficha original. El texto usa `parse_mode=None` para que los caracteres especiales
del proveedor no sean instrucciones HTML/Markdown.

Si no existe importe USDT validado y persistido, se indica «pendiente de cotización
USDT». No se presupone USD = USDT ni se usa una tasa no persistida para inventar un
importe. Los importes disponibles en este arnés se identifican como de prueba.

Los botones son Copiar dirección, Consultar pedido y Cancelar pago, uno por fila.
Se usa `CopyTextButton` si la biblioteca lo admite; si falta, «Ver dirección» muestra
la dirección como respuesta al callback, sin fingir copia al portapapeles.
Referencia: [botones oficiales PTB 22.8](https://docs.python-telegram-bot.org/en/v22.8/telegram.inlinekeyboardbutton.html).

Consultar solo lee el estado del intento por el mecanismo existente (incluido su
vencimiento); no consulta RPC ni confirma depósitos. Consultar/cancelar sobre la
foto actualizan su pie sin volver a enviar la imagen. Los callbacks respetan
usuario, chat, token, mensaje y caducidad de la conversación.

El QR no demuestra control del receptor, propiedad del TXID ni atribución al pedido.
Siguen vigentes los bloqueos de dirección compartida y `PAYMENT_VERIFICATION_MODE=disabled`.
No se habilitan cobros, acreditaciones, compras ni entregas.

## Pruebas y resultados reales

Se conservaron las 1161 pruebas existentes sin cambios y se añadieron 20 en
`tests/test_bep20_qr.py`: destino coincidente/distinto, copia exacta de bytes,
archivo ausente, configuración cambiada, varios códigos, imagen inválida/grande/
transparente, lector ausente, API nativa simulada, JPEG, URI/red/token/importe
incrustado, ruta opcional, envío, consulta/cancelación, timeout sin duplicación,
alternativa ante rechazo, copia compatible, texto largo y aislamiento por usuario.
Las imágenes y las respuestas del decoder son sintéticas y explícitamente
simuladas; estas pruebas no declaran validado el QR real del propietario.

Recuento estático: **1181 métodos definidos**, no una ejecución unittest.
Se intentaron focalizadas y suite completa. El Python base del entorno virtual
devuelve «Acceso denegado» antes de arrancar: **0 pruebas Python ejecutadas y
0 aprobadas en esta sesión**. No se afirma que la suite nueva pasó.

El control léxico auxiliar de cinco archivos Python fue correcto; no sustituye
compilación o pruebas. `node scripts/check_wallet_bep20_schema.cjs` ejecutó
**39 controles SQLite en memoria, 39 correctos**, sin abrir bases comerciales.
No hubo envío a Telegram real, consultas RPC, transferencias ni compras.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_bep20_qr tests.test_bep20_shared tests.test_bep20_config -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Archivos modificados: `.env.example`, `pyproject.toml`, `jv_supply/config.py`,
`jv_supply/bot.py`, `jv_supply/i18n.py`.
Archivos nuevos: `jv_supply/bep20_qr.py`, `tests/test_bep20_qr.py`,
`assets/README.md` y `docs/BEP20_QR_LOCAL.md`.

## Encuadre visual de 1200 × 1200

Este cambio solo modifica `jv_supply/bep20_qr.py`, añade
`tests/test_bep20_qr_framing.py` y actualiza este documento. No modifica el PNG,
`.env`, la configuración, Wallet, catálogo, datos financieros ni las pantallas
de texto y botones existentes.

La inspección de píxeles del PNG original, realizada en lectura con Node, encontró:

- Imagen de 559 × 571 píxeles, alfa opaco.
- QR real en `(30, 32, 534, 536)`: 504 × 504 píxeles.
- Dos píxeles aislados ajenos al código en la última fila. Un bbox basado en
  cualquier píxel no blanco incluía esos puntos y producía un rectángulo incorrecto.
- Patrones de búsqueda compatibles con 33 módulos y 21 tramos en cada línea de
  sincronización comprobada, como corresponde a esa estructura.

`qr_content_bounds` cuenta la tinta por filas/columnas para apartar puntos aislados
externos. Esto es análisis: no se aplica un filtro a los píxeles del QR. Después
se exige un área cuadrada y tres patrones de búsqueda de 7 × 7 módulos inequívocos.
El patrón de sincronización permite distinguir versiones próximas. Si los límites
o la estructura no son fiables, no se compone ni se recorta a ciegas.

`frame_qr_image` toma la región completa del código sin espacios blancos externos,
la escala por igual en ambos ejes con `Image.Resampling.NEAREST` y la coloca en un
lienzo RGB blanco puro de 1200 × 1200. No regenera el QR a partir de su texto,
no agrega letras/logotipos y no usa desenfoque, sombras, transparencias ni filtros
de suavizado. El archivo original no se sustituye ni se crea un derivado en disco.

La escala se ajusta al número de módulos, con margen de seguridad mínimo de cuatro
módulos por lado y márgenes enteros idénticos. Para la geometría del archivo actual
el resultado previsto es QR de **924 × 924**, centrado con **138 píxeles blancos por
lado**. Su mínimo de seguridad es 112 píxeles (4 × 28), por debajo del margen real.
Referencia de esa zona: [DENSO WAVE](https://www.qrcode.com/en/howto/code.html).

La composición se vuelve a leer con zxing-cpp. Debe existir exactamente un QR,
devolver el mismo texto completo que el original y resolver al mismo destinatario
ya comprobado contra la configuración y el intento. Solo entonces se envían sus
bytes PNG como `bep20-qr-framed.png`. Si falla, se conserva el original previamente
verificado; nunca se envía un derivado de lectura o contenido incierto.

El pie de Telegram, los tres botones, la referencia, el total USD, la cotización
USDT solo cuando existe, la red, el destinatario, el estado y la advertencia DEMO
no cambian. Ningún texto se incorpora a los píxeles. Consultar/cancelar siguen
editando el pie sin subir una segunda foto.

### Pruebas del encuadre y resultado real

Se añadieron **12 pruebas**, manteniendo intactas las 1181 anteriores. Cubren
límites con píxeles externos, centrado, cuatro márgenes iguales, lienzo cuadrado,
escala uniforme, ausencia de suavizado, zona de seguridad para varias versiones,
conservación del archivo original, doble validación, fallback ante cambio de
destino/texto/lectura ambigua, imágenes inválidas/ausentes, dos lecturas nativas
con zxing-cpp y envío único por Telegram con sus textos y botones.

Las dos pruebas nativas generan un QR sintético de prueba, no el del propietario,
y requieren el lector ya instalado. No se omiten si falta. No se usan pagos ni
servicios externos. La integración con Telegram está simulada y usa SQLite temporal.

Recuento estático: **1193 métodos definidos**. Se intentaron las focalizadas y la
suite completa, pero Python313 volvió a fallar antes de arrancar con «Acceso
denegado»: **0 pruebas Python ejecutadas, 0 aprobadas en esta sesión**. El control
léxico auxiliar de los dos archivos Python fue correcto, no equivale a compilarlos.
La inspección Node confirmó dimensiones, límites y sincronización del original;
**no decodificó el QR ni ejecutó Pillow**. La lectura nativa del derivado y su vista
real en Telegram quedan pendientes de PowerShell. No se declara que ya pasaron.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_bep20_qr_framing tests.test_bep20_qr -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Comprobación adicional del archivo real, sin imprimir la dirección, escribir
archivos ni acceder a datos financieros:

```powershell
@'
from io import BytesIO
from PIL import Image
from jv_supply.config import Settings
from jv_supply.bep20_qr import Bep20QrReader, qr_ink_bounds
s = Settings.load()
r = Bep20QrReader(s.bep20_qr_image_path).check(s.bep20_receive_address, s.bep20_receive_address)
assert r.data is not None, 'No se pudo validar el QR original.'
assert r.filename == 'bep20-qr-framed.png', 'El encuadre no se pudo verificar; se conserva el original.'
with Image.open(BytesIO(r.data)) as im:
    assert im.size == (1200, 1200)
    left, top, right, bottom = qr_ink_bounds(im)
    assert left == top == 1200-right == 1200-bottom
    print('Lienzo: 1200 x 1200; margen uniforme:', left)
print('QR ENCUADRADO: COINCIDE')
'@ | .\.venv\Scripts\python.exe -
```

El lector ya exige lectura nativa idéntica antes de devolver ese nombre de archivo.
Esta comprobación manual no arranca ni reinicia el bot y no modifica saldos,
intentos, recibos ni bases comerciales. No se hicieron envíos reales a Telegram
ni se activaron operaciones comerciales durante esta tarea.
