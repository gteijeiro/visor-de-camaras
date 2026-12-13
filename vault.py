"""User secrets. Generic passwords in the macOS login keychain, RAM elsewhere."""

import ctypes as C
import sys
import threading

SERVICE = b"org.visorlocal.desktop"
_memory = {}
_lock = threading.RLock()
PERSISTENT = sys.platform == "darwin"

if PERSISTENT:
    sec = C.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    ptr, u32, string = C.c_void_p, C.c_uint32, C.c_char_p
    sec.SecKeychainFindGenericPassword.argtypes = [
        ptr,
        u32,
        string,
        u32,
        string,
        C.POINTER(u32),
        C.POINTER(ptr),
        C.POINTER(ptr),
    ]
    sec.SecKeychainAddGenericPassword.argtypes = [ptr, u32, string, u32, string, u32, string, ptr]
    sec.SecKeychainItemModifyAttributesAndData.argtypes = [ptr, ptr, u32, string]
    sec.SecKeychainItemFreeContent.argtypes = [ptr, ptr]
    sec.SecKeychainItemDelete.argtypes = [ptr]
    core.CFRelease.argtypes = [ptr]


def _check(code):
    if code:
        raise RuntimeError(f"El Llavero de macOS no permitió la operación ({code}).")


def get_secret(key: str) -> str:
    with _lock:
        if not PERSISTENT:
            return _memory.get(key, "")
        k = key.encode()
        length, data = u32(), ptr()
        rc = sec.SecKeychainFindGenericPassword(
            None, len(SERVICE), SERVICE, len(k), k, C.byref(length), C.byref(data), None
        )
        if rc == -25300:
            return ""
        _check(rc)
        try:
            return C.string_at(data, length.value).decode()
        finally:
            sec.SecKeychainItemFreeContent(None, data)


def set_secret(key: str, value: str):
    with _lock:
        if not PERSISTENT:
            if value:
                _memory[key] = value
            else:
                _memory.pop(key, None)
            return
        k, v = key.encode(), value.encode()
        item = ptr()
        rc = sec.SecKeychainFindGenericPassword(
            None, len(SERVICE), SERVICE, len(k), k, None, None, C.byref(item)
        )
        if rc == -25300:
            if v:
                _check(
                    sec.SecKeychainAddGenericPassword(
                        None, len(SERVICE), SERVICE, len(k), k, len(v), v, None
                    )
                )
            return
        _check(rc)
        try:
            _check(
                sec.SecKeychainItemModifyAttributesAndData(item, None, len(v), v)
                if v
                else sec.SecKeychainItemDelete(item)
            )
        finally:
            core.CFRelease(item)


def delete_secret(key):
    set_secret(key, "")


def has_secret(key: str) -> bool:
    """Query existence without copying a password or OAuth grant into Python."""
    with _lock:
        if not PERSISTENT:
            return key in _memory
        k = key.encode()
        rc = sec.SecKeychainFindGenericPassword(
            None, len(SERVICE), SERVICE, len(k), k, None, None, None
        )
        if rc == -25300:
            return False
        _check(rc)
        return True
