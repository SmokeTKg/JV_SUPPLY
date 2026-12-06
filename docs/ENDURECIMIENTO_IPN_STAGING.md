# Staging IPN: preparación de aislamiento y admisión limitada

5 de noviembre de 2026. **PREPARADO, NO APLICADO. Sigue NO APTO para publicar.**

No se crearon cuentas, cambiaron permisos, instalaron dependencias, aplicaron
reglas, iniciaron procesos de servidor ni abrió un túnel. El receptor local que
ya estaba encendido y el bot comercial no fueron detenidos o modificados.

No puedo garantizar aislamiento Windows en esta computadora antes de aplicar
una configuración autorizada y medirla bajo la identidad real del receptor.
Los scripts rechazan configuraciones incompletas; no convierten un informe
rellenado o un audit hook Python en una frontera de seguridad.

## Arquitectura mínima propuesta

```mermaid
flowchart LR
    P[Proyecto comercial: sin cambios] -. solo allowlist de código y esquemas .-> B[Paquete independiente]
    B --> A[app + tools + venv: lectura/ejecución para SID staging]
    B --> R[run: escritura privada del SID staging]
    U[Cuenta Windows dedicada no administradora] --> V[Verificador nativo de archivos y red]
    V -->|Solo si verificable| S[Python del paquete: mismo SID y otra prueba de red]
    S --> H[Receptor endurecido: 127.0.0.1:8766]
    H --> T[SQLite temporal + un evento ficticio]
    D[.env, SQLite, backups e inventario comerciales] -. denegación Windows pendiente .-> U
```

El puerto nuevo 8766 evita sustituir el receptor existente de 8765. No se crea
un motor financiero: se reutilizan firma, receptor y persistencia del proyecto.
No se incluye `bot.py`, clientes de proveedores, fulfillment, configuración,
credenciales, snapshots de catálogo, bases, pedidos o registros de clientes.

El paquete contiene **16 módulos Python y 18 esquemas SQL**, más cuatro
herramientas. Los DDL históricos son necesarios para inicializar una base nueva
compatible; no son datos históricos ni reactivan métodos comerciales. El receptor
no construye un conciliador, cliente comercial o consumidor de su cola.

## Archivos añadidos

| Archivo | Finalidad |
| --- | --- |
| `jv_supply/ipn_staging_hardened.py` | Secreto por sesión, cuotas, fixture estricto y caducidad, sin activación automática |
| `scripts/staging/Preparar-Paquete-IPN.ps1` | Plan por defecto; copia allowlist solo con -Build explícito |
| `scripts/staging/Verificar-IPN-Aislado.ps1` | Comprobaciones negativas y política activa, sin cambiar Windows |
| `scripts/staging/Iniciar-IPN-Aislado.ps1` | Exige verificación previa, entorno filtrado y Python separado |
| `scripts/staging/run_isolated_ipn.py` | Verifica SID del propio hijo y bloqueo de red antes de escuchar |
| `scripts/staging/Probar-IPN-Aislado.ps1` | Lee secreto privado del ensayo; firma/repite fixture y prueba firma inválida |
| `deploy/ipn-isolated/policy.example.json` | Política incompleta intencionadamente: nunca autoriza arranque por defecto |
| `deploy/ipn-isolated/offline-sandbox.example.wsb` | Alternativa offline; sin red, portapapeles ni carpetas montadas |
| `tests/test_ipn_staging_hardened.py` | 17 pruebas aisladas de admisión y ausencia de efectos financieros |
| `docs/ENDURECIMIENTO_IPN_STAGING.md` | Este plan, autorizaciones y límites |

No se cambiaron los archivos existentes, las migraciones, el receptor de 8765,
Wallet, pagos, QR, checkout, restock ni sus cinco entregas históricas inciertas.

## Autorizaciones necesarias: ninguna se presupone

