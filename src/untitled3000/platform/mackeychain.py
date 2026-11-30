"""The macOS Keychain (Security.framework) for plugin secrets — see ``platform/secrets.py``.

One *generic password* per key (``kSecClassGenericPassword``): service ``untitled3000``,
account ``plugin/<plugin>/<key>``, label ``Untitled 3000 plugin <plugin>: <key>`` (what
*Keychain Access* shows), the value as UTF-8 ``kSecValueData``. Stored in the default
(login) keychain; macOS may ask the user to unlock it or to allow the editor to use an item
(an item belongs to the program that created it — after an update of an unsigned build
macOS asks again).

Plain C functions through ctypes with exact prototypes (``argtypes`` / ``restype``: on arm64
a wrong prototype silently passes garbage — the same reason ``platform/webview.py`` calls
``objc_msgSend`` through typed prototypes). No ``security`` command line tool: it would put
the secret into a process's arguments.

Memory: every ``CF…Create`` / ``Sec…Copy`` result is ours and released with ``CFRelease``
(:class:`_Refs`); ``CFDictionaryCreate`` with ``kCFTypeDictionary*CallBacks`` retains its
keys and values, so they are released with it. The Security constants (``kSecClass`` …)
and ``kCFBooleanTrue`` are global ``CFStringRef`` / ``CFBooleanRef`` variables, read with
``c_void_p.in_dll``; the two callback tables are structs whose *address* is passed.
"""

from __future__ import annotations

import ctypes
from functools import cache

from untitled3000.core.secrets_naming import SecretName, SecretNameError, value_bytes
from untitled3000.platform.secrets import SecretStoreError

CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
SECURITY_PATH = "/System/Library/Frameworks/Security.framework/Security"

kCFStringEncodingUTF8 = 0x08000100
errSecSuccess = 0
errSecUserCanceled = -128
errSecAuthFailed = -25293
errSecDuplicateItem = -25299
errSecItemNotFound = -25300
errSecInteractionNotAllowed = -25308

_KNOWN = {
    errSecUserCanceled: "the user cancelled",
    errSecAuthFailed: "the keychain could not be unlocked",
    errSecInteractionNotAllowed: "the keychain is locked and cannot ask the user now",
}

vp = ctypes.c_void_p
CFIndex = ctypes.c_long  # signed long
OSStatus = ctypes.c_int32
Boolean = ctypes.c_ubyte


class _Api:
    """The loaded frameworks with typed functions and the constants we use."""

    def __init__(self) -> None:
        cf = ctypes.CDLL(CF_PATH)
        sec = ctypes.CDLL(SECURITY_PATH)
        cf.CFRelease.argtypes = [vp]
        cf.CFRelease.restype = None
        cf.CFStringCreateWithBytes.argtypes = [
            vp,
            ctypes.c_char_p,
            CFIndex,
            ctypes.c_uint32,
            Boolean,
        ]
        cf.CFStringCreateWithBytes.restype = vp
        cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, CFIndex, ctypes.c_uint32]
        cf.CFStringGetCString.restype = Boolean
        cf.CFDataCreate.argtypes = [vp, ctypes.c_char_p, CFIndex]
        cf.CFDataCreate.restype = vp
        cf.CFDataGetLength.argtypes = [vp]
        cf.CFDataGetLength.restype = CFIndex
        cf.CFDataGetBytePtr.argtypes = [vp]
        cf.CFDataGetBytePtr.restype = vp
        cf.CFGetTypeID.argtypes = [vp]
        cf.CFGetTypeID.restype = ctypes.c_ulong
        cf.CFDataGetTypeID.argtypes = []
        cf.CFDataGetTypeID.restype = ctypes.c_ulong
        cf.CFDictionaryCreate.argtypes = [
            vp,  # allocator (NULL: default)
            ctypes.POINTER(vp),  # const void **keys
            ctypes.POINTER(vp),  # const void **values
            CFIndex,  # numValues
            vp,  # const CFDictionaryKeyCallBacks *
            vp,  # const CFDictionaryValueCallBacks *
        ]
        cf.CFDictionaryCreate.restype = vp
        sec.SecItemCopyMatching.argtypes = [vp, ctypes.POINTER(vp)]
        sec.SecItemCopyMatching.restype = OSStatus
        sec.SecItemAdd.argtypes = [vp, ctypes.POINTER(vp)]
        sec.SecItemAdd.restype = OSStatus
        sec.SecItemUpdate.argtypes = [vp, vp]
        sec.SecItemUpdate.restype = OSStatus
        sec.SecItemDelete.argtypes = [vp]
        sec.SecItemDelete.restype = OSStatus
        sec.SecCopyErrorMessageString.argtypes = [OSStatus, vp]
        sec.SecCopyErrorMessageString.restype = vp
        self.cf = cf
        self.sec = sec
        self.key_callbacks = ctypes.addressof(
            ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        )
        self.value_callbacks = ctypes.addressof(
            ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        )
        self.true = vp.in_dll(cf, "kCFBooleanTrue").value

        def const(name: str) -> int:
            value = vp.in_dll(sec, name).value
            if not value:
                raise OSError(f"Security.framework has no {name}")
            return value

        self.kSecClass = const("kSecClass")
        self.kSecClassGenericPassword = const("kSecClassGenericPassword")
        self.kSecAttrService = const("kSecAttrService")
        self.kSecAttrAccount = const("kSecAttrAccount")
        self.kSecAttrLabel = const("kSecAttrLabel")
        self.kSecValueData = const("kSecValueData")
        self.kSecReturnData = const("kSecReturnData")
        self.kSecMatchLimit = const("kSecMatchLimit")
        self.kSecMatchLimitOne = const("kSecMatchLimitOne")


