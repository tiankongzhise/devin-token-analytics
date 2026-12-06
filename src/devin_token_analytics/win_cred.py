"""Read generic credentials from the Windows Credential Manager.

Only reading is implemented here: provisioning/store operations are one-time
setup actions performed outside normal application flow. Secrets are returned
to the caller in memory only and must never be logged or persisted by callers.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os

CRED_TYPE_GENERIC = 1
ERROR_NOT_FOUND = 1168


class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", wt.FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


PCREDENTIALW = ctypes.POINTER(CREDENTIALW)


def _advapi32():
    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(PCREDENTIALW)]
    advapi32.CredReadW.restype = wt.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    return advapi32


def read_generic_credential(target: str) -> dict[str, str] | None:
    """Return {"username": ..., "password": ...} for a generic credential target.

    Returns None when the target does not exist. Raises RuntimeError on
    non-Windows platforms or unexpected Win32 errors. The error messages never
    include the credential blob.
    """
    if os.name != "nt":
        raise RuntimeError("Windows Credential Manager is only available on Windows")
    advapi32 = _advapi32()
    cred_ptr = PCREDENTIALW()
    ok = advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr))
    if not ok:
        err = ctypes.GetLastError()
        if err == ERROR_NOT_FOUND:
            return None
        raise RuntimeError(f"CredReadW failed for target (win32 error {err})")
    try:
        cred = cred_ptr.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return {
            "username": cred.UserName or "",
            "password": blob.decode("utf-16-le"),
        }
    finally:
        advapi32.CredFree(ctypes.cast(cred_ptr, ctypes.c_void_p))
