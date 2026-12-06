# Preparación HTTPS/IPN NOWPayments — JV Supply

Fecha: 4 de noviembre de 2026. **Preparación de staging; ningún servicio publicado.**

## 1. Resultado y límites

Se preparó un proceso ASGI independiente de Telegram, un servicio systemd, Caddy
para TLS y respaldos SQLite. **No se ejecutaron comandos de instalación Linux,
no se abrieron puertos, no se configuró NOWPayments ni se reinició el bot.**

Esta fase permite ensayar la recepción persistente de IPN. No es una pasarela
comercial activable cambiando una bandera. El receptor exige una base exclusiva
marcada como staging y no contiene cliente HTTP financiero, RPC, Wallet operativa,
coordinador de pedidos ni tareas de compra/entrega. No acepta la SQLite comercial.

## 2. Auditoría y arquitectura

Componentes existentes reutilizados:

- `IpnApplication`, ruta **POST `/payments/nowpayments/ipn`**.
- `IpnVerifier`: HMAC-SHA512, JSON ordenado recursivamente, firma de 128 caracteres
  hexadecimales y `hmac.compare_digest`. No se sustituyó el algoritmo.
- `PaymentSnapshot`: moneda `usdtbsc`, red compatible, importes Decimal, referencia
  y datos del pago. No se admiten otras redes como si fueran BEP20.
- Tablas `nowpayments_requests`, `nowpayments_inbox`, `nowpayments_queue`, auditoría
  y runtime del proveedor; intentos, recibos, restricciones y migraciones existentes.
- `DemoNowPaymentsFlow`: consulta posterior por `payment_id`, comprobación de
  contexto, blockchain, costos y conciliación. Continúa limitado a simulación.
- `purchase_jobs`, `FulfillmentCoordinator` y `DeliveryCoordinator`: siguen
  separados del receptor. **Un webhook nunca invoca estos coordinadores.**

Antes de esta fase no había servidor ejecutable ni instalación persistente fuera
de la base temporal. Se extrajeron dos operaciones comunes sin duplicar el motor:
`prepare_ipn_schema` y `persist_ipn`. `DemoNowPaymentsFlow` conserva su autorización
temporal y delega en ellas; el receptor usa la misma persistencia, con otra barrera
explícita de staging.

Al arrancar, el receptor compara el DDL de NOWPayments con el esquema canónico
mediante una conexión de solo lectura. Si es incompatible, rechaza el arranque;
no reescribe ni migra automáticamente una base ya existente. El marcador de
staging no sustituye esa comprobación.

```text
Internet → Caddy HTTPS → 127.0.0.1:8010 → receptor ASGI
                                           ↓ commit SQLite
                                inbox + auditoría + cola existente
                                           ↓ futuro proceso separado
                                 consulta API y conciliación
                                           ↓ autorización independiente
                              purchase job / Wallet según finalidad
```

Solo las primeras dos líneas se preparan para servicio persistente en esta fase.
El evento `wake` es local a cada proceso: no comunica procesos distintos. El
futuro conciliador debe consultar la cola persistente y respetar leases, backoff,
Retry-After y límites del proveedor. No debe depender exclusivamente de ese evento.

## 3. Seguridad y respuesta HTTP