@cache
def _api() -> _Api:
    return _Api()


class _Refs:
    """Collects CF objects we own; ``with _Refs(api) as refs:`` releases them all."""

    def __init__(self, api: _Api) -> None:
        self.api = api
        self.owned: list[int] = []

    def __enter__(self) -> _Refs:
        return self

    def __exit__(self, *exc: object) -> None:
        for ref in reversed(self.owned):
            self.api.cf.CFRelease(ref)
        self.owned.clear()

    def own(self, ref: int | None) -> int:
        if not ref:
            raise SecretStoreError("CoreFoundation could not create an object")
        self.owned.append(ref)
        return ref

    def string(self, text: str) -> int:
        data = text.encode("utf-8")
        cf = self.api.cf
        return self.own(cf.CFStringCreateWithBytes(None, data, len(data), kCFStringEncodingUTF8, 0))

    def data(self, data: bytes) -> int:
        return self.own(self.api.cf.CFDataCreate(None, data, len(data)))

    def dictionary(self, pairs: list[tuple[int, int]]) -> int:
        n = len(pairs)
        keys = (vp * n)(*(k for k, _ in pairs))
        values = (vp * n)(*(v for _, v in pairs))
        api = self.api
        return self.own(
            api.cf.CFDictionaryCreate(None, keys, values, n, api.key_callbacks, api.value_callbacks)
        )


def _message(api: _Api, status: int) -> str:
    if status in _KNOWN:
        return _KNOWN[status]
    ref = api.sec.SecCopyErrorMessageString(status, None)
    if not ref:
        return "unknown error"
    try:
        buf = ctypes.create_string_buffer(512)
        if api.cf.CFStringGetCString(ref, buf, len(buf), kCFStringEncodingUTF8):
            return buf.value.decode("utf-8", "replace")
        return "unknown error"
    finally:
        api.cf.CFRelease(ref)


def _failure(api: _Api, what: str, name: SecretName, status: int) -> SecretStoreError:
    return SecretStoreError(
        f"the Keychain could not {what} {name.account!r}: {_message(api, status)} "
        f"(OSStatus {status})"
    )


class Keychain:
    display_name = "macOS Keychain"

    def probe(self) -> str | None:
        try:
            _api()
        except (OSError, ValueError, AttributeError) as e:
            return f"Security.framework cannot be loaded ({e})"
        return None

    def _query(self, api: _Api, refs: _Refs, name: SecretName) -> list[tuple[int, int]]:
        return [
            (api.kSecClass, api.kSecClassGenericPassword),
            (api.kSecAttrService, refs.string(name.service)),
            (api.kSecAttrAccount, refs.string(name.account)),
        ]

    def get(self, name: SecretName) -> str | None:
        api = _api()
        with _Refs(api) as refs:
            query = self._query(api, refs, name)
            query += [(api.kSecReturnData, api.true), (api.kSecMatchLimit, api.kSecMatchLimitOne)]
            result = vp()
            status = api.sec.SecItemCopyMatching(refs.dictionary(query), ctypes.byref(result))
            if status == errSecItemNotFound:
                return None
            if status != errSecSuccess:
                raise _failure(api, "read", name, status)
            data_ref = refs.own(result.value)
            if api.cf.CFGetTypeID(data_ref) != api.cf.CFDataGetTypeID():
                raise SecretStoreError(f"the Keychain item {name.account!r} holds no data")
            size = api.cf.CFDataGetLength(data_ref)
            ptr = api.cf.CFDataGetBytePtr(data_ref)
            data = ctypes.string_at(ptr, size) if ptr and size > 0 else b""
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretStoreError(f"{name.account!r} does not hold UTF-8 text") from None

    def set(self, name: SecretName, value: str) -> None:
        api = _api()
        try:
            blob = value_bytes(value)
        except SecretNameError as e:
            raise SecretStoreError(str(e)) from None
        with _Refs(api) as refs:
            query = self._query(api, refs, name)
            data = refs.data(blob)
            label = refs.string(name.label)
            update = refs.dictionary([(api.kSecValueData, data), (api.kSecAttrLabel, label)])
            status = api.sec.SecItemUpdate(refs.dictionary(query), update)
            if status == errSecItemNotFound:
                attrs = [*query, (api.kSecValueData, data), (api.kSecAttrLabel, label)]
                status = api.sec.SecItemAdd(refs.dictionary(attrs), None)
            if status != errSecSuccess:
                raise _failure(api, "save", name, status)

    def delete(self, name: SecretName) -> bool:
        api = _api()
        with _Refs(api) as refs:
            status = api.sec.SecItemDelete(refs.dictionary(self._query(api, refs, name)))
        if status == errSecItemNotFound:
            return False
        if status != errSecSuccess:
            raise _failure(api, "delete", name, status)
        return True

    def __repr__(self) -> str:
        return "<Keychain>"
