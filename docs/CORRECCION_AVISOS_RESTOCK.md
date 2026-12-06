# Imágenes y navegación de los avisos de restock

## Causas comprobadas

El anuncio utilizaba `RestockAnnouncer.publish` → resolución de `original_image`
en `bot.py` → `LocalCatalogAssets.provider_image` → `send_photo` con los bytes
normalizados. No reutilizaba un `file_id` de otro mensaje de Telegram ni elegía
una imagen aleatoria.

Para Canboso, producto `6ae497d1d8eb770c7f2802d8`, la extracción declaró esta URL:

```text
https://canboso.com/uploads/product-description-assets/495e17d8559f976cfe836325bab7f821f3ff18c73b6cd1648a337d3cec8b3980
```

La evidencia del mismo ID apunta a
`data/extraction/images/495e17d8559f976cfe836325bab7f821f3ff18c73b6cd1648a337d3cec8b3980.png`.
Se leyó el archivo y se inspeccionó visualmente: contiene el ramo de flores.
Su hash coincide con el original. La asociación de proveedor, ID, URL y archivo
era correcta, pero la comprobación de origen, formato y hash **no verificaba
que el contenido representara el producto**.

El botón usaba siempre `https://t.me/JVSupplyBot?start=restock_<clave>`, tanto en
canales como en privado. Ese enlace inicia el flujo `/start` de Telegram; el bot
resolvía después la ficha correctamente. Faltaba distinguir el tipo de destino.

## Corrección

- Solo los avisos de restock usan ahora `LocalCatalogAssets.restock_image`.
  Requiere una revisión explícita de contenido en
  `jv_supply/assets/verified_product_images.json`, además de las comprobaciones
  anteriores de cuenta, ID, URL, archivo y SHA-256. La revisión se vincula al
  proveedor + ID original + URL + hash original. Una aprobación de otro producto,
  proveedor o versión del archivo no sirve.
- El ramo inspeccionado figura con `content_verified=false`. Los demás originales
  sin revisión también producen texto. No se buscan imágenes por nombres ni se
  utilizan logos de sustitución. Un manifiesto ausente, inválido o ambiguo no
  autoriza ninguna foto. Una aprobación revocada no se recupera de la caché.
- Las imágenes y logos del catálogo conservan sus mecanismos anteriores; no se
  modificaron los archivos extraídos, el manifiesto de logos ni la base de datos.
  Bite Store continúa sin fotos no verificadas.
- Para destinatarios privados, el botón usa
  `callback_data="catalog:show:<clave>"`. La clave existente deriva de proveedor
  + ID original y se resuelve con el catálogo o inventario persistido del proveedor
  correcto. No introduce una compra, bienvenida ni otro `/start`.
- En canales se conserva el enlace profundo, necesario para abrir el chat del bot.
  La diferencia se decide con `recipient_kind` de la entrega, sin cambiar audiencias,
  detección, eventos, cola, confirmación de envío ni reintentos.
- Los anuncios de texto se editan directamente en la ficha. Si un anuncio tiene
  una foto aprobada, se usa el mecanismo existente: enviar una única ficha de texto
  y retirar el teclado del anuncio después de obtener la respuesta de Telegram.
  No se intenta convertir una foto a texto mediante una operación incompatible.
  Detalles y Volver a productos conservan los callbacks y la página del catálogo.

La [Bot API oficial](https://core.telegram.org/bots/api#inlinekeyboardbutton)
documenta callbacks de 1–64 bytes; los nuevos botones usan 37 bytes. Las ediciones
de texto y de pies de foto son operaciones distintas:
[editMessageText](https://core.telegram.org/bots/api#editmessagetext) y
[editMessageCaption](https://core.telegram.org/bots/api#editmessagecaption).

El cambio del teclado afecta a los avisos generados por el código actualizado.
Los mensajes enviados anteriormente mantienen sus botones antiguos: no se han
editado anuncios históricos ni enviado mensajes reales durante la corrección.
La compatibilidad con sus enlaces profundos se conserva.

## Pruebas y límites de la validación

El usuario informó que las **396 pruebas anteriores pasaron**. Se añaden **16**:
siete de resolución/revisión de imágenes y nueve de presentación y navegación.
Total actual: **412 pruebas definidas**. Se actualizan también las expectativas
privadas de los avisos existentes y se refuerza la prueba de ambos proveedores.

Los casos cubren asociaciones exactas, imágenes compartidas entre IDs, digest o
URL diferentes, revisión revocada/ausente/duplicada, archivos alterados, rechazo
del ramo, envío de texto, callbacks sin URL, canales con enlaces, IDs coincidentes,
ficha correcta, índice global, navegación, mensaje no modificado, alternativa para
fotos y disponibilidad guardada. Telegram y los envíos son mocks; toda SQLite de
pruebas es temporal. Ningún caso usa clientes ni eventos comerciales reales.

Se intentaron el grupo afectado y la suite completa en este entorno; el intérprete
base de `.venv` sigue devolviendo acceso denegado. **No se ejecutaron las pruebas
Python aquí ni se afirma que las 412 hayan pasado**. Sí se comprobó en lectura la
evidencia de imagen, su SHA-256, el rechazo en el registro y la conservación del
catálogo original. No se arrancó ni reinició el bot, ni se cambiaron `.env`, el
30 %, las 271 ofertas de la última captura o las compras desactivadas.

Desde PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_catalog_assets tests.test_notifications tests.test_restock_presentation tests.test_restock tests.test_restock_integration tests.test_multiprovider -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Para reproducir únicamente el diagnóstico local de la imagen, sin API ni mensajes:

```powershell
node .runtime/inspect-restock-image.cjs
```

## Archivos modificados

- Resolución y envío: `jv_supply/catalog_assets.py`, `jv_supply/bot.py`,
  `jv_supply/restock.py` y `jv_supply/notifications_delivery.py`.
- Registro nuevo: `jv_supply/assets/verified_product_images.json`.
- Pruebas: `tests/test_catalog_assets.py`, `tests/test_notifications.py`,
  `tests/test_multiprovider.py` y el nuevo `tests/test_restock_presentation.py`.
- Documentación: este documento, `docs/NOTIFICACIONES.md`, `docs/RESTOCK.md`
  y `docs/INTEGRACION_PROVEEDORES.md`.
- Diagnóstico auxiliar de lectura: `.runtime/inspect-restock-image.cjs` e informe
  `.runtime/restock-image-origin.json`. No se alteró SQLite ni una imagen original.