La guía oficial exige verificar `x-nowpayments-sig` y responder con rapidez;
publica un objetivo de respuesta de 3,000 ms. El algoritmo existente coincide con
la [guía IPN oficial](https://nowpayments.zendesk.com/hc/en-us/articles/21395546303389-IPN-and-how-to-setup)
y el [SDK oficial](https://github.com/NowPaymentsIO/nowpayments-sdk-nodejs/blob/master/src/ipn.js).

Mejoras añadidas:

- JSON máximo 65,536 bytes tanto en Caddy como en ASGI; rechazo de firmas/headers
  duplicados, longitudes inválidas, compresión inesperada y cuerpos truncados.
- Presupuesto ASGI de 2 segundos para leer y persistir; SQLite espera hasta 0.5 s
  por un bloqueo. El plazo es una política interna, no garantía bajo fallos de disco
  o saturación del VPS. Debe medirse en Linux.
- `200` solo después del commit del inbox/cola, o ante un duplicado ya persistido.
- Una cola ausente genera error reintentable con rollback, evitando ACK de evidencia
  que no pueda recuperarse. Se conservan estados `done` y `review`; no se reabren.
- `400`: firma, JSON, formato o contexto no admitido; `405`: método no permitido;
  `413`: tamaño; `415`: tipo/codificación; `408`: cuerpo lento;
  `503`: receptor desactivado, persistencia no disponible o commit incierto.
- Un conflicto autenticado de pedido se audita y deja la solicitud en revisión.
  El ACK de esa recepción no significa que el pago haya sido aprobado.
- Timeout durante `to_thread`: el hilo puede terminar el commit después del `503`.
  La unicidad del evento hace seguro el reintento. Nunca se finge un rollback ni una
  confirmación financiera; la cola permite recuperar un commit tardío.
- Logs de aplicación con códigos fijos; no cuerpos, cabeceras, firmas, credenciales
  ni datos de entrega. Uvicorn sin access log; Caddy elimina el objeto `request`
  de sus logs de runtime. No habilitar logs de cuerpos ni modo debug en el proxy.

Un evento `finished` firmado sigue siendo **solo evidencia recibida**. La futura
conciliación debe consultar la API, comprobar identidad, usuario/finalidad/orden,
activo/red, importe realmente recibido, neto, vigencia, contrato y confirmaciones.
`confirmed`, `partially_paid`, moneda incorrecta o información contradictoria no
autorizan compras. Un TXID del usuario no prueba propiedad del depósito.

La canonicalización numérica existente conserva un dominio deliberadamente
restrictivo compatible con los vectores probados: rechaza números JSON con más
de 15 cifras significativas o fuera del rango seguro de JavaScript. Esto puede
rechazar una notificación auténtica no cubierta por esos vectores. Antes de usar
la cuenta comercial deben validarse sus formatos reales; no redondear importes
ni relajar la firma para conseguir aceptación.

## 4. VPS y dependencias

Base recomendada para el ensayo: VPS Linux dedicado con Ubuntu 24.04 LTS,
Python 3.12+, systemd, disco local persistente y permisos administrativos.
Dimensionamiento inicial orientativo: 1 vCPU, 1 GB RAM y espacio para base,
respaldos y journal; **no es un consumo medido ni un SLA**. No usar SQLite sobre
NFS ni compartir el archivo entre varios servidores.

`pyproject.toml` conserva las dependencias existentes y añade el extra
`ipn-server` con `uvicorn==0.54.0`, comprobado en
[PyPI](https://pypi.org/project/uvicorn/0.54.0/). No se necesitan FastAPI, Gunicorn,
Redis ni otro sistema de colas. La configuración sigue las opciones oficiales de
[Uvicorn](https://uvicorn.dev/settings/) y
[systemd](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html).

## 5. Instalación futura, todavía NO ejecutada

Los siguientes comandos son para **un VPS nuevo dedicado**, tras decidir dominio,
acceso y publicación. No ejecutarlos en la terminal del bot actual.

```bash
sudo apt update
sudo apt install --yes python3 python3-venv python3-pip ca-certificates curl gnupg
sudo useradd --system --home-dir /var/lib/jv-supply-ipn --shell /usr/sbin/nologin jv-ipn
sudo install -d -o root -g root -m 0755 /opt/jv-supply
sudo install -d -o root -g jv-ipn -m 0750 /etc/jv-supply
sudo install -d -o jv-ipn -g jv-ipn -m 0700 /var/lib/jv-supply-ipn
sudo install -d -o jv-ipn -g jv-ipn -m 0700 /var/lib/jv-supply-ipn/backups
```

Transferir una copia revisada del código a `/opt/jv-supply`. Excluir `.env`,
`.venv`, `data`, `.runtime`, backups, claves y cualquier base comercial. El receptor
no requiere el QR ni las direcciones del propietario. El código/venv deben ser de
root y no escribibles por `jv-ipn`; el usuario del servicio solo escribe su estado.

```bash
cd /opt/jv-supply
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install '.[ipn-server]'
sudo .venv/bin/python -m pip check
sudo install -o root -g jv-ipn -m 0640 deploy/ipn/receiver.env.example /etc/jv-supply/ipn.env
sudoedit /etc/jv-supply/ipn.env
sudo -u jv-ipn env DATABASE_PATH=/var/lib/jv-supply-ipn/nowpayments-ipn-staging.sqlite3 \
  /opt/jv-supply/.venv/bin/python -m jv_supply.ipn_server init-staging
sudo install -o root -g root -m 0644 deploy/ipn/jv-supply-ipn.service /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/ipn/jv-supply-ipn-backup.service /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/ipn/jv-supply-ipn-backup.timer /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/jv-supply-ipn.service
sudo systemd-analyze verify /etc/systemd/system/jv-supply-ipn-backup.service /etc/systemd/system/jv-supply-ipn-backup.timer
sudo systemctl daemon-reload
sudo systemctl enable --now jv-supply-ipn.service
sudo systemctl enable --now jv-supply-ipn-backup.timer
curl --fail --silent http://127.0.0.1:8010/healthz
```

Inicialmente la salud debe mostrar `DISABLED`: recepción desactivada y ninguna
capacidad financiera. `init-staging` se ejecuta **una sola vez**. Si el archivo ya
existe, se rechaza sin inicializarlo ni sobrescribirlo. Una inicialización
interrumpida queda pendiente de revisión; no se borra automáticamente.

Para reproducir exactamente un build posteriormente, después de validar Linux:

```bash
# Ejecutar desde /opt/jv-supply; archivar estos artefactos fuera del repositorio.
sudo install -d -o root -g root -m 0755 /opt/jv-ipn-build
sudo .venv/bin/python -m pip wheel '.[ipn-server]' --wheel-dir /opt/jv-ipn-build/wheelhouse
.venv/bin/python -m pip freeze --exclude jv-supply | sudo tee /opt/jv-ipn-build/requirements.lock >/dev/null
find /opt/jv-ipn-build/wheelhouse -type f -exec sha256sum {} + | sudo tee /opt/jv-ipn-build/SHA256SUMS >/dev/null
```

Conservar código revisado, versión de Python/SO, lock y wheelhouse. Validar una
instalación nueva con `pip install --no-index --find-links ... -r requirements.lock
'jv-supply[ipn-server]==0.1.0'`. Las dependencias transitivas actuales aún se
resuelven durante el primer build: **no existe todavía un lock Linux probado**.
No reconstruir un release aprobado resolviendo versiones nuevas sin revisar.

## 6. Variables y aislamiento

Archivo nuevo de ejemplo: `deploy/ipn/receiver.env.example`. No se modifica el
`.env` existente del bot ni se copian sus credenciales.

| Variable | Uso |
| --- | --- |
| `DATABASE_PATH` | Ruta absoluta dedicada, nombre obligatorio `nowpayments-ipn-staging.sqlite3`, marcador interno obligatorio. |
| `NOWPAYMENTS_IPN_RECEIVE_ENABLED` | `false` por defecto; habilita exclusivamente recepción de ensayo. |
| `NOWPAYMENTS_IPN_SECRET` | Se introduce localmente para la recepción habilitada; nunca en chat/Git. |
| `NOWPAYMENTS_IPN_CALLBACK_URL` | URL HTTPS propia, sin valor inventado; ruta exacta del proyecto. |
| `NOWPAYMENTS_API_KEY` | No necesaria para este receptor; queda vacía. Reservada para futuro conciliador autorizado. |
| `NOWPAYMENTS_REAL_CREATE_ENABLED` | `false`; creación real bloqueada. |
| `NOWPAYMENTS_REAL_CREDIT_ENABLED` | `false`; acreditación real bloqueada. |
| `NOWPAYMENTS_REAL_PURCHASE_ENABLED` | `false`; compras reales bloqueadas. |
| `NOWPAYMENTS_REAL_DELIVERY_ENABLED` | `false`; entregas reales bloqueadas. |
| `NOWPAYMENTS_REAL_OUTGOING_ENABLED` | `false`; retiros/pagos salientes bloqueados. |

El alias existente `NOWPAYMENTS_IPN_URL` sigue admitido. Si ambos nombres tienen
valores distintos, el arranque se rechaza. Los cinco flags financieros continúan
rechazando `true`, independientemente del flag de recepción. El servidor no carga
`.env` automáticamente ni genera claves. systemd lee únicamente su EnvironmentFile.

## 7. HTTPS con Caddy

Primero hacen falta un dominio/subdominio **real del propietario**, DNS A/AAAA
correctos y decisión explícita de permitir TCP 80/443 en el firewall del VPS y
del proveedor. No inventar valores ni publicar 8010: solo escucha en loopback.
Caddy debe conservar su almacenamiento de certificados. Ver
[requisitos oficiales de HTTPS](https://caddyserver.com/docs/automatic-https).

Instalación futura basada en el
[repositorio oficial de Caddy](https://caddyserver.com/docs/install#debian-ubuntu-raspbian):

```bash
# VPS nuevo: impedir que el paquete publique su sitio predeterminado al instalar.
sudo systemctl mask caddy.service caddy-api.service
sudo apt install --yes debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
sudo chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
sudo apt update
sudo apt install --yes caddy
sudo install -o root -g root -m 0644 /opt/jv-supply/deploy/ipn/Caddyfile.example /etc/caddy/Caddyfile
sudo install -d -m 0755 /etc/systemd/system/caddy.service.d
sudoedit /etc/systemd/system/caddy.service.d/jv-ipn.conf
```

Contenido del drop-in: `[Service]`, seguido de una línea
`Environment=JV_IPN_DOMAIN=` que el administrador completará con su dominio real.
No dejarlo vacío ni introducir una URL completa en esa variable.

```bash
# Definir JV_IPN_DOMAIN en esta sesión con el mismo dominio real, sin secretos.
test -n "$JV_IPN_DOMAIN"
sudo env JV_IPN_DOMAIN="$JV_IPN_DOMAIN" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
# Solo después de validar dominio, firewall y autorización de publicación:
sudo systemctl unmask caddy.service
sudo systemctl daemon-reload
sudo systemctl enable --now caddy.service
```

La plantilla publica exclusivamente la ruta IPN, con límite de cuerpo y timeouts.
`/healthz` queda accesible solo directamente desde localhost, no por el proxy.
El resto responde 404. No usar `tls internal` como si fuera certificado público
válido ni omitir validación TLS en clientes.

Caddy y systemd **no pudieron validarse en este entorno Windows**; `caddy validate`,
`systemd-analyze verify` y ensayo TLS son puertas obligatorias en Linux. No se
asegura certificado emitido ni disponibilidad 24/7 sin ese despliegue.

## 8. NOWPayments después del despliegue

**No registrar todavía la URL de staging como callback comercial del panel.** Una
base nueva no tiene solicitudes de pago asignadas: rechaza los payment_id ajenos
con 400. Tampoco crea facturas ni dispone de un conciliador comercial.

En una fase posterior, tras aprobar integración operativa y soporte del negocio:

1. Verificar recepción por HTTPS público y correspondencia de secreto IPN usando
   el procedimiento oficial, sin compartirlo ni imprimirlo.
2. Configurar manualmente la URL auténtica en el panel y el campo
   `ipn_callback_url` de futuras creaciones autorizadas, cuando corresponda.
3. Comprobar restricciones de red y lista de IPs vigente en la guía oficial;
   no fijar una lista histórica como garantía de autenticidad. La firma sigue
   siendo obligatoria. Evitar CAPTCHA o autenticación interactiva en esa ruta.
4. No habilitar creación de pagos ni enviar dinero para ensayar esta preparación.

## 9. Ensayos y diagnóstico

Las pruebas nuevas invocan ASGI en memoria: no abren sockets ni mandan mensajes.
Incluyen POST firmado, firma inválida, duplicados, orden de eventos, parcial,
pendiente, finished, fallos reales de bloqueo SQLite temporal, rollback, timeout
durante commit, reinicio y recuperación por un conciliador **MockTransport**.

Procedimiento de IPN firmado simulado: ejecutar `tests.test_ipn_server`. Cada
fixture crea una solicitud falsa individual y firma su JSON con un secreto de
prueba; confirma inbox/cola y ausencia de efectos financieros. Otro test ejecuta
la consulta posterior simulada en una base temporal y comprueba recibo/job únicos.
No hay ruta pública para sembrar solicitudes o fingir pagos confirmados.

Tras instalar en un VPS de ensayo:

```bash
sudo systemctl status jv-supply-ipn.service --no-pager
sudo journalctl -u jv-supply-ipn.service --since '15 minutes ago' --no-pager
curl --fail --silent http://127.0.0.1:8010/healthz
sudo -u jv-ipn env DATABASE_PATH=/var/lib/jv-supply-ipn/nowpayments-ipn-staging.sqlite3 \
  /opt/jv-supply/.venv/bin/python -m jv_supply.ipn_server status
sudo systemctl list-timers jv-supply-ipn-backup.timer --no-pager
```

`READY_STAGING` solo significa base accesible y recepción habilitada; `DISABLED`
significa recepción apagada; `503 UNAVAILABLE`, revisar permisos/disco/base. Ninguno
certifica disponibilidad del conciliador, fondos o entrega. `status` muestra solo
conteos y atraso de cola, sin usuarios, referencias, direcciones ni importes.

Probar HTTPS/ruta en el VPS no demuestra por sí solo una conciliación. El ensayo
firmado **a través de Caddy/TLS desplegados** sigue pendiente y requiere un fixture
de staging aprobado, sin conectar la cuenta comercial ni proporcionar un endpoint
público que cree evidencias falsas. No habilitar logs detallados para resolverlo.

## 10. Respaldos y restauración

El servicio/timer de ejemplo crea un respaldo diario, con nombre UTC único y modo
0600. Usa `sqlite3.Connection.backup`, incluyendo el estado WAL, no copia a ciegas
solo el archivo principal. Valida integridad y marcador. No sobrescribe ni elimina
respaldos. Si falla, conserva el archivo para revisión y devuelve código no cero.

```bash
sudo -u jv-ipn env DATABASE_PATH=/var/lib/jv-supply-ipn/nowpayments-ipn-staging.sqlite3 \
  /opt/jv-supply/.venv/bin/python -m jv_supply.ipn_server backup \
  --directory /var/lib/jv-supply-ipn/backups
```

El respaldo local no cubre pérdida del VPS. Preparar copia externa cifrada,
control de acceso, alerta de fallos y política de retención aprobada; no se añade
borrado automático. El journal y backups necesitan límites/observación de disco.

Restauración futura: detener **solo el receptor IPN del VPS de ensayo**, conservar
la base anterior y restaurar a otro directorio nuevo. No tocar el bot Windows:

```bash
sudo systemctl stop jv-supply-ipn.service
# Crear un directorio nuevo bajo /var/lib/jv-supply-ipn, propiedad de jv-ipn.
# Definir RESTORE_DIRECTORY y BACKUP_FILE con rutas reales revisadas.
test -d "$RESTORE_DIRECTORY"
test -f "$BACKUP_FILE"
sudo -u jv-ipn env DATABASE_PATH="$RESTORE_DIRECTORY/nowpayments-ipn-staging.sqlite3" \
  /opt/jv-supply/.venv/bin/python -m jv_supply.ipn_server restore-staging --backup "$BACKUP_FILE"
sudo -u jv-ipn env DATABASE_PATH="$RESTORE_DIRECTORY/nowpayments-ipn-staging.sqlite3" \
  /opt/jv-supply/.venv/bin/python -m jv_supply.ipn_server check
sudoedit /etc/jv-supply/ipn.env
# Ajustar únicamente DATABASE_PATH al destino restaurado, luego:
sudo systemctl start jv-supply-ipn.service
curl --fail --silent http://127.0.0.1:8010/healthz
```

El destino debe ser inexistente; la herramienta no reemplaza bases existentes.
Ensayar deduplicación y cola tras restaurar antes de reanudar recepción. Si falla
el proceso, systemd limita reinicios a cinco por cinco minutos con pausa de 5 s;
un administrador debe resolver la causa, no forzar bucles infinitos.

## 11. Archivos y pruebas

Modificados:

- `jv_supply/nowpayments_flow.py`: persistencia/esquema compartidos, límites ASGI,
  tiempo de respuesta y errores saneados; ninguna compra desde el webhook.
- `jv_supply/nowpayments.py`: alias callback URL compatible y conflicto rechazado.
- `pyproject.toml`: dependencia opcional del servidor.

Nuevos:

- `jv_supply/ipn_server.py`.
- `deploy/ipn/receiver.env.example` y `Caddyfile.example`.
- `deploy/ipn/jv-supply-ipn.service`.
- `deploy/ipn/jv-supply-ipn-backup.service` y `.timer`.
- `tests/test_ipn_server.py` y este documento.

**31 pruebas nuevas; 1,493 métodos definidos según recuento estático**, conservando
los 1,462 anteriores sin editar sus pruebas. Se intentó una vez la ejecución
focalizada y Python devolvió «Acceso denegado». **0 pruebas ejecutadas en Codex**;
suite y nuevo receptor pendientes de validación. No se inventan resultados.

Como comprobación auxiliar, se cargó el esquema en SQLite en memoria mediante
Node: 32 sentencias SQL pudieron prepararse, `integrity_check` devolvió `ok` y el
marcador rechazó modo comercial. Esto no ejecuta Python ni sustituye las pruebas.

Comandos PowerShell desde la raíz:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_ipn_server tests.test_nowpayments_integration tests.test_complete_demo -v
& .\scripts\Validar-JVSupply.ps1
```

## 12. Lista previa a cualquier producción financiera

- [ ] Suite completa aprobada y ensayo Linux de unidades, proxy, TLS y restauración.
- [ ] Dominio, VPS, DNS y política de firewall decididos por el propietario.
- [ ] Build/lock Linux y artefactos inmutables, monitorización y alertas operativas.
- [ ] IPN firmado ensayado a través de la infraestructura desplegada, sin dinero.
- [ ] Facturas/destinos y referencias auténticas, atribución inequívoca y QR por factura
      compatibles; el QR fijo comercial no sirve para un destino diferente.
- [ ] Conciliador separado real auditado, con consultas API y evidencia blockchain
      confiables, costos/neto verificados y operaciones idempotentes.
- [ ] Política aprobada de parciales, pagos tardíos y vigencia (15 min visuales frente
      a límite interno previo de hasta 10 min todavía requiere decisión).
- [ ] Autorización y pruebas independientes de créditos Wallet, compras y entregas.
- [ ] Manejo administrativo de compras/envíos inciertos y recuperación tras pérdida
      del VPS; no asumir que Telegram y SQLite ofrecen un commit conjunto.

El receptor preparado no cambia checkout, Wallet, QR, precios, inventario, restock
ni datos históricos comerciales. Binance Pay sigue retirado. Todas las funciones
comerciales reales y los retiros permanecen bloqueados.

## 13. Corrección de portabilidad de las fixtures IPN

La validación posterior del propietario ejecutó 1,493 pruebas y registró 29
errores, todos `dedicated_staging_database_required`, sin otros tipos de error
ni fallos de aserción en el registro completo revisado.

La carpeta temporal de Windows usa un alias corto 8.3. La comprobación local de
filesystem confirmó que ese alias y su expansión larga apuntan al mismo
directorio, pero la representación cambia al resolverla. Por tanto, la condición
estricta `path.resolve() != path.absolute()` rechazaba las rutas de las fixtures
antes de poder comprobar el marcador y el esquema.

Se corrigió únicamente `tests/test_ipn_server.py`: las tres construcciones de
rutas ahora resuelven el directorio temporal propio antes de añadir
`STAGING_FILENAME`. Se mantiene intacta la función de producción `staging_path`,
incluidos nombre dedicado, ruta absoluta y rechazo de redirecciones. No se
canonicalizan indiscriminadamente rutas provenientes de la configuración.

Dos pruebas nuevas comprueban que una fixture canónica permite inicializar el
receptor sin alterar una SQLite vecina, y que rutas redirigidas/no canónicas siguen
siendo rechazadas sin crear archivos. Permanecen las pruebas anteriores de nombre
comercial, base sin marcador, esquema incompatible y prohibición de sobrescritura.

Total actualizado: **33 pruebas IPN y 1,495 métodos de prueba en la suite**, según
recuento estático. La ejecución focalizada en Codex volvió a devolver «Acceso
denegado» antes de cargar Python: **0 pruebas ejecutadas**. Debe confirmarse en
PowerShell que desaparecen los 29 errores y que no hay errores posteriores que
quedasen ocultos por la inicialización fallida:

```powershell
& .\.venv\Scripts\python.exe -m unittest tests.test_ipn_server -v
& .\scripts\Validar-JVSupply.ps1
```

No se modificaron configuración, código financiero, firmas IPN, rutas o bases
comerciales ni la lógica del receptor; tampoco se reinició JV Supply.
