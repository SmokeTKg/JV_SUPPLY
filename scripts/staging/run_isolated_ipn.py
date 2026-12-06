"""Entrada del paquete independiente; ejecutar solo tras preflight Windows."""

import asyncio
from contextlib import suppress
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import socket
import sys


def current_sid():
    if os.name != 'nt':
        raise RuntimeError('windows_identity_required')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    security = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    security.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    token = wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise RuntimeError('token_unavailable')
    text = wintypes.LPWSTR()
    try:
        buffer = ctypes.create_string_buffer(256)
        length = wintypes.DWORD()
        if not security.GetTokenInformation(token, 1, buffer, len(buffer), ctypes.byref(length)):
            raise RuntimeError('token_user_unavailable')
        sid = ctypes.c_void_p.from_buffer(buffer).value
        if not security.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise RuntimeError('token_user_invalid')
        return text.value
    finally:
        if text:
            kernel.LocalFree(ctypes.cast(text, wintypes.HLOCAL))
        kernel.CloseHandle(token)


def main():
    root = Path(__file__).resolve().parent.parent
    policy = json.loads((root / 'policy.json').read_text(encoding='utf-8-sig'))
    sid = current_sid()
    if (not policy.get('CoverageConfirmedByOwner') or sid != policy.get('ExpectedSid')
            or sid == policy.get('CommercialOwnerSid') or not policy.get('CommercialRoot')):
        raise RuntimeError('isolated_identity_required')
    commercial = Path(policy['CommercialRoot']).resolve()
    if root.is_relative_to(commercial):
        raise RuntimeError('commercial_bundle_forbidden')
    # Negative network check in the ACTUAL Python child. Timeout/refusal != proof.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        try:
            probe.connect(('203.0.113.1', 443))  # Reserved TEST-NET; never an API.
        except OSError as error:
            if getattr(error, 'winerror', None) != 10013:
                raise RuntimeError('explicit_os_network_denial_not_verified') from None
        else:
            raise RuntimeError('outbound_connection_not_blocked')
    sys.path.insert(0, str(root / 'app'))
    from jv_supply.ipn_staging_hardened import HardenedStaging
    from jv_supply.ipn_local_staging import SafeStagingLog, fixture_payload
    import uvicorn
    logging.getLogger().handlers[:] = [SafeStagingLog()]
    logging.getLogger().setLevel(logging.WARNING)
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    control = root / 'run' / 'current-session.json'
    created = False
    try:
        with HardenedStaging() as runtime:
            descriptor = os.open(control, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                json.dump({'secret': runtime.secret, 'payload': fixture_payload()}, output, sort_keys=True)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind(('127.0.0.1', 8766))
                listener.listen(8)
                listener.setblocking(False)
                config = uvicorn.Config(runtime.app, host='127.0.0.1', port=8766, workers=1,
                    loop='asyncio', http='h11', ws='none', lifespan='on', access_log=False,
                    proxy_headers=False, log_config=None, log_level='warning',
                    limit_concurrency=4, timeout_keep_alive=3, timeout_graceful_shutdown=5)
                server = uvicorn.Server(config)

                async def serve():
                    async def expire():
                        await asyncio.sleep(runtime.limits.session_seconds)
                        server.should_exit = True
                    deadline = asyncio.create_task(expire())
                    try:
                        await server.serve(sockets=[listener])
                    finally:
                        deadline.cancel()
                        with suppress(asyncio.CancelledError):
                            await deadline
                print('ISOLATED STAGING: loopback 8766; 15-minute maximum; no tunnel.', flush=True)
                asyncio.run(serve())
    finally:
        if created:
            control.unlink(missing_ok=True)  # Only the control file created by this invocation.
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except Exception:
        print('ISOLATED STAGING: refused or unavailable. No sensitive traceback.')
        raise SystemExit(2)
