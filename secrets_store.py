"""Lưu API key Pancake ngoài file: Windows Credential Manager hoặc Keychain trên Mac."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes

TARGET = "InboxManager:pancake-api-key"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_advapi = None


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FileTime),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class SecretStoreError(RuntimeError):
    """Máy không nhận khóa bí mật."""


def _windows_api():
    global _advapi
    if _advapi is not None:
        return _advapi
    library = ctypes.WinDLL("advapi32")
    library.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
    library.CredWriteW.restype = wintypes.BOOL
    library.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_Credential)),
    ]
    library.CredReadW.restype = wintypes.BOOL
    library.CredFree.argtypes = [ctypes.c_void_p]
    library.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    library.CredDeleteW.restype = wintypes.BOOL
    _advapi = library
    return library


def _keychain(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["security", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def save_pancake_key(api_key: str, target: str = TARGET) -> None:
    if sys.platform == "darwin":
        result = _keychain(
            "add-generic-password",
            "-U",
            "-s",
            target,
            "-a",
            "pancake",
            "-w",
            api_key,
        )
        if result.returncode != 0:
            raise SecretStoreError("Không lưu được API key vào Keychain của macOS.")
        return
    blob = api_key.encode("utf-16-le")
    buffer = ctypes.create_string_buffer(blob)
    cred = _Credential()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = "pancake"
    cred.Comment = "Inbox Manager Pancake API key"
    if not _windows_api().CredWriteW(ctypes.byref(cred), 0):
        raise SecretStoreError("Không lưu được API key vào Windows Credential Manager.")


def load_pancake_key(target: str = TARGET) -> str:
    if sys.platform == "darwin":
        result = _keychain("find-generic-password", "-s", target, "-a", "pancake", "-w")
        if result.returncode != 0:
            return ""
        return result.stdout.strip()
    pointer = ctypes.POINTER(_Credential)()
    api = _windows_api()
    if not api.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        return ""
    try:
        cred = pointer.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return ""
        raw = ctypes.string_at(cred.CredentialBlob, size)
        return raw.decode("utf-16-le")
    finally:
        api.CredFree(pointer)


def delete_pancake_key(target: str = TARGET) -> None:
    if sys.platform == "darwin":
        _keychain("delete-generic-password", "-s", target, "-a", "pancake")
        return
    _windows_api().CredDeleteW(target, _CRED_TYPE_GENERIC, 0)
