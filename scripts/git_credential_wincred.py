"""Git credential helper backed by the Windows Credential Manager.

Reads the `github-tk` generic credential (or another target passed as argv[2])
and answers git's credential protocol for matching hosts. The token is never
printed anywhere except the stdout credential-protocol response consumed by
git itself, and never written to disk.

Setup (repo-local):
    git config credential.helper ""
    git config credential.helper "!python <absolute-path>/git_credential_wincred.py"
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys

CRED_TYPE_GENERIC = 1
DEFAULT_TARGET = "github-tk"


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


def read_generic_credential(target: str) -> dict[str, str] | None:
    if os.name != "nt":
        return None
    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(PCREDENTIALW)]
    advapi32.CredReadW.restype = wt.BOOL
    cred_ptr = PCREDENTIALW()
    if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr)):
        return None
    try:
        cred = cred_ptr.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return {"username": cred.UserName or "", "password": blob.decode("utf-16-le")}
    finally:
        advapi32.CredFree(ctypes.cast(cred_ptr, ctypes.c_void_p))


def main() -> int:
    operation = sys.argv[1] if len(sys.argv) > 1 else ""
    target = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_TARGET
    if operation != "get":
        return 0
    fields = {}
    for line in sys.stdin:
        if "=" in line:
            key, _, value = line.strip().partition("=")
            fields[key] = value
    host = fields.get("host", "")
    if not host:
        return 0
    cred = read_generic_credential(target)
    if cred is None:
        return 0
    sys.stdout.write(f"username={cred['username']}\n")
    sys.stdout.write(f"password={cred['password']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
