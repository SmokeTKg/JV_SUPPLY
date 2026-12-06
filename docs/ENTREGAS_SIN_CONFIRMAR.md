# Auditoría de cuatro entregas sin confirmar

Se inspeccionó la base configurada exclusivamente con SQLite `readOnly:true`,
`query_only=ON` y transacciones de lectura. No se inicializó, migró ni modificó.
No se contactó Telegram ni se enviaron o reenviaron mensajes.

Se comprobaron los identificadores internos completos de eventos y entregas en
memoria. Los cuatro eventos son distintos. Para proteger la correlación con
destinatarios, este informe utiliza referencias anónimas y no publica sus IDs,
chats, usuarios, productos, mensajes ni ámbitos de cuenta.

Todas las fechas siguientes son UTC, del **1 de noviembre de 2026**:

| Referencia | Proveedor | Creación del evento/entrega | Reserva del último intento |
| --- | --- | --- | --- |
| C1 | Canboso | 04:36:01.520 | 16:41:54.852 |
| B1 | Bite Store | 16:37:54.812 | 16:39:54.628 |
| B2 | Bite Store | 16:37:54.812 | 16:40:54.636 |
| B3 | Bite Store | 16:37:54.812 | 16:42:54.861 |

En **cada caso**, evento, entrega y lote están en `uncertain`, con **un intento**.
`last_error` y `error_code` contienen `delivery_unknown`. No existe identificador
de mensaje confirmado ni en la entrega ni en el lote. La reserva del lote permite
fechar el intento; el esquema no guarda una fecha separada de finalización del
envío ni el instante exacto de la transición a incertidumbre.

## Causa y evidencia que falta

`delivery_unknown` representa una respuesta ambigua: un error de red, timeout u
otra excepción de envío sin confirmación fiable. El código distingue esta
situación de 429/rechazo seguro, 403, BadRequest e interrupción explícita
(`interrupted`). Ninguno de los cuatro casos está registrado como `interrupted`.
No puede determinarse retrospectivamente qué subtipo de error produjo cada uno:
no se conservó ese detalle. Su proximidad temporal no prueba una causa común.
No se puede afirmar que Telegram recibiera, rechazara o mostrara esos mensajes.

C1 además muestra unas doce horas entre creación e intento. Es una demora
histórica observable, pero estos datos no permiten reconstruir la configuración,
versión o condiciones de esa fecha. No se extrapola como una demora actual ni se
alteran registros para adaptarlos a la política vigente de caducidad.

## Antigüedad y ausencia de bloqueo

Dos lecturas de esta auditoría separadas por **94,703 s** terminaron el
**3 de noviembre de 2026 a las 22:26:24 UTC**. Se observaron los mismos cuatro
registros, sin nuevos casos, cambios ni intentos adicionales. Los cuatro intentos
son históricos. Esta ventana no garantiza que nunca aparezcan nuevas incertidumbres.

Los totales observados coinciden con los comunicados por el propietario:

- Canboso: 285 eventos, 232 enviados, 52 suprimidos y 1 incierto.
- Bite Store: 275 eventos, 239 enviados, 33 suprimidos y 3 inciertos.
- Ningún evento pendiente, fallido o en envío dentro de esa fotografía.

Hay lotes enviados y confirmados posteriores: el último intento confirmado de
Canboso observado fue el 3 de noviembre a las 21:13:56 UTC y el de Bite Store a
las 21:36:18 UTC. Demuestran que estos registros históricos no bloquearon todos
los avisos posteriores; no prueban por sí solos la latencia de cada notificación.

## Controles verificados en el código

- `ready()` selecciona entregas `pending` o `retry`, nunca `uncertain`.
- `claim()` requiere esos mismos estados, evento pendiente y reserva transaccional
  mediante `BEGIN IMMEDIATE`; rechaza entregas inciertas o confirmadas.
- `finish()` solo actualiza entregas en curso. Un acuse ya persistido no vuelve a
  pendiente por repetir una finalización. Los mensajes confirmados exigen message ID.
- Las reservas abandonadas pasan a inciertas, sin reenvío automático, al vencer
  el lease. Los reinicios no eliminan la trazabilidad.
- Las pausas globales/privadas de los lotes históricos son fechas finitas, no un
  bloqueo permanente por estado incierto. Las identidades separan proveedores y
  los eventos nuevos mantienen su propia cola.
- Las estadísticas distinguen eventos agregados de entregas por destinatario.
  En esta inspección los cuatro inciertos corresponden a cuatro entregas y eventos.

No se encontró una causa para cambiar la lógica de producción. **Se conservan
los cuatro estados.** No se promete entrega exactamente una vez: un mensaje
incierto podría haberse recibido y un reenvío podría duplicarlo.

## Revisión administrativa segura

Mantener `uncertain` mientras no haya evidencia fiable. Si un administrador tiene
acceso autorizado al chat y a los registros locales privados, puede contrastar
fecha, contexto y mensaje de forma manual. La ausencia de un mensaje visible o
una suposición no justifican confirmar, borrar o reenviar. Cualquier resolución
futura debe conservar el historial y documentar su evidencia. No se implementa
un botón de reenvío ni se solicita contactar a los destinatarios en esta auditoría.

## Pruebas y archivos

Se conservan las 1265 pruebas anteriores y se añaden dos pruebas de integración,
cada una para ambos proveedores, con Telegram simulado y SQLite temporal:

1. Timeout después de una posible recepción, reinicios sin reenvío, nueva reposición
   entregada, estadísticas correctas y conservación de filas confirmadas/inciertas.
2. Cancelación durante un envío, persistencia como `interrupted`, reinicio y ausencia
   de duplicación o confirmación inventada.

Total estático: **1267 métodos definidos**. El primer intento focalizado devolvió
«Acceso denegado» antes de arrancar Python: **0 pruebas ejecutadas**. No se insistió.
Pasó el control léxico auxiliar del archivo de pruebas, sin ejecutar ni compilar
Python. La suite completa queda pendiente para PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_notifications tests.test_restock_diagnostics -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Solo se modifica `tests/test_inventory_reliability.py` y se añade este informe.
No se cambia código de producción, `.env`, intervalos, datos históricos, catálogo,
stock, precios, Wallet, pagos, QR ni checkout. No se detuvo ni reinició el bot.
