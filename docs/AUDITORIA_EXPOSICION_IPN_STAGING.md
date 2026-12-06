# Auditoría previa a exposición de IPN staging

Fecha: 5 de noviembre de 2026. **Conclusión: NO APTO para exposición pública
temporal con las garantías de aislamiento solicitadas.**

El receptor funciona en loopback y sus rutas observadas son limitadas. No se
identificó una ruta que permita confirmar pagos comerciales, acreditar Wallet,
comprar o entregar productos. El resultado NO APTO responde a la ausencia de una
frontera Windows demostrada para archivos/red, a las limitaciones de verificación
del token activo y a controles incompletos de admisión/abuso para un endpoint
público. No significa que se haya observado una intrusión o un movimiento real.

No se abrió Cloudflare Tunnel. No se modificaron código, configuración, ACL,
SQLite, procesos o tareas programadas. El único archivo del proyecto creado en
esta fase es este informe.

## 1. Alcance y método

Se inspeccionaron el lanzador PowerShell, bootstrap, `ipn_local_staging.py`,
`ipn_server.py`, validación de NOWPayments, persistencia IPN y sus pruebas.
No se ejecutaron Python, pruebas financieras, POST IPN ni solicitudes a las APIs
de Telegram, NOWPayments, Canboso o Bite Store.

Comprobaciones Windows realizadas:

- Lectura de descriptores ACL de la carpeta del proyecto, `data`, base comercial
  y `.env`, sin leer su contenido ni abrir SQLite.
- Evaluación nativa `AccessCheck` sobre esos descriptores con un token duplicado
  del proceso de auditoría, sin solicitar un handle de escritura a los archivos.
- Intentos de identificar listener/proceso mediante CIM y netstat.
- Un GET local de salud y ocho GET de rutas; en las rutas de inspección solo se
  recibieron cabeceras, sin leer posibles cuerpos sensibles.

Las consultas a documentación pública fueron a fuentes oficiales. No se usaron
credenciales ni APIs comerciales para esta auditoría.

## 2. Evidencia en vivo

| Solicitud local | Resultado observado | Alcance de la evidencia |
| --- | --- | --- |
| GET `/healthz` | 200, cuerpo exactamente READY_STAGING | Receptor responde; no acredita un pago ni identifica su token Windows |
| GET `/` | 404 | Sin índice observado |
| GET `/docs` | 404 | Sin documentación interactiva observada |
| GET `/openapi.json` | 404 | Sin esquema OpenAPI observado |
| GET `/admin` | 404 | Sin esa ruta administrativa |
| GET `/metrics` | 404 | Sin esa ruta de diagnóstico pública |
| GET `/.env` | 404 | Archivo no servido por esa ruta; cuerpo no leído |
| GET `/data/jv_supply.sqlite3` | 404 | Archivo no servido por esa ruta; cuerpo no leído |
| GET `/payments/nowpayments/ipn` | 405 | Método GET rechazado en IPN |

El propietario informó IPN firmado y repetido con HTTP 200, firma inválida
rechazada y 17 pruebas aprobadas. Se conserva como evidencia comunicada por el
propietario. No se reenviaron eventos para repetirla ni se ejecutaron pruebas
Python nuevas. Los GET no prueban el aislamiento del sistema operativo.

## 3. Archivos y permisos efectivos: bloqueo principal

### Lo que sí se comprobó

Las ACL de `data`, `data/jv_supply.sqlite3` y `.env` pudieron leerse. Incluyen
permisos heredados Modify y FullControl para distintos principales; su herencia
no está protegida. No se publican usuarios, grupos particulares ni SIDs.

Se evaluaron derechos concretos con la API Windows AccessCheck, sin escribir ni
intentar modificar archivos:

| Objeto | Token evaluado | ReadData | WriteData / AddFile | Delete |
| --- | --- | --- | --- | --- |
| `data` | Proceso de esta auditoría | Concedido por DACL | Concedido por DACL | Concedido por DACL |
| `data/jv_supply.sqlite3` | Proceso de esta auditoría | Concedido por DACL | Concedido por DACL | Concedido por DACL |
| `.env` | Proceso de esta auditoría | Concedido por DACL | Concedido por DACL | Concedido por DACL |

Esto demuestra que las DACL no constituyen una prohibición de acceso para el
token **evaluado**, no que se haya escrito ni que sea necesariamente el token
del receptor. Tampoco elimina posibles restricciones adicionales ajenas a la
DACL: no se ensayó una apertura real de escritura, por las restricciones de la
tarea. Microsoft define AccessCheck como la evaluación de derechos de un token
frente a un descriptor de seguridad; no es una operación sobre el contenido del
archivo. [Documentación oficial de AccessCheck](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-accesscheck).

