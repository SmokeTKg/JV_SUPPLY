# Diagnóstico de pagos pequeños USDT BSC — NOWPayments

Fecha: 3 de noviembre de 2026.

**Conclusión actual: PENDIENTE DE VERIFICACIÓN**, especialmente para ventas
inferiores a 1 USD. La captura real del propietario confirma selección USDTBSC
y un mínimo variable pequeño en ese momento; no demuestra disponibilidad global,
costos netos ni aprobación comercial. No se fija ningún mínimo histórico en el código.

En esta revisión Codex solo consultó documentación pública y modificó el diagnóstico,
sus pruebas y este informe. No efectuó consultas autenticadas nuevas, no leyó
`.env` ni abrió una base comercial. El intento de ejecutar Python devolvió
«Acceso denegado»; la nueva ejecución real GET queda pendiente de PowerShell.

## 0. Evidencia real recibida y causa del diagnóstico incompleto

Datos comunicados por el propietario, **históricos y no reconsultados por Codex**:

- Moneda USDTBSC seleccionada en la cuenta: sí.
- Mínimo variable observado: **0.0830633 USDTBSC**.
- Mínimo fijo observado: **8.04212284 USDTBSC**.
- `/currencies`: error HTTP; código exacto, cuerpo saneado y hora no aportados.
- `/estimate`: devolvió importes, pero no se aportaron sus seis valores exactos.
- Disponibilidad global, equivalentes USD de los mínimos e ingreso neto: no verificados.

**Causa demostrada de la falta de precisión del diagnóstico:** el cliente anterior
convertía errores HTTP no clasificados en `api_error` y descartaba el número de
estado. No guardaba una respuesta saneada ni ofrecía `/full-currencies` como
alternativa. No se encontró un registro local del diagnóstico que permita recuperar
el HTTP perdido. URL, `x-api-key`, timeout de 5 segundos y parámetros del código
coinciden con la referencia oficial consultada; no se demostró que causaran el fallo.

**Causa remota del error de `/currencies`: no determinada.** No se atribuye a
autenticación, rate limit, endpoint retirado o caída sin evidencia. En la versión
anterior 401/403, 429 persistente, timeout y 5xx persistente detenían el lote; si
el mismo proceso completó consultas posteriores, eso limita las hipótesis, pero
no permite reconstruir un código HTTP concreto ni garantiza que se ejecutara
exactamente aquella versión.

El código actualizado conserva por solicitud: ruta permitida, HTTP exacto o ausencia
de respuesta, hora UTC, motivo, estructura saneada del cuerpo y código del proveedor
solo si pertenece a una lista cerrada. Nunca expone mensajes libres, identificadores
de petición, cabeceras o JSON crudo. Esto permitirá identificar el fallo en el
siguiente diagnóstico sin revelar credenciales.

### Tabla de la captura histórica, sin completar datos por suposición

| PRECIO USD | MÍNIMO SUPERADO | MONEDA HABILITADA | DISPONIBILIDAD GLOBAL | CANTIDAD ESTIMADA USDTBSC | COSTOS CONOCIDOS | COSTOS DESCONOCIDOS | RESULTADO |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0.77 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |
| 1.00 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |
| 2.00 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |
| 3.00 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |
| 5.00 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |
| 10.00 | NO VERIFICADO | SÍ, en la captura | DESCONOCIDA | Valor no aportado | Referencia pública, no tarifa contratada | Cuenta, red, procesamiento, liquidación, retiro | PENDIENTE DE VERIFICACIÓN |

La nueva ejecución completará esa estructura con respuestas GET actuales. No se
comparan los seis precios USD directamente con 0.0830633 USDT ni se supone paridad.

## 1. Qué está documentado y qué sigue desconocido

| Evidencia | Resultado |
| --- | --- |
| Identificador/red publicados | `USDTBSC` / `usdtbsc`: Tether en Binance Smart Chain; no ERC20 ni TRC20. |
| GET disponibles | `currencies`, alternativa `full-currencies`, `merchant/coins`, `min-amount`, `estimate`, con clave API según la documentación. |
| Mínimo | Consultable para `usdtbsc → usdtbsc`, equivalente USD opcional y modalidad fija/variable por separado. Es dinámico. |
| Estimación | `amount=<precio>&currency_from=usd&currency_to=usdtbsc`; precio aproximado, no liquidación neta ni solicitud de pago. |
| Disponibilidad actual/cuenta | Cuenta seleccionada en captura histórica; disponibilidad global desconocida. Sin nueva consulta autenticada de Codex. |
| Liquidación USDT BSC sin conversión | Se consulta el par idéntico; no demuestra cómo está configurada la liquidación de una cuenta real. |
| Neto y desglose de comisiones | **INGRESO NETO NO VERIFICABLE CON CONSULTAS GET.** No se deduce del mínimo ni de `/estimate`. |
| Honduras, catálogo y recargas | No aprobados por este diagnóstico; conservar las condiciones pendientes de la selección de proveedor. |

