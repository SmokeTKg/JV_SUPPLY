# QR USDT BEP20 del propietario

Colocar aquí la imagen original, por ejemplo `bep20_qr.png`. No se ha creado ni
copiado una imagen QR de reemplazo. La ruta solo es un ejemplo de ubicación.

La variable opcional es `BEP20_QR_IMAGE_PATH`; `.env.example` la deja vacía.
Las rutas relativas se resuelven desde la raíz del proyecto. `.env` no se modifica
automáticamente. El QR se compara con `BEP20_RECEIVE_ADDRESS` y con el destino
persistido para la solicitud. No se publica si alguno difiere.

Para decodificar localmente, instalar el extra opcional cuando el entorno lo permita:

```powershell
.\.venv\Scripts\python.exe -m pip install ".[bep20-qr]"
```

No es necesario reiniciar ni detener el bot durante esta preparación. El proceso
que ya está abierto no incorpora cambios de código automáticamente.

Se admiten PNG/JPEG con un solo QR que codifique una dirección EVM simple,
`ethereum:direccion@56` o una solicitud ERC-681 al contrato USDT BSC con solo
`address` como parámetro de transfer. Se rechazan otras redes, destinos distintos,
varios códigos, enlaces externos y solicitudes con importes o gas incorporados.
Una dirección simple no codifica una red: el comprador debe comprobar BSC BEP20.

La imagen no demuestra control del destino ni propiedad de un depósito. Todo
permanece DEMO y sin cobros, créditos, compras ni entregas reales. Sin cotización
USDT persistida se indica que el importe está pendiente; no se convierte USD a
USDT de forma implícita.