Los sidecars `-wal` y `-shm` existían en una muestra y no se encontraron al leer
su ACL en otra. Se registró la limitación sin crearlos ni recrearlos. Su aparición
o desaparición no permite concluir un error de SQLite; deben incluirse junto con
el directorio padre en una futura verificación bajo el token del receptor.

### Lo que no pudo comprobarse

- `Get-NetTCPConnection` y `Get-CimInstance Win32_Process` devolvieron errores
  CIM en este entorno. No se obtuvo PID/propietario/token del receptor.
- Netstat terminó sin error, pero no mostró una fila del puerto 8765 en su vista.
  No se interpreta como ausencia de servicio: el GET local sí respondió 200.
- No pudo contrastarse el token del receptor con el del auditor ni inspeccionar
  su entorno real. No se capturó memoria o entorno de procesos para buscar claves.
- No se certificó la ruta temporal concreta del proceso activo ni que la versión
  cargada en memoria sea idéntica al código inspeccionado.

### Lo que demuestra el lanzador

`Iniciar-IPN-Staging.ps1` limpia el entorno y arranca Python aislado, pero no
solicita otra identidad, token restringido, AppContainer o sandbox. Esa limpieza
no reduce los permisos del sistema de archivos ni establece una política de
salida de red. Si se inicia con la cuenta del propietario, no hay en el lanzador
un mecanismo que quite a su hijo los derechos de esa cuenta; esta es una
inferencia del código, no una identificación del token activo mediante CIM.

