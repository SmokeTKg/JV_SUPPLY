# Corrección de mensajes simulados de la billetera

El error comunicado se encontraba en `tests/test_wallet_ui.py`, helper `click`:

```text
AttributeError: 'types.SimpleNamespace' object has no attribute 'reply_text'
```

## Causa

La fábrica `message()` construía un mensaje inicial con `reply_text`, pero el
mensaje devuelto por ese método era un SimpleNamespace con solo `message_id`,
`photo` y `document`. Las pruebas reutilizaban ese segundo objeto como el mensaje
de un callback. El helper ejecutaba el callback y después intentaba comprobar:

```python
update.effective_message.reply_text.assert_not_awaited()
```

El atributo faltaba en el objeto simulado, por lo que no llegaba a evaluarse la
aserción de ausencia de mensajes duplicados. No se elimina ni relaja esa aserción.

## Cuatro recorridos identificados por inspección

Todos pertenecen a `WalletUiTests`, dentro de `tests/test_wallet_ui.py`:

| Prueba | Punto revisado |
| --- | --- |
| `test_amount_confirmation_pending_request_never_increases_balance` | `confirm()` pasa el mensaje devuelto por `reply_text` a `click()`. |
| `test_repeated_confirmation_is_idempotent_even_after_restart` | La primera confirmación falla en el mismo objeto antes de poder comprobar duplicados y reinicio. |
| `test_confirmation_is_bound_to_correct_message_and_owner` | El callback del propietario incorrecto usa el mensaje devuelto por `reply_text`; el helper falla al comprobar que no se envió una respuesta adicional. |
| `test_english_wallet_and_request_flow_keep_original_amounts` | La confirmación en inglés utiliza el mismo mensaje simulado incompleto. |

Se inspeccionaron las cuatro rutas por separado. No estaba disponible el registro
de la ejecución de 742 pruebas: los archivos encontrados corresponden a suites
anteriores de 457 y 641 pruebas. Por tanto, esta lista identifica los cuatro
recorridos defectuosos en el código; no sustituye la comprobación de los cuatro
tracebacks reales ni una ejecución posterior de la suite.

## Contraste con producción

Se revisaron `wallet_ui.py`, `bot.py`, `account_ui.py` y `catalog_delivery.py`.
La confirmación usa el mensaje del callback y edita su contenido; `reply_text`
es un método real de `telegram.Message`, necesario también para alternativas de
envío cuando Telegram no permite editar. El SDK instalado define que, para un
callback con mensaje accesible, `Update.effective_message` es ese mismo mensaje.

No se encontró en estas rutas un motivo para cambiar la implementación financiera
o sustituir el mensaje efectivo. Añadir el método correcto al mock reproduce el
contrato real; no oculta una llamada inválida de producción.

## Cambios

- `tests/test_wallet_ui.py`: la fábrica común crea mensajes con
  `Mock(spec_set=Message)` y métodos asíncronos `reply_text`, `reply_photo` y
  `reply_document`. Tanto el mensaje inicial como el devuelto usan esa fábrica.
- Los callbacks usan `Mock(spec_set=CallbackQuery)` con sus métodos reales de
  respuesta y edición. Atributos ajenos al SDK provocan errores explícitos.
- Se añade `test_reply_messages_match_sdk_contract_and_callback_effective_message`,
  que verifica la fábrica y el comportamiento de `Update.effective_message` con
  objetos reales del SDK. No realiza llamadas a Telegram.

Los otros archivos de producción, configuración, datos y pruebas permanecen
intactos. Se conservan las **742 pruebas anteriores** y se añade una regresión:
**743 métodos de prueba definidos**. Se mantienen las comprobaciones de saldo
cero tras solicitudes pendientes, idempotencia, aislamiento y permisos.

## Validación

Se intentaron, en este orden:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_wallet_ui -v
& .\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

Ambos comandos devolvieron **Acceso denegado** al intérprete Python antes de
ejecutar pruebas. No se afirma que hayan pasado. El control léxico de cadenas y
delimitadores terminó correctamente; es estático y no equivale a ejecutar Python.

No se inició el bot, no se enviaron notificaciones y no se modificó SQLite de
producción, precios, proveedores, stock, margen o configuración de pagos.
