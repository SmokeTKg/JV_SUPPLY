# Recuperación de destinatarios antiguos de RESTOCK

La migración a esquema 5 registra chats privados antiguos sin pedir otro `/start`.
Reutiliza `operational_chats` y la cola existente, conserva `/silenciar`, `/reanudar`
y el registro por `/start` de usuarios nuevos. No modifica catálogo, precios ni pagos.

## Evidencia disponible y criterios

La base local tenía esquema 4 y un registro en `users`, que ya disponía de su chat
en `operational_chats`. No había entregas privadas históricas adicionales. Se
inspeccionaron únicamente estructura y totales; no se muestran datos de clientes.

En las versiones anteriores de JV Supply, la única escritura de `users` desde
Telegram era `BotHandlers._register`, que exige `effective_chat.type == 'private'`.
Por tanto, los registros antiguos de esta base tienen procedencia privada. No
se usa una lista externa de identificadores ni se consulta Telegram para encontrar
usuarios. Esta regla se aplica una sola vez a los registros ya existentes al migrar.

Las versiones antiguas guardaban `telegram_id`, sin una columna separada de chat.
La [documentación oficial de Telegram](https://core.telegram.org/api/bots/ids#user-ids)
establece la identidad entre el ID de usuario y el de su diálogo en Bot API. Se
reutiliza ese identificador almacenado, validando el rango documentado
`1..1099511627775`. No se calcula un destinatario a partir de nombres o teléfonos.

Para recuperar un registro sin chat operativo se exige además fecha de creación
válida y posterior a la época Unix, actualización no anterior a la creación y no
futura. Los registros incompletos, inconsistentes, negativos o fuera de rango se
excluyen. Los IDs negativos de grupos y canales nunca se convierten en privados.
Los registros operativos existentes conservan íntegros sus estados y fechas.

Estos criterios describen el esquema y procedencia de JV Supply. No sirven para
importar perfiles de otros sistemas o miembros de grupos. Tras completar la
migración, añadir una fila en `users` no da de alta un destinatario automáticamente.

## Bajas, bloqueos e historial

- Cualquier preferencia antigua `enabled=0` conserva al cliente silenciado, incluso
  si la fecha de activación anterior era cero. Queda registrado desactivado.
- `blocked=1` conserva el bloqueo. También se revisan entregas privadas con
  `telegram_forbidden` posteriores a la última reanudación conocida.
- Una reanudación explícita posterior a un rechazo antiguo se respeta.
- Un chat operativo ya existente es la fuente vigente: no se sobrescriben su
  silencio, reanudación, bloqueo ni fechas usando preferencias históricas.
- Los recuperados reciben `enabled_at` con la fecha de migración. Nunca se reabren
  entregas canceladas ni se difunden eventos anteriores por esta recuperación.
- `/reanudar` funciona para un chat recuperado sin requerir otro `/start`.

El informe `recipient_backfill_runs` guarda un único registro de totales para la
migración 5. La transacción y las claves únicas evitan altas duplicadas. Un fallo
revierte toda la migración; los reinicios no la repiten ni deshacen silencios.

## Resultado aplicado a la base local

Antes de escribir se creó una copia consistente mediante el respaldo SQLite,
en `data/backups/recipients-before-v5-*/jv_supply.sqlite3`. La aplicación local
utilizó exclusivamente SQL, sin importar el bot, iniciar polling ni llamar APIs.
Se verificó que las tablas comerciales, inventario, eventos, entregas y estados
operativos existentes permanecieran iguales antes de confirmar la transacción.

| Resultado | Cantidad |
| --- | ---: |
| Registros antiguos examinados | 1 |
| Chats privados con evidencia válida | 1 |
| Chats elegibles para avisos | 1 |
| Chats ya registrados, conservados | 1 |
| Chats nuevos registrados por la migración | 0 |
| Silenciados | 0 |
| Bloqueados | 0 |
| No pudieron migrarse por ID o evidencia inválida | 0 |

El informe agregado también está en `.runtime/legacy-recipient-migration-result.json`.
No se enviaron anuncios. `RESTOCK_ENABLED`, `RESTOCK_PRIVATE_ENABLED` y
`RESTOCK_CHANNEL_ENABLED` permanecen en `false`; no se modificaron credenciales.

## Archivos y pruebas

- `jv_supply/db/legacy_recipients.sql`: recuperación y auditoría agregada.
- `jv_supply/db/database.py`: migración atómica de versiones anteriores a esquema 5.
- `jv_supply/notifications_store.py`: documentación de chats nuevos y migrados.
- `tests/test_legacy_recipients.py`: 13 pruebas nuevas sobre usuarios antiguos,
  bajas, bloqueos, reanudación, duplicados, reinicios, fechas inválidas, grupos,
  historial, recuperación tras fallos y liberación del SQLite temporal en Windows.
- Pruebas existentes de esquema y registro actualizadas al nuevo comportamiento.
- `.runtime/check-legacy-recipients.cjs`: comprobación SQL aislada.
- `.runtime/migrate-legacy-recipients.cjs`: herramienta local con respaldo, bloqueo
  transaccional, protección de tablas y comprobación de publicaciones desactivadas.

Hay **327 pruebas Python definidas**. Se intentó ejecutar las específicas y la
suite completa, pero el intérprete base de `.venv` sigue devolviendo **Acceso
denegado** en Windows. No se inició ninguna prueba Python ni se afirma que pasaran.

Sí pasaron las comprobaciones independientes con Node/SQLite: recuperación de
chats, conservación de silencios/bloqueos, exclusión de grupos y evidencia inválida,
ausencia de difusión histórica, idempotencia y compatibilidad con la cola existente.
También se verificaron los 123 productos originales, orden, precios y stock. Estas
comprobaciones no sustituyen la suite Python.

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_legacy_recipients tests.test_notifications tests.test_notifications_ui tests.test_database tests.test_restock_store -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
node .runtime/check-legacy-recipients.cjs
node .runtime/check-operational-restock.cjs
node .runtime/verify-catalog.cjs
```
