# Acceso administrativo al diagnóstico de restock

La inspección local encontró una sola definición de `ADMIN_IDS` en `.env`, vacía.
No se mostraron identificadores ni credenciales y no se modificó ese archivo.
Sin IDs configurados, la lista de administradores queda vacía y el rechazo es el
comportamiento seguro esperado. No se inspeccionó la memoria del bot que ya corre.

El propietario del bot no obtiene permisos por username, nombre, chat, argumentos
del comando ni por ser propietario en BotFather. La autorización compara el
`effective_user.id` de Telegram con los IDs configurados. No son Binance UID,
Binance Pay ID, token del bot ni ID de un canal.

`/restock_status` y su alias `/notifications_status` ahora usan `require_admin`
con la misma política de `AdminService` que los otros accesos administrativos.
Se conservan el chat privado y la denegación a usuarios no autorizados. El cambio
centraliza la comprobación, pero no añade al propietario a la lista automáticamente.

Configuración que debe completar el propietario manualmente en VS Code:

```dotenv
ADMIN_IDS=<ID_NUMERICO_REAL_DE_TELEGRAM_DEL_PROPIETARIO>
```

El texto entre ángulos es un marcador, no un valor válido: sustituirlo por el ID
numérico completo mostrado en «Mi Cuenta» del propio usuario. Para varios
administradores, usar IDs reales positivos separados por comas. Conservar otros
administradores si ya existen. No pegar el token ni claves en esta variable.

La configuración se carga al iniciar. `load_dotenv(..., override=False)` mantiene
la precedencia de una variable `ADMIN_IDS` que ya exista en el entorno de la
terminal; corregir solo `.env` no reemplaza ese valor. No hubo tal variable en el
entorno de Codex, pero eso no permite conocer el entorno heredado por el bot.
La instancia encendida conserva sus ajustes cargados y no se ha reiniciado.
Por tanto, el acceso real sigue pendiente de completar la configuración y cargarla
en una ejecución posterior autorizada. No existe recarga automática de permisos.

Se añadieron tres pruebas: administrador admitido mediante el control central,
usuario no listado rechazado antes de consultar los monitores y configuración
vacía que no concede permisos implícitos ni registra usuarios. Se conservan las
pruebas anteriores, incluidas las de grupos y diagnóstico sin modificaciones.

Recuento estático: **1265 métodos definidos**. El primer intento de las pruebas
focalizadas devolvió «Acceso denegado» antes de arrancar Python: **0 ejecutadas**.
La validación completa queda pendiente en PowerShell. Pasó solo el control léxico
auxiliar de los dos archivos Python; no sustituye compilación ni unittest.

Validación local:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_restock_integration tests.test_restock_diagnostics tests.test_bot -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