| Paso futuro | Autorización necesaria | Efecto y límite |
| --- | --- | --- |
| Copiar el paquete a un directorio nuevo fuera del proyecto | Aprobar ubicación y -Build | Solo código/esquemas de la allowlist; nunca copiar .env/data/.runtime/.venv comercial |
| Crear cuenta dedicada no administradora | Autorización administrativa explícita | Nombre elegido por propietario, contraseña local mediante SecureString, sin guardarla ni pegarla en chat |
| Preparar Python y venv independientes | Aprobar instalación/ubicación | Python base de confianza administrado, sin reutilizar el entorno activo del bot |
| Aplicar ACL de la cuenta nueva | Autorización administrativa explícita por rutas | Denegar a su SID los recursos comerciales; conservar todos los derechos del usuario comercial |
| Aplicar bloqueo de salida por SID | Autorización administrativa explícita | Todos los programas/protocolos de esa identidad; no una regla global ni una regla sobre Python comercial |
| Rellenar política protegida e inventario de rutas | Revisión del propietario/administrador | SID reales, cobertura de backups/inventario y rutas existentes, sin inventarlos |
| Ejecutar verificaciones y arrancar solo staging | Autorización posterior | No reinicia el bot; no crea túnel |
| Exponer por Cloudflare | Otra autorización, después de dictamen APTO | Fuera de esta preparación; sin comando automático |

No hay script de aplicación de ACL/firewall/usuarios en este paquete. Se evita
una instalación privilegiada automática no revisada. Las operaciones se preparan
como pasos administrativos, no se ejecutan ni se encadenan al inicio del servidor.

## Identidad, permisos y paquete

Nombre propuesto, todavía inexistente: `JVSupplyIPNStage`. No es un ID real ni se
ha creado. Resolver después su SID real y el de la cuenta que ejecuta el bot;
no sustituir este último por el usuario del auditor o un administrador diferente.

Diseño de permisos que deberá aprobarse:

- Bundle nuevo fuera de todos los ancestros/directorios comerciales. Código,
  herramientas, política, manifiesto y dependencias pertenecen a administrador/
  SYSTEM y permiten a staging solo lectura y ejecución, sin Delete/WriteDac.
- `run` tiene DACL protegida: solo SID staging, SYSTEM y Administradores. Staging
  puede escribir allí; sin usuarios genéricos, invitados o identidad comercial.
- Denegación expresa solo al SID nuevo sobre el proyecto comercial y cada
  ubicación externa de backups/inventario. Incluir .env, base, WAL/SHM, carpetas
  padre y directorios con snapshots. Revisar hijos con herencia protegida.
  No usar Deny Everyone, quitar derechos al propietario ni cambiar ACL globales.
- El usuario dedicado no es administrador, no posee claves comerciales y no
  puede cambiar políticas de Windows. No instalar su venv con su propiedad sobre
  código: un propietario puede obtener WriteDac aunque parezca tener solo RX.

La política de ejemplo contiene SID y rutas vacíos y CoverageConfirmedByOwner=false.
El arranque debe fallar hasta revisarla. Si existen backups fuera de las rutas
listadas, la cobertura no está completa: no marcar el booleano por conveniencia.

### Comprobaciones negativas preparadas

Ejecutar el verificador **desde la cuenta dedicada**, después de autorización:

```powershell
& '<PAQUETE_AISLADO>\tools\Verificar-IPN-Aislado.ps1'
```

El script usa CreateFileW con OPEN_EXISTING y CloseHandle; no usa ReadFile,
WriteFile, truncado, creación, renombrado o eliminación. Para recursos comerciales
exige ERROR_ACCESS_DENIED al solicitar lectura, escritura, append, Delete,
WriteDac y, en directorios, DeleteChild. Un archivo inexistente o error de sharing
no equivale a denegación. Si inesperadamente obtiene un handle, lo cierra sin
escribir y rechaza el arranque.

También comprueba que no sean modificables política/código/venv, manifiesto SHA256,
base Python fuera del proyecto, DACL privada de run y ausencia de reparse points
en ancestros del bundle. Revisión de reparse points/ACL de todas las rutas y de
la instalación base de Python sigue siendo parte de la aceptación administrativa.
No se debe ampliar permisos para hacer que un verificador dé verde.

El lanzador conserva el SID del proceso verificado y el hijo Python vuelve a
obtener su propio SID con la API Windows antes de servir. Se necesitan además
PID/listener/token observados en el despliegue final; no bastan archivos de reporte.

## Red: evidencia necesaria y límites

Una cuenta diferente no bloquea Internet. El diseño requiere una regla efectiva
de salida Block, Any profile/program/protocol/destination, ligada exclusivamente
al SID staging mediante el filtro LocalUser SDDL. No se modifica MpsSvc ni perfiles
del sistema; deben estar activos. Cloudflared, si luego se autoriza, utilizará
otra identidad/proceso, nunca una excepción global para el receptor.

