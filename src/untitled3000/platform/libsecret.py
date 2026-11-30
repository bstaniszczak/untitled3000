"""The Secret Service through libsecret (Linux) for plugin secrets — see
``platform/secrets.py``.

One item per key in the **default collection** (normally the login keyring of GNOME
Keyring or KWallet), schema ``org.untitled3000.Secret`` with the string attributes
``plugin`` and ``key``, the label ``Untitled 3000 plugin <plugin>: <key>`` (what *Seahorse*
/ *Passwords and Keys* shows), the value as a UTF-8 C string.

We call the non-variadic ``…v_sync`` functions (``secret_password_storev_sync``,
``secret_password_lookupv_sync``, ``secret_password_clearv_sync``) with the attributes in a
``GHashTable`` of C strings: ctypes cannot describe C varargs portably. Memory: the
attribute strings are Python buffers kept alive for the call and the table only borrows
them (``g_hash_table_new`` without destroy functions; ``g_hash_table_unref`` afterwards); a
looked-up password is copied, then freed with ``secret_password_free`` (which also wipes
it); a ``GError`` is read, then freed with ``g_error_free``.

*Unavailable* when ``libsecret-1.so.0`` (package ``libsecret-1-0``) is missing, or when
no Secret Service answers on the session D-Bus (headless sessions, WSLg, a desktop without
a keyring daemon) — :meth:`LibSecret.probe` looks up a key that does not exist to find out.
The calls may show the keyring's unlock prompt.
"""

from __future__ import annotations

import ctypes
from functools import cache

from untitled3000.core.secrets_naming import (
    ATTRIBUTES,
    SCHEMA,
    SecretName,
    SecretNameError,
    value_bytes,
)
from untitled3000.platform.secrets import SecretStoreError

LIBSECRET = "libsecret-1.so.0"
LIBGLIB = "libglib-2.0.so.0"
SECRET_SCHEMA_NONE = 0
SECRET_SCHEMA_ATTRIBUTE_STRING = 0
SECRET_COLLECTION_DEFAULT = b"default"

vp = ctypes.c_void_p


class SecretSchemaAttribute(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("type", ctypes.c_int)]


class SecretSchema(ctypes.Structure):
    """``secret-schema.h`` ``SecretSchema``: 32 attribute slots (a NULL name ends the
    list), then private fields we leave zero."""

    _fields_ = [
        ("name", ctypes.c_char_p),
        ("flags", ctypes.c_int),
        ("attributes", SecretSchemaAttribute * 32),
        ("reserved", ctypes.c_int),
        ("reserved1", vp),
        ("reserved2", vp),
        ("reserved3", vp),
        ("reserved4", vp),
        ("reserved5", vp),
        ("reserved6", vp),
        ("reserved7", vp),
    ]


class GError(ctypes.Structure):
    _fields_ = [("domain", ctypes.c_uint32), ("code", ctypes.c_int), ("message", ctypes.c_char_p)]


class _Api:
    def __init__(self) -> None:
        lib = ctypes.CDLL(LIBSECRET)
        glib = ctypes.CDLL(LIBGLIB)
        err = ctypes.POINTER(ctypes.POINTER(GError))
        schema = ctypes.POINTER(SecretSchema)
        lib.secret_password_storev_sync.argtypes = [
            schema,
            vp,  # GHashTable *attributes
            ctypes.c_char_p,  # collection
            ctypes.c_char_p,  # label
            ctypes.c_char_p,  # password
            vp,  # GCancellable *
            err,
        ]
        lib.secret_password_storev_sync.restype = ctypes.c_int  # gboolean
        lib.secret_password_lookupv_sync.argtypes = [schema, vp, vp, err]
        lib.secret_password_lookupv_sync.restype = vp  # gchar * (ours: secret_password_free)
        lib.secret_password_clearv_sync.argtypes = [schema, vp, vp, err]
        lib.secret_password_clearv_sync.restype = ctypes.c_int
        lib.secret_password_free.argtypes = [vp]
        lib.secret_password_free.restype = None
        glib.g_hash_table_new.argtypes = [vp, vp]
        glib.g_hash_table_new.restype = vp
        glib.g_hash_table_insert.argtypes = [vp, vp, vp]
        glib.g_hash_table_insert.restype = ctypes.c_int
        glib.g_hash_table_unref.argtypes = [vp]
        glib.g_hash_table_unref.restype = None
        glib.g_error_free.argtypes = [ctypes.POINTER(GError)]
        glib.g_error_free.restype = None
        self.lib = lib
        self.glib = glib
        self.str_hash = ctypes.cast(glib.g_str_hash, vp).value
        self.str_equal = ctypes.cast(glib.g_str_equal, vp).value
        self.schema = SecretSchema()
        self.schema.name = SCHEMA.encode()
        self.schema.flags = SECRET_SCHEMA_NONE
        for i, attr in enumerate(ATTRIBUTES):
            self.schema.attributes[i].name = attr.encode()
            self.schema.attributes[i].type = SECRET_SCHEMA_ATTRIBUTE_STRING