Fuentes oficiales consultadas:

- [Documentación Postman solicitada](https://documenter.getpostman.com/view/7907941/2s93JusNJt).
  Su página no expuso texto legible al lector web; se contrastaron los parámetros
  con la referencia oficial accesible siguiente, sin ejecutar ejemplos.
- [API y descripción de endpoints](https://nowpayments.zendesk.com/hc/en-us/articles/21345824322717-API-and-endpoint-description).
- [Catálogo oficial de monedas](https://nowpayments.io/supported-coins).
- [Mínimos dinámicos, tasa fija y variable](https://nowpayments.zendesk.com/hc/en-us/articles/27407237685917-Minimum-payment-amount).
- [Guía oficial con límite publicado de 7 RPS para GET estimate](https://nowpayments.zendesk.com/hc/en-us/articles/21395546303389-IPN-and-how-to-setup).
  Se usa solo como fuente documental: la herramienta no genera ni recibe IPN.
- [SDK oficial: campos de mínimo/estimación](https://github.com/NowPaymentsIO/nowpayments-sdk-nodejs).
  No se instala ni ejecuta ese SDK, que también contiene operaciones fuera del alcance.
- [Normalización oficial de monedas detalladas: `code`, `enable`, `network`](https://github.com/NowPaymentsIO/nowpayments-sdk-nodejs/blob/master/src/normalizers.js).
  El diagnóstico exige un booleano explícito; no copia conversiones de tipos permisivas del SDK.
- [Comisiones oficiales, actualizadas el 14-10-2026](https://nowpayments.zendesk.com/hc/en-us/articles/18143125295261-Fees).
- [Tarifas públicas](https://nowpayments.io/pricing).

El mínimo histórico **0.0836125 USDT** es un dato previo comunicado por el
propietario; no se revalidó en esta fase y no se usa como constante del programa.

## 2. Tabla ilustrativa del modo simulado

**Fixtures ficticios, no respuestas reales.** Tabla prevista a partir de los datos
del script; Python no pudo ejecutarse dentro de Codex. El factor sintético 0.998
evita asumir USD=USDT y no representa una tasa de mercado. El mínimo simulado
variable es 0.10000000 USDT BSC y el fijo 0.20000000 USDT BSC.

| Precio USD | Estimación simulada USDT BSC | Mínimo variable simulado | Disponible / habilitada, simulados | Conclusión exclusivamente simulada |
| --- | --- | --- | --- | --- |
| 0.77 | 0.76846 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |
| 1.00 | 0.99800 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |
| 2.00 | 1.99600 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |
| 3.00 | 2.99400 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |
| 5.00 | 4.99000 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |
| 10.00 | 9.98000 | 0.10000000 | Sí / Sí | Supera el mínimo variable; viabilidad real pendiente |

Para los seis precios, la estimación exacta real no fue aportada y no hay una
nueva fotografía del mínimo; se distinguen de los mínimos históricos de la sección 0.
No se ha medido ingreso neto. Al ejecutar, cada snapshot incluye
fecha/hora UTC local de consulta; no se inventa una fecha de respuesta del
proveedor ni un plazo de vigencia.

La comparación usa estimación USDT frente a mínimo USDT, nunca precio USD frente
a cantidad USDT. «Supera» significa estrictamente mayor; igualdad no se presenta
como superior y requiere comprobar la regla operativa del proveedor. La tasa fija
muestra su mínimo separado: no se aplica una estimación variable como cotización
fija. Un fallo de tasa fija no fabrica una cifra ni sustituye su mínimo por el variable.

## 3. Uso local en PowerShell

Desde la raíz de JV Supply, sin tocar `.env` ni iniciar el bot:

```powershell
# Solo fixtures locales, sin leer claves ni realizar conexiones:
& .\.venv\Scripts\python.exe .\scripts\check_nowpayments_small_payments.py
```

Para una consulta real de solo lectura, el propietario debe decidir expresamente
ejecutar el siguiente comando. La única variable necesaria es
**`NOWPAYMENTS_API_KEY`** en el entorno del proceso. No se lee `.env`, no se agrega
ninguna variable a ese archivo y no se pide ni admite la clave como argumento CLI.
Nunca compartirla en chat ni escribirla literalmente en un comando que quede
guardado en el historial.

Si ya está disponible en el entorno local:

```powershell
& .\.venv\Scripts\python.exe .\scripts\check_nowpayments_small_payments.py --live-readonly
```

Si falta, puede suministrarse únicamente en la sesión local sin mostrarla ni
escribir su valor literal en el historial. Este bloque es **opcional y manual**;
ejecuta GET reales y elimina la variable de esa sesión al terminar:

```powershell
$npDiagnosticSecret = Read-Host 'API Key NOWPayments (solo en este equipo)' -AsSecureString
try {
    $env:NOWPAYMENTS_API_KEY = [System.Net.NetworkCredential]::new('', $npDiagnosticSecret).Password
    & .\.venv\Scripts\python.exe .\scripts\check_nowpayments_small_payments.py --live-readonly
}
finally {
    Remove-Item Env:\NOWPAYMENTS_API_KEY -ErrorAction SilentlyContinue
    $npDiagnosticSecret.Dispose()
}
```

No se requiere secret IPN, contraseña de cuenta, JWT ni permisos de retiro. No se
llama a `/auth` para resolver un 401/403. Si no hay clave o permiso, el programa
informa el bloqueo y no intenta obtener credenciales por otro mecanismo.

## 4. Consultas exactas y límites

El origen está fijado a `https://api.nowpayments.io/v1`; no es configurable desde
argumentos. Solo existe envío con verbo GET a estas rutas y parámetros:

| Ruta | Parámetros |
| --- | --- |
| `/currencies` | Ninguno: lista general de disponibilidad. |
| `/full-currencies` | Ninguno: alternativa detallada ante un fallo recuperable de `/currencies`; nunca sustituye la selección de cuenta. |
| `/merchant/coins` | Ninguno: selección de monedas de la cuenta. |
| `/min-amount` | `currency_from=usdtbsc`, `currency_to=usdtbsc`, `fiat_equivalent=usd`, `is_fixed_rate=false`. |
| `/min-amount` | Mismo par/equivalente, `is_fixed_rate=true`. |
| `/estimate` | Seis consultas: cada precio USD exacto, `currency_from=usd`, `currency_to=usdtbsc`. |

Un lote normal tiene **10 lecturas lógicas**, u 11 con la alternativa, sin polling. Entre inicios de
solicitud se espera al menos un segundo; cada lectura admite como máximo un
reintento y todo el lote tiene tope de 22 solicitudes. El límite de 7 RPS publicado
para estimate no garantiza cuotas de cuenta ni de las demás rutas; siempre manda
la respuesta del proveedor. No ejecutar varios diagnósticos simultáneamente.

- 401/403: detener el lote, conservar HTTP exacto y razón fija. No eludirlo con
  otra ruta; un 403 no demuestra por sí solo una clave incorrecta.
- 429: respetar `Retry-After` en segundos o fecha HTTP. Solo reintentar una vez si
  la pausa es de hasta 10 segundos; en otro caso detener e indicar la espera, sin
  relanzar antes de cumplirla. Si no hay un encabezado interpretable, detener con
  pausa conservadora de 60 segundos, no consultar las rutas restantes.
- Timeout/red: un reintento espaciado; si persiste, detener y dejar desconocidos
  los datos no obtenidos. Timeout configurado de 5 segundos por operación HTTP.
- 5xx: un reintento limitado. Solo si `/currencies` sigue fallando y no hay
  Retry-After puede probarse `/full-currencies`, también con límite. Si esta
  alternativa falla con 5xx, detener. Un Retry-After siempre impide eludir la pausa
  mediante otra ruta. En las otras rutas, el 5xx persistente detiene el lote.
- Moneda no disponible o no seleccionada: omitir mínimos/estimaciones restantes.
- Error recuperable 4xx o JSON/esquema inválido de `/currencies`: probar una vez
  la ruta alternativa documentada, manteniendo visible el fallo original.
- JSON/esquema inesperado: desconocido, no equivalerlo a deshabilitado o aprobado.
  `currencies` y `selectedCurrencies` contienen tickers; la ruta detallada admite
  lista raíz o `currencies` con objetos `code` y `enable`. Un `enable` ausente,
  cadena de texto o contradictorio deja desconocido. Una lista parcial no demuestra
  ausencia de moneda. Solo una respuesta coherente establece disponibilidad.

Se rechazan redirecciones, otros destinos/rutas/parámetros y respuestas superiores
a 128 KiB. No se heredan proxies del entorno (`trust_env=False`); un equipo que
necesite proxy corporativo puede obtener fallo de conexión y requerirá evaluación
separada. TLS permanece validado.

Los errores de mínimo o estimación no se transforman en números cero. Si los
datos de moneda/precio devueltos contradicen la consulta, la estimación no se usa.
Los números JSON se analizan directamente con Decimal; se rechazan floats ya
convertidos, no finitos y claves JSON duplicadas. No se imprime JSON crudo,
cabeceras, listas completas de monedas, claves ni información de cuenta.

Cada observación HTTP retiene solo datos saneados en memoria para el resumen;
no se guarda en disco. El cuerpo de un error se examina hasta 4 KiB y se muestra
únicamente su clase y un código de lista cerrada. No se vuelca texto del servidor.
Una lectura fallida del cuerpo no elimina el HTTP conocido ni permite saltarse
Retry-After. No se registra ni se sigue la URL de redirección.

## 5. Interpretación segura

El resultado distingue cuatro comprobaciones diferentes:

1. **Servicio global:** no se consulta `/status`, fuera de la lista autorizada.
   Se informa cuántas consultas devolvieron HTTP 200 con JSON válido, sin declarar
   que todos los servicios de NOWPayments están operativos.
2. **Moneda global:** se obtiene únicamente de `/currencies` o de la alternativa
   detallada. Si ambas fallan, sigue desconocida aunque la cuenta esté habilitada.
3. **Selección de cuenta:** solo `/merchant/coins`, separada de la lista global.
4. **Par consultable:** mínimo de `usdtbsc → usdtbsc` y estimaciones USD hacia
   USDTBSC coherentes. No prueba que crear un pago vaya a aceptarse.

Una lista con USDTBSC presente indica disponibilidad observada en esa lista, no
garantiza que la siguiente creación de pago vaya a aceptarse. Una respuesta
válida de `merchant/coins` acredita selección en esa cuenta, no aprobación de
JV Supply, Honduras, todos sus productos o las recargas de saldo interno.

Los mínimos y estimaciones se obtienen secuencialmente: no son una fotografía
atómica ni cotizaciones reservadas. Pueden cambiar inmediatamente. Cada ejecución
vuelve a obtenerlos; no existe mínimo persistente ni cache comercial.

El par USDTBSC/USDTBSC representa la condición sin conversión que se desea
evaluar. Estas consultas no prueban destino de liquidación, contrato exacto del
token liquidado, fondos netos recibidos, comisiones efectivas, políticas AML ni
atribución de un depósito real a una factura. Nada confirma pagos o propiedad de
un TXID. No se crean direcciones ni se modifica la dirección compartida existente.

**Superar el mínimo es una condición parcial, no una autorización para cobrar.**
Antes de integrar siguen pendientes admisión comercial y territorial, costos
totales/mínimos operativos, asignación inequívoca, evidencias, confirmaciones,
recuperación y autorización de cada efecto contable y comercial.

### Comisiones y conclusión comercial

La documentación pública establece como referencia 1% para mono-moneda variable
y 1.5% para tasa fija; no es la tarifa efectiva confirmada de esta cuenta. El flujo
general documenta red del emisor, procesamiento y liquidación. Custody/retiros
tienen un tratamiento distinto. No se presume descuento por identidad verificada
ni se interpreta KYC como aprobación de la actividad comercial.
[Comisiones y etapas](https://nowpayments.zendesk.com/hc/en-us/articles/18143125295261-Fees),
[modalidades y retiros](https://nowpayments.io/pricing).

El programa muestra esa referencia documental por precio, pero no calcula una
comisión de cuenta ni un neto restando solo 1%. Tampoco consulta endpoints de
payout, ni siquiera GET: están fuera de este diagnóstico. El costo exacto de
red/liquidación/retiro y los ajustes efectivos de cuenta permanecen desconocidos.

**INGRESO NETO NO VERIFICABLE CON CONSULTAS GET.** No se usa `/estimate` como
dinero recibido ni se declara saldo disponible de NOWPayments o JV Supply.

Las tres categorías solicitadas se interpretan así:

- **NO VIABLE SEGÚN DATOS VERIFICADOS:** incompatibilidad técnica explícita en
  esta modalidad/instantánea: moneda global no disponible, no seleccionada en
  cuenta o estimación USDT inferior al mínimo variable USDT. No es una prohibición
  permanente del negocio ni una afirmación sobre la modalidad fija.
- **PENDIENTE DE VERIFICACIÓN:** falta un dato, hay incoherencia, igualdad exacta
  con el mínimo o se supera el mínimo pero faltan costos/admisión/condiciones.
- **VIABLE SEGÚN DATOS VERIFICADOS:** requeriría también validar costos efectivos,
  admisión comercial, liquidación y garantías operativas fuera de estas lecturas.
  El script no tiene un interruptor para forzar esta conclusión ni la devuelve
  por sumar respuestas HTTP 200 o por haber superado el mínimo.

Para **0.77 USD y otras ventas inferiores a 1 USD**, el mínimo variable histórico
no demuestra un impedimento general, pero falta el valor exacto de la estimación
para compararlo y el costo completo para evaluar rentabilidad. La tasa fija tiene
otro mínimo y no debe usarse para descalificar el recorrido variable. El próximo
paso es ejecutar este diagnóstico actualizado y revisar el resumen saneado;
posteriormente confirmar tarifa efectiva, costos de liquidación y aceptación del
negocio con NOWPayments. No es necesario generar un depósito para esta fase.

## 6. Archivos y pruebas

Archivos modificados en esta revisión, sin cambiar módulos del bot:

- `scripts/check_nowpayments_small_payments.py`.
- `tests/test_nowpayments_small_payments.py`.
- `docs/DIAGNOSTICO_PAGOS_PEQUENOS_NOWPAYMENTS.md`.

Se conservan los **30 métodos de prueba anteriores**: seis precios, mínimo inferior/superior/igual,
cambios entre ejecuciones, redes distintas, selección de cuenta, datos incompletos,
precisión Decimal, tasa fija separada, UTC, 401/403/429/5xx, Retry-After corto/largo/
fecha, timeout/conexión, clave ausente/inválida, redirecciones, whitelist GET,
ausencia de cuerpos/POST, JSON inválido/duplicado/no finito/excesivo, secreto en
respuestas/logs, archivos intactos, SQLite prohibido y modo simulado sin red.
Todos los HTTP de pruebas usan `httpx.MockTransport`; no hay movimientos reales.

Se añaden **18 métodos de regresión**: HTTP exacto y resumen saneado, fallback por
404/JSON inválido/5xx sin pausa, no bypass de 401/403/429/Retry-After, esquemas
detallados/lista raíz, banderas ausentes/ambiguas, red distinta, catálogo parcial,
cuenta versus global, falta de costos, comparación de mínimos/monedas y resultados
comerciales conservadores. Dos expectativas anteriores cambian justificadamente:
el 503 de `/currencies` sin pausa puede probar la alternativa; el lote normal
sigue usando cuatro rutas, aunque la whitelist ahora incluya la quinta opcional.
Se conserva la comprobación de GET exclusivo y se añade cobertura de las cinco rutas.

Conteo estático total: **1,383 métodos definidos** (1,365 anteriores + 18 nuevos);
**48 pruebas focalizadas definidas**. Las 1,365 aprobadas corresponden al resultado
previo comunicado por el propietario, no a una ejecución de esta revisión.
Intento real de ejecutar las focalizadas en Codex: el intérprete de `.venv`
devolvió **Acceso denegado antes de cargar unittest**. **0 pruebas ejecutadas y
0 aprobadas en esta fase**. No se insistió ni se ejecutó la suite completa.
La simulación CLI tampoco se ejecutó; la tabla anterior es ilustrativa.

Validación pendiente desde PowerShell:

```powershell
# Pruebas focalizadas, solo mocks:
& .\.venv\Scripts\python.exe -m unittest tests.test_nowpayments_small_payments -q

# Diagnóstico simulado:
& .\.venv\Scripts\python.exe .\scripts\check_nowpayments_small_payments.py

# Suite completa existente:
& .\scripts\Validar-JVSupply.ps1
```

El diagnóstico sale con código 2 si hay fallos o respuestas no evaluables,
incluido un error original de `/currencies` recuperado por la alternativa: los
datos recuperados se muestran con su fuente sin ocultar la degradación. Sale con 0
si terminó sin esos errores. **Código 0 tampoco significa viabilidad comercial**:
puede informar moneda no habilitada o mínimos superiores a ciertos precios.
No crea archivos de salida; una captura manual debe limitarse al resumen saneado,
nunca a variables de entorno, cabeceras o trazas HTTP externas.