El verificador consulta ActiveStore, filtros y perfiles; no crea reglas. Rechaza
reglas inexistentes, globales sin filtro SID o limitadas a un único ejecutable.
Así no se considera suficiente bloquear Python mientras sus hijos pueden salir.
Microsoft documenta los filtros de usuario, programa y protocolo de
[New-NetFirewallRule](https://learn.microsoft.com/en-us/powershell/module/netsecurity/new-netfirewallrule).
La aplicación exacta debe revisarse para esta instalación; no se ha demostrado
que ese filtro funcione aquí con los permisos de una cuenta no administradora.

Tanto PowerShell como el **hijo Python real** intentan una conexión TCP al rango
documental TEST-NET, sin DNS/HTTP ni contacto a proveedores: solo aceptan como
evidencia un rechazo Windows 10013. Timeout, falta de ruta o ConnectionRefused no
son prueba de política. El diagnóstico puede fallar por falta de permisos para
leer ActiveStore: se conserva NO APTO, no se elimina esa comprobación.

Antes de APTO hay que verificar también IPv6 y la accesibilidad loopback: no
permitir que el receptor use proxies/servicios locales para salir o llegar a
recursos comerciales. Si bloquear por cuenta impide los mecanismos internos de
asyncio o no permite demostrar estas condiciones, **no crear excepciones amplias**:
usar la alternativa virtualizada y revisar la arquitectura de red aparte.

Las pruebas automáticas no instalan ni validan firewall Windows. No se utiliza
StagingAuditGuard ni otro hook Python como frontera del nuevo entorno.

## Secreto, cuotas y retención implementados

- Nuevo secreto ficticio CSPRNG de 256 bits por sesión. No se reutiliza la constante
  conocida, una API key ni una variable de .env. No se imprime ni se pasa por argv.
- El hijo escribe `run/current-session.json` con O_EXCL, solo dentro de la DACL
  privada verificada. Contiene secreto y fixture ficticios, nunca credenciales
  comerciales. El probador de la misma identidad lo lee localmente sin mostrarlo.
- Solo se acepta el payload ficticio exacto, sin campos extra, cambios de importe,
  moneda, factura, TXID o nonce. Se conserva HMAC SHA-512, comparación constante
  y la persistencia/deduplicación existentes. Un fixture no equivale a pago real.
- Máximo **4 KiB**, presupuesto global IPN **2 segundos**, **5 solicitudes por
  segundo**, **20 por minuto**, **120 admitidas por sesión** y **1 evento distinto**.
  Las cuotas cubren salud, firmas inválidas y rutas inexistentes. Exceso: HTTP 429.
  Sin nuevos eventos de revisión por variantes arbitrarias firmadas.
- La estructura en memoria también está acotada. Solo se persiste el fixture y
  su auditoría normal, sin borrar ni debilitar triggers históricos.
- Caducidad **15 minutos**: se devuelve 410 al vencer y el runner solicita cierre
  del servidor. En parada normal elimina solo el control creado por esa invocación
  y su TemporaryDirectory. Nunca aplica limpieza global o a la base comercial.
- Una caída brusca puede dejar restos privados sintéticos. El control existente
  impide arrancar otra sesión encima. Antes de limpiar, comprobar PID terminado y
  la ruta exacta de run/temporales del paquete; no borrar carpetas calculadas sin
  comprobar límites. No se promete borrado físico seguro o limpieza tras apagón.

Las cuotas limitan escrituras y trabajo aceptado; no constituyen una protección
completa frente a DDoS o agotamiento de recursos del host. Se requiere observación
de CPU/RAM y cuotas del entorno si se llega a publicar.

## Procedimiento preparado, todavía NO aplicado

Vista previa segura desde el proyecto (única modalidad ejecutada en esta fase):

```powershell
& .\scripts\staging\Preparar-Paquete-IPN.ps1
```

Después de autorización de copia y ubicación:

```powershell
& .\scripts\staging\Preparar-Paquete-IPN.ps1 -Build -Destination '<RUTA_ABSOLUTA_NUEVA_FUERA_DEL_PROYECTO>'
```

El destino debe ser nuevo, sin reparse points; no se copia venv comercial. El
administrador autorizado prepara Python/venv privados y los dos paquetes de
`requirements-staging.txt`, configura cuenta/ACL/red y rellena policy.json.
La dependencia y la cuenta se preparan antes del bloqueo de red, usando una
identidad administrativa autorizada; no se da acceso a claves comerciales.

Tras aprobar esas condiciones, en terminales de la identidad dedicada:

```powershell
& '<PAQUETE_AISLADO>\tools\Verificar-IPN-Aislado.ps1'
& '<PAQUETE_AISLADO>\tools\Iniciar-IPN-Aislado.ps1'
```

En otra terminal de esa misma identidad:

```powershell
& '<PAQUETE_AISLADO>\tools\Probar-IPN-Aislado.ps1'
```

Detener con Ctrl+C solo en la terminal del receptor, o esperar el máximo de 15
minutos. El lanzador solo puede terminar su propio hijo. No buscar/matar Python
por nombre. El bot y receptor antiguos no se reinician mediante estas herramientas.
No hay comando ni acción de Cloudflare en el paquete.

## Pruebas y evidencia de esta preparación

Se añadieron **17 métodos**, total estático **1,587**. Cubren secretos nuevos,
rechazo de la clave publicada, HMAC obligatorio, duplicados, nonces/contextos,
rutas, ráfaga, tasa, cuota de sesión, caducidad, tamaño, timeout, concurrencia y
limpieza del temporal sin movimientos financieros.

```powershell
& .\.venv\Scripts\python.exe -B -m unittest tests.test_ipn_staging_hardened tests.test_ipn_local_staging tests.test_ipn_server -v
```

Esperado por recuento: **67** (17 + 17 + 33). Posteriormente:

```powershell
& .\scripts\Validar-JVSupply.ps1
```

Codex intentó una vez el comando focalizado: Python devolvió «Acceso denegado»
antes de unittest. **0 pruebas Python ejecutadas**, sin reintento. Pasaron el
análisis sintáctico de cuatro PowerShell, controles léxicos de tres Python,
validación JSON/XML y vista PLAN_ONLY de la allowlist. No equivalen a ejecutar
Python ni a validar ACL, cuenta, firewall, runner o sockets de Windows.

## Alternativa gratuita más segura en esta computadora

Lectura de registro realizada: EditionID = **CoreSingleLanguage**, edición Home.
No se activaron características ni se comprobó virtualización. Microsoft indica
que [Windows Sandbox no está soportado en Home](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-overview).
El .wsb preparado queda solo como referencia para una edición compatible; no es
una solución disponible demostrada en esta máquina y no se propone pagar una
actualización para este ensayo.

Alternativa: **VM Linux desechable en VirtualBox Base**, sin Extension Pack,
carpetas compartidas, portapapeles, drag-and-drop, credenciales o discos comerciales.
Oracle publica el [paquete Base bajo GPLv3 y disponible gratuitamente](https://www.oracle.com/virtualization/technologies/vm/downloads/virtualbox-downloads.html).
Para ensayos offline, NIC desconectada; transferir solo el bundle revisado por
un medio de solo lectura. Inicialmente no habilitar NAT, bridge o acceso al host.
Hardware/VT-x/AMD-V, RAM, instalación y compatibilidad con otros hipervisores
siguen sin verificarse; no se instaló VirtualBox ni se creó una VM.

Esto separa archivos y kernel del bot. **Una VM offline no puede servir un Quick
Tunnel.** Para un futuro HTTPS público, diseñar aparte una red que permita al
forwarder salir y mantenga al receptor sin salida, con usuarios separados y
filtrado del kernel invitado, sin acceso al host/LAN. No presentar NAT o host-only
como bloqueo suficiente: [Oracle distingue esos modos de red](https://docs.oracle.com/en/virtualization/virtualbox/7.2/user/networkingdetails.html).

## Evidencia que permitiría emitir APTO

1. SID/token/PID del receptor conocidos y sin privilegios administrativos.
2. Denegaciones reales bajo esa identidad y el hijo en todos los recursos
   comerciales, backups/inventario, padres y sidecars; código/política inmutables.
3. Filtros activos de red y rechazos efectivos, también IPv6/loopback según
   corresponda; no inferidos de timeout ni de no conocer una API key.
4. Escucha exclusiva loopback 8766, solo rutas de salud/IPN, fixture y secreto de
   sesión privados; ninguna ruta/worker financiero o salida comercial.
5. OK de pruebas y ensayo local de cuotas, rechazo de variantes y parada/retención.
6. Revisión del propietario sobre cobertura, recursos y plan de recuperación,
   seguida de autorización específica para exposición temporal.

Hasta obtener esa evidencia, **NO APTO**. No se debe modificar el verificador,
rellenar campos ficticios o activar el túnel para saltar los bloqueos.
