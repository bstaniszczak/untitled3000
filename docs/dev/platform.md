# Platform modules (`untitled3000/platform/`)

The **only** package that calls OS-specific APIs (ctypes, Win32, Objective-C / CoreFoundation,
GLib); everything else uses `pathlib` / `platformdirs` and the portable functions here.
Rules:

- Each OS-specific module says in its docstring which OS it is for; the editor imports it
  lazily, behind a portable function or interface that has a sensible answer on every other
  OS (`platform/__init__.py`, `platform/secrets.py`).
- **Exact prototypes** for every foreign function (`argtypes` / `restype`): a missing one
  silently truncates pointers to `int`, and on macOS arm64 a wrong prototype passes garbage
  (variadic functions such as `objc_msgSend` must be called through a typed `CFUNCTYPE` —
  `webview.py`). Prefer non-variadic variants of C functions (`libsecret.py` uses the
  `…v_sync` functions with a `GHashTable` instead of C varargs).
- Who owns memory is written next to the call (`CredFree`, `CFRelease`, `g_error_free`,
  `secret_password_free`) and released in a `finally`.
- Struct layouts are checked by tests (`tests/test_platform*.py`), at least the sizes and the
  offsets that matter on 64-bit.
- Blocking calls (a credential store's unlock prompt, a COM dialog) never run on the GUI
  thread unless they *are* a modal dialog.

| Module | OS | What |
|---|---|---|
| `__init__.py` | all | portable helpers: the installer's mutex, child environment of frozen builds, tool `PATH`, dark mode, folder picker, AltGr, drive types, `pid_alive`, reveal in file manager, directory links, window capture, the user `PATH` of the `u3k` command (`user_path()`, `inherited_path()`) |
| `windows.py` | Windows | small Win32 helpers (mutex, drive type, keyboard state …) |
| `winjob.py` | Windows | job objects: kill a whole process tree at once |
| `winfolder.py` | Windows | `IFileOpenDialog` folder picker through hand-written COM vtable calls |
| `windark.py` | Windows | live dark / light switch of native controls |
| `wincapture.py` | Windows | `PrintWindow`, popup menus, WebView2 capture (documentation screenshots) |
| `winenv.py` | Windows | the user environment: `Path` in `HKCU\Environment` (`winreg`, written as `REG_EXPAND_SZ`) and the `WM_SETTINGCHANGE` broadcast |
| `winquiet.py` | Windows | windows without a taskbar button (quiet GUI tests only) |
| `posixfs.py` | Linux, macOS | network file system detection (`drive_type`) |
| `posixpty.py` | Linux, macOS | pseudo-terminal `termios` / `fcntl` calls |
| `webview.py` | Linux, macOS | run JavaScript in a web view without wx's `eval()` wrapper |
| `secrets.py` | all | the credential store interface (`SecretStore`, `native_store()`, `UnavailableStore`, `SecretStoreError`) for plugin secrets |
| `wincred.py` | Windows | Credential Manager: `CredReadW` / `CredWriteW` / `CredDeleteW` / `CredFree` |
| `mackeychain.py` | macOS | Keychain generic passwords: `SecItemCopyMatching` / `SecItemAdd` / `SecItemUpdate` / `SecItemDelete` |
| `libsecret.py` | Linux | Secret Service: `secret_password_storev_sync` / `lookupv_sync` / `clearv_sync` |

## Credential stores (plugin secrets, API 1.2.0)

`native_store()` returns this OS's `SecretStore` without loading anything; `probe()` loads
the library and answers None (usable) or why not. `get` / `set` / `delete` take a
`core/secrets_naming.SecretName` (plugin + normalised key) and use the names that module
defines for each store (vectors: `tests/vectors/secrets/naming.json`). All calls block —
`services/secrets.SecretService` makes them under one lock in a worker thread
([plugins: host internals](plugins.md#how-the-host-works-editor-internals)). Values never
reach a log, an exception message or a chained traceback: the stores raise
`SecretStoreError` with the operation, the key's name and the OS's error code only.

| | Windows | macOS | Linux |
|---|---|---|---|
| Item | generic credential, `CRED_TYPE_GENERIC` (1), `CRED_PERSIST_LOCAL_MACHINE` (2) | `kSecClassGenericPassword` in the default (login) keychain | item in the default collection (alias `default`) |
| Name | target `untitled3000/plugin/<p>/<win k>`, user name `plugin/<p>/<win k>` | `kSecAttrService` `untitled3000`, `kSecAttrAccount` `plugin/<p>/<k>` | schema `org.untitled3000.Secret` (flags `SECRET_SCHEMA_NONE`), string attributes `plugin`, `key` |
| Label | `Comment` | `kSecAttrLabel` | the item's label |
| Value | `CredentialBlob`, UTF-8, ≤ 2560 bytes (`CRED_MAX_CREDENTIAL_BLOB_SIZE`) | `kSecValueData` (`CFData`), UTF-8 | C string, UTF-8 |
| Not found | `ERROR_NOT_FOUND` (1168) | `errSecItemNotFound` (-25300) | lookup returns NULL without a `GError` |
| Unavailable when | the logon session cannot persist credentials (`CredGetSessionTypes`) | Security.framework cannot be loaded | no `libsecret-1.so.0`, or no Secret Service on the session bus (the probe's lookup fails) |

**Keys are case-sensitive** on every OS (`Token` and `token` are two secrets), but
Credential Manager compares target names case-insensitively. So on Windows the key is
encoded (`core/secrets_naming.windows_key`): every ASCII upper-case letter becomes `^` +
the lower-case letter — `Prod` → `^prod`, `ABC` → `^a^b^c`, `Db1:X` → `^db1:^x`. `^` is not
an allowed key character, so the encoding is unambiguous and reversible
(`from_windows_key`), names stay readable in Credential Manager, and two keys that differ
only in case never compare equal. macOS and Linux use the key as given:

- SecItem matching is case-sensitive by default — `SecItem.h` (Security framework, e.g.
  `keychain/headers/SecItem.h` in apple-oss-distributions/Security): "kSecMatchCaseInsensitive
  … If this value is kCFBooleanFalse, or is not provided, then case-sensitive string
  matching is performed." We never pass it.
- The Secret Service spec, *Lookup Attributes*: "During a lookup, attribute names and
  values are matched via case-sensitive string equality."

Layouts the code relies on (64-bit): `CREDENTIALW` is 80 bytes (`CredentialBlobSize` at 32,
`CredentialBlob` at 40, `UserName` at 72); `SecretSchema` is 592 bytes (`name`, `flags`,
32 × `SecretSchemaAttribute {name, type}` of 16 bytes from offset 16, `reserved` int,
7 reserved pointers); `GError` is `{guint32 domain; gint code; gchar *message}`.

macOS: `set` tries `SecItemUpdate` first and adds with `SecItemAdd` on
`errSecItemNotFound`; dictionaries are made with `CFDictionaryCreate` and the
`kCFTypeDictionaryKeyCallBacks` / `ValueCallBacks` tables (their *addresses*), so they retain
and release their keys and values. An item belongs to the program that created it: after an
update of an unsigned build macOS may ask the user to allow access again.

Tests: the layouts and `native_store()` always; the real store only with
`U3K_REAL_SECRETS=1` (`tests/test_platform_secrets.py`, unique throwaway keys of the plugin
`u3k_selftest`, always deleted; `=require` fails instead of skipping when no store is
usable). Everything above the platform layer is tested with `tests/fake_secrets.py`.
