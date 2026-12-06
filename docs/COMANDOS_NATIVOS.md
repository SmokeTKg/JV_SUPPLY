# Los seis comandos nativos de JV Supply

## Causa y solución

BotFather publica la lista del menú nativo, pero no registra handlers en el código.
`build_application` solo tenía `/start` de los seis comandos configurados. Se agregan
los cinco `CommandHandler` restantes con el filtro privado existente, conservando
los handlers de ayuda, administración, silencios y diagnósticos.

| Comando | Pantalla |
| --- | --- |
| `/start` | Bienvenida y menú principal existentes; conserva los deep links. |
| `/tienda` | Categorías; desde sus botones se accede a vista clásica, filtros y fichas. |
| `/cuenta` | Cuenta del usuario autenticado, con los datos existentes de SQLite. |
| `/saldo` | Saldo por moneda y acceso a Recargar saldo, todavía desactivado. |
| `/pedidos` | Historial propio y sus filtros, detalles y entregas autorizadas. |
| `/idioma` | Selección Español/English; la elección se guarda con el callback habitual. |

`_navigation_screen` comparte el router de pantallas entre comandos y callbacks.
Utiliza `StoreView` y `AccountView` existentes; no vuelve a implementar precios,
pedidos, saldos o detalles. La selección de idioma conserva el mismo teclado,
traducciones y persistencia que antes. Los nuevos comandos no interpretan sus
argumentos como identificadores de otros usuarios.

Cada comando responde con una pantalla y sus botones inline. La navegación posterior
edita esa respuesta con las operaciones existentes. No simula un callback ni envía
un `/start` adicional. Los comandos funcionan desde cualquier pantalla y conservan
las preferencias del usuario; `/tienda` abre categorías igual que el botón Tienda,
manteniendo el estado guardado de la vista clásica.

## Privacidad y errores

Los handlers nativos filtran chats privados. Antes de consultar datos, los cinco
nuevos comandos también verifican el usuario y que el chat privado corresponda a
su ID, incluso si se llama directamente al método. Cuenta, saldo y pedidos reciben
exclusivamente `effective_user.id`. Los controles de propiedad de entregas continúan
en el repositorio actual. No se envían datos personales a grupos ni canales.

Se mantiene el registro de perfil que ya realizan los botones. `/start` conserva
su registro de destinatarios y respeta los silencios; los otros cinco comandos no
activan alertas ni alteran la cola. No hay cambios de esquema ni migraciones.

Un fallo de los comandos nuevos produce un registro como:

```text
[COMANDOS] Error al ejecutar /cuenta | Tipo: OperationalError
```

Se responde con el aviso de error existente, en el idioma leído del usuario o
español si no se pudo recuperarlo. Si Telegram rechaza también ese aviso, queda
una advertencia. No se registran argumentos, ID del cliente, contenidos privados,
claves ni mensajes completos de excepciones. `/start` conserva su manejo de errores
mediante el handler global registrado en la aplicación.

No se llama a `set_my_commands` ni a `delete_my_commands`: la lista configurada en
BotFather permanece intacta. No hacen falta cambios en BotFather o `.env`.

## Archivos y pruebas

- `jv_supply/bot.py`: cinco handlers, registro y router de pantallas compartido.
- `tests/test_native_commands.py`: 18 pruebas nuevas; ninguna anterior se elimina.
- README y este documento: acceso a las instrucciones y total vigente.

El total pasa de **503 a 521 pruebas definidas**. Los 18 métodos nuevos verifican
registro y dispatch real del SDK con entidades de comandos, menciones al bot,
filtros privados, los seis comandos en ambos idiomas y su equivalencia con botones,
usuarios nuevos, cuenta/saldo/pedidos propios, idiomas persistentes, categorías,
filtros, páginas, detalles organizados, entregas autorizadas, comercio desactivado,
colores, errores seguros y conservación del estado de restock.

Se intentaron el grupo afectado y la suite completa. Este entorno sigue denegando
acceso al intérprete Python base de `.venv`; **no se ejecutó ninguna prueba Python
aquí** y no se afirma aprobación de las 521. Pasaron el control léxico auxiliar,
los verificadores SQL independientes y la conservación de la captura original.
Se compararon además huellas de 63 componentes: sin cambios fuera de `bot.py`,
incluidos los proveedores, precios, detalles, colores, SQLite/esquema, configuración,
restock y su ciclo de vida. Estos controles no sustituyen la suite Python.

Desde PowerShell, antes de arrancar el bot actualizado:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_native_commands -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Después del arranque que realice el propietario, comprobar los seis comandos en el
chat privado y elegir English con `/idioma`; repetir las consultas sin cambiar
sus nombres. Un comando de cuenta/pedidos en un grupo debe permanecer sin respuesta
privada publicada. Recargar saldo debe continuar mostrando que no está habilitado.

Durante esta intervención no se inició ni reinició el bot, ni se consultaron APIs
reales, ni se enviaron anuncios ni se abrió la base comercial. Las pruebas preparadas
usan exclusivamente mocks y SQLite temporal; no crean pedidos o recargas reales.