El audit hook rechaza ciertos accesos en Python. No equivale a una denegación
Windows: Python advierte expresamente que `sys.addaudithook()` no sirve para
implementar un sandbox y puede eludirse desde código malicioso.
[Documentación oficial de Python](https://docs.python.org/3.13/library/sys.html#sys.addaudithook).

**No está demostrada la ausencia de escritura efectiva del receptor sobre la
base comercial. Ese requisito impide emitir APTO.** No se presume un permiso
denegado porque la base configurada sea temporal.

## 4. Revisión de los diez criterios solicitados

| Criterio | Hallazgo | Dictamen de auditoría |
| --- | --- | --- |
| 1. No cargar .env/credenciales | Entorno del hijo vaciado; allowlist Windows; Python -I -B; cwd TEMP; configuración directa con API key vacía y banderas falsas. No se invoca Settings.load/from_environment | Preparado en código; entorno activo no inspeccionado |
| 2. Sin escritura comercial efectiva | No hay identidad/token restringido en el lanzador; token activo no obtenido. El token auditor sí recibe permisos DACL | NO DEMOSTRADO; bloqueante |
| 3. Base temporal independiente | TemporaryDirectory nuevo fuera del proyecto, nombre y marca staging, O_EXCL y sin argumento de ruta | Verificado en código y pruebas informadas; path activo no inspeccionado |
| 4. No llamar servicios reales | No se construyen clientes/worker; hook bloquea DNS/conexiones externas de Python | No es política Windows de egress; garantía absoluta NO DEMOSTRADA |
| 5. Sin efectos comerciales por rutas | ReceiverApplication solo consulta salud o autentica/persiste IPN; ningún consumidor financiero del wake/cola | Verificado en código; no se observó ruta comercial |
| 6. Sin admin/debug/archivos | No hay file server ni rutas extra; probes locales 404/405 indicados | Verificado para rutas inspeccionadas |
| 7. Firma obligatoria | Header único, formato, HMAC SHA-512 y comparación constante; firma inválida no puede omitirse | Correcta técnicamente, pero secreto ficticio conocido no restringe emisor |
| 8. Límites/repetición | Cuerpo 64 KiB, presupuesto ASGI 2 s, espera SQLite 0.5 s, 8 concurrentes y dedup por hash | Parcial; sin rate limit/presupuesto global de eventos |
| 9. Logs | Access log desactivado; SafeStagingLog solo emite nivel y texto fijo, sin argumentos/tracebacks | Verificado en código; stdout histórico activo no capturado |
| 10. Bot/restock intactos | Solo lecturas y GET locales de diagnóstico; ningún proceso/tarea/archivo comercial alterado | Conservado durante esta auditoría |

El timeout keep-alive de 5 segundos no es un límite global de todas las peticiones.
El plazo ASGI de 2 segundos corresponde al cuerpo/procesamiento IPN; salud tiene
su presupuesto propio de 1 segundo. El límite de concurrencia no es solicitudes
por segundo ni una cuota de espacio en disco.

## 5. Firma, deduplicación y abuso público

La constante SYNTHETIC_SECRET aparece deliberadamente en el código del ensayo.
No se reproduce su valor aquí y no es una credencial comercial. Cualquiera que
conozca el fixture puede generar una firma válida: la firma obligatoria sigue
detectando manipulación, pero no autentica de forma exclusiva al propietario.

`persist_ipn()` deduplica mediante el hash del JSON canónico completo y una
PRIMARY KEY. Repetir exactamente el mismo cuerpo no añade otra fila al inbox.
Esto no limita cuerpos diferentes:

- El parser admite campos JSON adicionales con nombres válidos.
- El modelo PaymentSnapshot consume sus campos conocidos, pero el hash incluye
  también los adicionales. Variar un campo no comercial y volver a firmar cambia
  el hash sin necesariamente cambiar la asociación a la factura ficticia.
- Un conflicto autenticado de order_id añade auditoría de revisión; no requiere
  crear un evento nuevo en el inbox. No hay cuota global para estas escrituras.

Por inspección, un emisor que conoce el secreto puede producir entradas distintas
y hacer crecer inbox/auditoría. **Es un análisis de código, no un ataque ejecutado
contra el servidor.** No se enviaron POST ni se midió carga de abuso.

Nada de ello acredita Wallet: no hay conciliador financiero instalado en este
proceso. El riesgo es ruido, disco/CPU/SQLite y disponibilidad del equipo compartido
con el bot. La prueba de dos POST idénticos no demuestra protección ante ese caso.

El guard de red permite loopback para asyncio. No es un filtro general Windows
ni certifica aislamiento frente a otros servicios locales. No se ensayó un bypass
mediante código nativo, procesos hijos o lecturas ajenas al servidor.

## 6. Mínima solución segura propuesta, NO aplicada

Mantener por ahora el receptor local. Antes de publicar el ensayo:

1. **Separar la identidad y los archivos.** Ejecutar solo staging en una cuenta
   Windows no administradora dedicada, con copia limpia de código/dependencias
   y su propio TEMP. No copiar `.env`, `data`, `.runtime`, respaldos ni perfiles
   privados. Verificar con el token real del receptor que no puede leer .env ni
   leer/escribir/reemplazar la base, sus sidecars o crear/borrar archivos en sus
   directorios. Si se requieren ACL, aplicarlas únicamente a esa nueva identidad
   y con autorización; no negar acceso global ni alterar al usuario del bot.
2. **Separar la política de salida.** Para exigir prohibición de servicios reales
   incluso fuera del flujo normal de Python, preparar aislamiento/política Windows
   de red para el runtime dedicado. No bloquear el ejecutable Python que utiliza
   el bot comercial. Cloudflared, cuando sea autorizado, necesita su propia salida;
   el receptor solo necesita loopback. Una cuenta distinta por sí sola no limita
   Internet. Validar la política sin consultar las APIs comerciales.
3. **Cerrar la admisión de prueba.** Usar un secreto ficticio aleatorio por sesión
   por un canal local privado compartido con el probador, nunca el secreto real
   NOWPayments. Limitar tasa, ráfaga y presupuesto total de eventos/escrituras
   del ensayo; mantener firma, límites actuales y deduplicación. No basta cambiar
   el secreto dejando crecimiento ilimitado.
4. **Revalidar en el proceso final.** Identificar PID/token y socket desde una
   terminal con permisos suficientes; evaluar DACL/controles efectivos sin abrir
   escritura comercial. Repetir las pruebas aisladas, salud y firma, y probar
   rechazos de cuota/contexto con datos ficticios. Cambiar solo el receptor si
   luego se autoriza; no hace falta reiniciar ni modificar el bot comercial.

Una alternativa es un entorno desechable aislado sin carpetas comerciales
montadas. Su disponibilidad en esta edición Windows no se verificó. No se
crearon usuarios, entornos, reglas de firewall, ACL o servicios en esta tarea.

Esto requiere una fase posterior autorizada de preparación; no se incluye como
acción ya realizada ni como un permiso implícito para cambiar seguridad Windows.

## 7. Condiciones para reconsiderar el resultado

APTO exige evidencia simultánea de: token/identidad del receptor conocidos,
acceso comercial efectivamente denegado, salida externa del receptor restringida
si se mantiene ese requisito, SQLite temporal propia, solo rutas de ensayo,
firma obligatoria con secreto de sesión privado y límites de admisión probados.

Quick Tunnel hace accesible el servicio a quien tenga la URL y está destinado a
pruebas/desarrollo; no crea un sandbox para el proceso local ni garantiza uptime.
[Documentación oficial de Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

Por el dictamen **NO APTO**, no se facilita aquí un comando de apertura como si
la publicación estuviera aprobada. No se ejecutó cloudflared ni se registró URL
IPN en NOWPayments. Las 17 pruebas informadas y el healthcheck correcto validan
el comportamiento del ensayo, no los permisos Windows que faltan por acreditar.

No hay pruebas nuevas o cambios Python en esta fase. La totalidad de las pruebas
existentes queda conservada. El bot, restock y las cinco entregas inciertas no
fueron consultados ni modificados mediante SQLite.
