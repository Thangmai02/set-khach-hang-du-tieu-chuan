"""Lưu API key Pancake trong Windows Credential Manager. Không ghi ra file."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

TARGET = "InboxManager:pancake-api-key"
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2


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


_advapi = ctypes.WinDLL("advapi32")
_advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
_advapi.CredWriteW.restype = wintypes.BOOL
_advapi.CredReadW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(ctypes.POINTER(_Credential)),
]
_advapi.CredReadW.restype = wintypes.BOOL
_advapi.CredFree.argtypes = [ctypes.c_void_p]
_advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_advapi.CredDeleteW.restype = wintypes.BOOL


class SecretStoreError(RuntimeError):
    """Windows không nhận khóa bí mật."""


def save_pancake_key(api_key: str, target: str = TARGET) -> None:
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
    if not _advapi.CredWriteW(ctypes.byref(cred), 0):
        raise SecretStoreError("Không lưu được API key vào Windows Credential Manager.")


def load_pancake_key(target: str = TARGET) -> str:
    pointer = ctypes.POINTER(_Credential)()
    if not _advapi.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        return ""
    try:
        cred = pointer.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return ""
        raw = ctypes.string_at(cred.CredentialBlob, size)
        return raw.decode("utf-16-le")
    finally:
        _advapi.CredFree(pointer)


def delete_pancake_key(target: str = TARGET) -> None:
    _advapi.CredDeleteW(target, _CRED_TYPE_GENERIC, 0)