@cache
def _api() -> _Api:
    return _Api()


class _Call:
    """The attribute table and the GError slot of one call."""

    def __init__(self, api: _Api, attributes: dict[str, str]) -> None:
        self.api = api
        self.error = ctypes.POINTER(GError)()
        self._strings = [
            ctypes.create_string_buffer(s.encode()) for kv in attributes.items() for s in kv
        ]
        self.table = api.glib.g_hash_table_new(api.str_hash, api.str_equal)
        if not self.table:
            raise SecretStoreError("GLib could not create a hash table")
        for i in range(0, len(self._strings), 2):
            api.glib.g_hash_table_insert(
                self.table,
                ctypes.addressof(self._strings[i]),
                ctypes.addressof(self._strings[i + 1]),
            )

    def __enter__(self) -> _Call:
        return self

    def __exit__(self, *exc: object) -> None:
        self.api.glib.g_hash_table_unref(self.table)
        if self.error:
            self.api.glib.g_error_free(self.error)
            self.error = ctypes.POINTER(GError)()

    def failed(self) -> str | None:
        """The GError's message (None: no error)."""
        if not self.error:
            return None
        raw = self.error.contents.message
        return raw.decode("utf-8", "replace") if raw else f"error {self.error.contents.code}"


class LibSecret:
    display_name = "the Secret Service (libsecret)"

    def probe(self) -> str | None:
        try:
            api = _api()
        except (OSError, AttributeError) as e:
            return f"libsecret is not installed ({e})"
        with _Call(api, {"plugin": "u3k_probe", "key": "probe"}) as call:
            found = api.lib.secret_password_lookupv_sync(
                ctypes.byref(api.schema), call.table, None, ctypes.byref(call.error)
            )
            if found:
                api.lib.secret_password_free(found)
            message = call.failed()
        return None if message is None else f"no Secret Service ({message})"

    def get(self, name: SecretName) -> str | None:
        api = _api()
        with _Call(api, name.attributes) as call:
            found = api.lib.secret_password_lookupv_sync(
                ctypes.byref(api.schema), call.table, None, ctypes.byref(call.error)
            )
            message = call.failed()
            data = b""
            if found:
                try:
                    data = ctypes.string_at(found)
                finally:
                    api.lib.secret_password_free(found)
        if message is not None:
            raise SecretStoreError(f"the Secret Service could not read {name.account!r}: {message}")
        if not found:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretStoreError(f"{name.account!r} does not hold UTF-8 text") from None

    def set(self, name: SecretName, value: str) -> None:
        api = _api()
        try:
            blob = ctypes.create_string_buffer(value_bytes(value))
        except SecretNameError as e:
            raise SecretStoreError(str(e)) from None
        try:
            with _Call(api, name.attributes) as call:
                ok = api.lib.secret_password_storev_sync(
                    ctypes.byref(api.schema),
                    call.table,
                    SECRET_COLLECTION_DEFAULT,
                    name.label.encode(),
                    ctypes.cast(blob, ctypes.c_char_p),
                    None,
                    ctypes.byref(call.error),
                )
                message = call.failed()
        finally:
            ctypes.memset(blob, 0, ctypes.sizeof(blob))
        if not ok or message is not None:
            raise SecretStoreError(
                f"the Secret Service could not save {name.account!r}: {message or 'failed'}"
            )

    def delete(self, name: SecretName) -> bool:
        api = _api()
        with _Call(api, name.attributes) as call:
            removed = api.lib.secret_password_clearv_sync(
                ctypes.byref(api.schema), call.table, None, ctypes.byref(call.error)
            )
            message = call.failed()
        if message is not None:
            raise SecretStoreError(
                f"the Secret Service could not delete {name.account!r}: {message}"
            )
        return bool(removed)

    def __repr__(self) -> str:
        return "<LibSecret>"
