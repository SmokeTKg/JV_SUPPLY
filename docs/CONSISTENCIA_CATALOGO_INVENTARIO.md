# Consistencia entre catálogo e inventario histórico

Auditoría de solo lectura posterior a las 1267 pruebas aprobadas por el propietario.
Se usaron `readOnly:true`, `query_only=ON` y una transacción SQLite de lectura;
no se inicializó ni migró la base comercial y no se consultaron APIs reales.
Los IDs completos se compararon en memoria sin publicar nombres, destinatarios,
ámbitos de cuenta, credenciales ni detalles de productos.

## Fotografía observada

| Contador | Canboso | Bite Store |
| --- | ---: | ---: |
| Registrados en restock_inventory | 145 | 177 |
| IDs de última fotografía guardada | 122 | 169 |
| Presentes en ambos | 122 | 169 |
| Históricos ausentes de la fotografía | 23 | 8 |
| Nuevos en fotografía sin inventario local | 0 | 0 |
| IDs duplicados en fotografía | 0 | 0 |
| Diferencias de stock entre IDs comunes | 0 | 0 |
| Disponibilidad incompatible con stock conocido | 0 | 0 |
| Stock positivo disponible | 107 | 121 |
| Stock cero confirmado en fotografía | 11 | 48 |
| Stock desconocido | 4 | 0 |

Las dos fotografías coincidían en fecha con `restock_sync.last_success`, sin
errores registrados. El análisis se realizó el 3 de noviembre de 2026; los números
son una fotografía temporal, no totales fijos de productos del proveedor.

**Causa exacta de las diferencias contables:** `restock_inventory` conserva la
unión histórica de IDs observados por proveedor y ámbito, mientras que
`provider_catalog_cache` representa la última lectura aceptada. Las 23 y 8 filas
faltantes están efectivamente ausentes de esa lectura, no son IDs perdidos del
catálogo actual. Este contador no es el número de filas de la tabla comercial
`products`, ni el número de ofertas actualmente disponibles.

De los 23 ausentes de Canboso, 16 tenían último stock conocido cero y 7 positivo.
De los 8 de Bite Store, 2 tenían cero y 6 positivo. **Son cantidades históricas**:
no prueban disponibilidad ni agotamiento actual. No se puede determinar con las
filas guardadas si cada ausencia corresponde a retirada, ocultación, filtros del
proveedor, cambios de permisos, variantes o un registro omitido. No se inventa
esa explicación ni se marca ningún producto como eliminado.

Los IDs se comparan exactamente como cadenas originales, sin mezclar proveedores
ni ámbitos. No se unifican por nombre ni se altera mayúsculas/minúsculas para
evitar colisiones entre identificadores o variantes diferentes.

## Cobertura y políticas existentes

- Canboso usa su endpoint Buyer de productos, sin filtros de búsqueda/categoría
  en la petición existente. Valida el sobre `success/products`, pero omite
  registros inválidos o duplicados con una advertencia. La lectura persistida no
  conserva el número original de filas ni metadatos de totalidad. **No se demuestra
  cobertura completa** de Canboso con esta evidencia.
- Bite Store usa `/v1/products`, valida count/page/perPage/total, recorre las
  páginas, comprueba consistencia entre ellas, IDs únicos, cantidad final y ventana
  de escaneo. Una página fallida o incompleta invalida toda la lectura. Esto da
  evidencia en el código de que la lectura aceptada debe superar la validación de
  paginación. La caché no conserva las páginas y totales originales, por lo que
  esta auditoría no repite una verificación independiente de la respuesta cruda ni
  afirma que incluya productos que el proveedor oculta por su política comercial.
- Una ausencia no borra inventario ni lo convierte en cero. La presentación usa
  la fotografía actual; una ficha histórica de respaldo conserva `market_current=False`
  y no habilita cantidades de compra como si su stock estuviera confirmado.
- Un stock desconocido conserva el último valor conocido en inventario, pero la
  fotografía guarda la incertidumbre y no lo anuncia como disponible o agotado.
- Las transiciones válidas detectan nuevos IDs e incrementos de stock; las bajadas
  no generan reposición. Reaparecer con la misma cantidad histórica no crea un
  aumento ficticio. Sin un incremento observado, no se inventa una reposición.
- Se conservan las condiciones contra escrituras antiguas de caché, tokens de
  consultas reemplazadas, snapshots antiguos al procesar eventos y reservas antes
  de enviar. No se modifican precios, margen, eventos ni deduplicación.

## Ajuste limitado del diagnóstico

No se encontró una pérdida de IDs actuales ni diferencias de stock conocido.
Se mantiene la lógica comercial. Solo se añaden contadores de lectura y etiquetas
administrativas que distinguen registrados localmente, fotografía guardada,
históricos/ausentes, disponibles, agotados y desconocidos. Una fotografía vieja o
un fallo posterior se indica como sin verificar/desactualizada. Las cantidades
que muestra esa foto no se presentan como una confirmación actual si está vencida.

La cobertura API figura como **no registrada** cuando faltan metadatos suficientes;
una caché inválida figura como no verificada. Consulta exitosa, integridad de
paginación y cobertura total comercial son conceptos distintos. Se mantiene el
contador separado de productos de la última consulta del monitor, que es una
métrica del proceso. Los nuevos contadores se calculan al solicitar el diagnóstico,
sin nuevas consultas a proveedores ni mensajes periódicos.

## Pruebas, límites y entrega

Se conservan las 1267 pruebas y se añaden cuatro pruebas con mocks y SQLite temporal:
contadores históricos/actuales para ambos proveedores y reaparición sin eventos
artificiales; stock desconocido sin convertirlo en cero; fotografía caducada o con
error posterior; ausencia/corrupción de caché sin inventar contadores cero.
Las pruebas anteriores ya cubren paginación incompleta, aumentos/bajadas, errores
de API, IDs coincidentes entre proveedores y escrituras fuera de orden.

**Total estático: 1271 métodos definidos.** El primer intento focalizado devolvió
«Acceso denegado» antes de arrancar Python: **0 pruebas Python ejecutadas**.
No se insistió. Pasó solo el control léxico auxiliar de tres archivos; no sustituye
compilación ni unittest. Pendiente en PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_inventory_reliability tests.test_multiprovider tests.test_bite_store tests.test_canboso tests.test_restock_diagnostics tests.test_public_catalog_ui -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Archivos modificados: `jv_supply/restock_store.py`, `jv_supply/restock.py`,
`tests/test_inventory_reliability.py`. Se añade este informe. No se modifica
el esquema, `.env`, catálogo comercial, precios, Mi Cuenta ni módulos financieros.
Las cuatro incertidumbres históricas permanecen en la base (1 Canboso, 3 Bite Store).
No se envían mensajes ni se detiene o reinicia el bot. Quedan pendientes las pruebas
Python y obtener evidencia del proveedor para explicar cada retirada u omisión;
la instancia encendida no carga automáticamente los cambios de diagnóstico.
