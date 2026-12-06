"""Zero-dependency Windows DPAPI (crypt32.dll) & CNG AES-256-GCM (bcrypt.dll) secret store.

Security model notes:
- Windows DPAPI (CurrentUser scope) protects API keys against offline copying (e.g. USB theft
  or leaked backup .zip files). Because DPAPI_ENTROPY is a public application constant, DPAPI
  does NOT defend against malicious code already running under the same logged-in Windows user.
- Portable .pdmcfg bundles use PBKDF2-HMAC-SHA256 (NFC-normalized Master Password, default
  600,000 iterations) + Windows CNG AES-256-GCM with canonical JSON AAD.
- Memory zeroing note: ctypes.memset wipes unmanaged/ctypes buffers before release, whereas
  Python immutable ``bytes``/``str`` objects cannot be zeroed safely in CPython.
"""

from __future__ import annotations

import base64
import binascii
import ctypes
import hashlib
import json
import secrets
import sys
import threading
import unicodedata
import urllib.parse
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Iterator

DPAPI_PREFIX = "dpapi:v1:"
DPAPI_ENTROPY = b"PDF_Document_Manager.ApiKey.v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x01

PDMCFG_FORMAT = "pdm-portable-encrypted-config"
PDMCFG_VERSION = 1
MAX_PDMCFG_BYTES = 2 * 1024 * 1024
MIN_ITER = 200_000
MAX_ITER = 5_000_000
DEFAULT_ITER = 600_000
MAX_CT_BYTES = 1 * 1024 * 1024

_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
_FOREIGN_CODES = frozenset({13, 87, 0x8009000B, 0x80090005})
STATUS_SUCCESS = 0
STATUS_AUTH_TAG_MISMATCH = 0xC000A002


class DpapiError(OSError):
    """Raised when Windows DPAPI fails unexpectedly."""


class DpapiForeignBlobError(DpapiError):
    """Raised when a DPAPI blob belongs to another machine/user or is corrupted."""


class CngError(OSError):
    """Raised when Windows CNG (bcrypt.dll) returns a non-zero NTSTATUS."""


class PdmcfgAuthError(ValueError):
    """Raised on wrong Master Password, tampered .pdmcfg, or invalid/unsafe bundle header."""


# ---------------------------------------------------------------------------
# Windows 64-bit / 32-bit ctypes bindings (loaded strictly from System32)
# ---------------------------------------------------------------------------
if sys.platform == "win32":
    assert ctypes.sizeof(ctypes.c_void_p) in (4, 8)

    _crypt32 = ctypes.WinDLL(
        "crypt32.dll",
        use_last_error=True,
        winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32,
    )
    _kernel32 = ctypes.WinDLL(
        "kernel32.dll",
        use_last_error=True,
        winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32,
    )
    _bcrypt = ctypes.WinDLL(
        "bcrypt.dll",
        winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32,
    )

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    PDATA_BLOB = ctypes.POINTER(DATA_BLOB)

    _CryptProtectData = _crypt32.CryptProtectData
    _CryptProtectData.argtypes = [
        PDATA_BLOB,
        wintypes.LPCWSTR,
        PDATA_BLOB,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        PDATA_BLOB,
    ]
    _CryptProtectData.restype = wintypes.BOOL

    _CryptUnprotectData = _crypt32.CryptUnprotectData
    _CryptUnprotectData.argtypes = [
        PDATA_BLOB,
        ctypes.POINTER(wintypes.LPWSTR),
        PDATA_BLOB,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        PDATA_BLOB,
    ]
    _CryptUnprotectData.restype = wintypes.BOOL

    _LocalFree = _kernel32.LocalFree
    _LocalFree.argtypes = [wintypes.HLOCAL]
    _LocalFree.restype = wintypes.HLOCAL

    NTSTATUS = ctypes.c_ulong
    BCRYPT_HANDLE = ctypes.c_void_p

    def _decl_bcrypt(name: str, argtypes: list[Any]) -> Any:
        fn = getattr(_bcrypt, name)
        fn.argtypes = argtypes
        fn.restype = NTSTATUS
        return fn

    _BCryptOpenAlgorithmProvider = _decl_bcrypt(
        "BCryptOpenAlgorithmProvider",
        [ctypes.POINTER(BCRYPT_HANDLE), wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.ULONG],
    )
    _BCryptSetProperty = _decl_bcrypt(
        "BCryptSetProperty",
        [BCRYPT_HANDLE, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.ULONG, wintypes.ULONG],
    )
    _BCryptGenerateSymmetricKey = _decl_bcrypt(
        "BCryptGenerateSymmetricKey",
        [
            BCRYPT_HANDLE,
            ctypes.POINTER(BCRYPT_HANDLE),
            ctypes.c_void_p,
            wintypes.ULONG,
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.ULONG,
        ],
    )
    _BCRYPT_CRYPT_ARGS = [
        BCRYPT_HANDLE,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.ULONG,
    ]
    _BCryptEncrypt = _decl_bcrypt("BCryptEncrypt", _BCRYPT_CRYPT_ARGS)
    _BCryptDecrypt = _decl_bcrypt("BCryptDecrypt", _BCRYPT_CRYPT_ARGS)
    _BCryptDestroyKey = _decl_bcrypt("BCryptDestroyKey", [BCRYPT_HANDLE])
    _BCryptCloseAlgorithmProvider = _decl_bcrypt(
        "BCryptCloseAlgorithmProvider",
        [BCRYPT_HANDLE, wintypes.ULONG],
    )

    class BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
        # Natural platform alignment (NO _pack_): 88 bytes on x64, 64 bytes on x86
        _fields_ = [
            ("cbSize", wintypes.ULONG),
            ("dwInfoVersion", wintypes.ULONG),
            ("pbNonce", ctypes.c_void_p),
            ("cbNonce", wintypes.ULONG),
            ("pbAuthData", ctypes.c_void_p),
            ("cbAuthData", wintypes.ULONG),
            ("pbTag", ctypes.c_void_p),
            ("cbTag", wintypes.ULONG),
            ("pbMacContext", ctypes.c_void_p),
            ("cbMacContext", wintypes.ULONG),
            ("cbAAD", wintypes.ULONG),
            ("cbData", ctypes.c_ulonglong),
            ("dwFlags", wintypes.ULONG),
        ]

    assert ctypes.sizeof(BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO) == (
        88 if ctypes.sizeof(ctypes.c_void_p) == 8 else 64
    )
else:  # pragma: no cover - non-Windows guard
    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    class BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
        _fields_ = []


def is_dpapi_token(value: object) -> bool:
    """Return True if ``value`` is a persisted DPAPI-protected secret token."""
    return isinstance(value, str) and value.startswith(DPAPI_PREFIX)


def _blob_in(data: bytes) -> tuple[DATA_BLOB, ctypes.Array[ctypes.c_ubyte]]:
    n = len(data)
    buf = (ctypes.c_ubyte * max(n, 1))()
    if n:
        ctypes.memmove(buf, data, n)
    return DATA_BLOB(n, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))), buf


def _free_blob(blob: DATA_BLOB, *, wipe: bool) -> None:
    if not blob.pbData:
        return
    if wipe and blob.cbData:
        ctypes.memset(blob.pbData, 0, blob.cbData)
    _LocalFree(ctypes.cast(blob.pbData, ctypes.c_void_p))
    blob.pbData = None
    blob.cbData = 0


def dpapi_protect(plaintext: bytes, *, entropy: bytes = DPAPI_ENTROPY) -> bytes:
    """Encrypt bytes using Windows CurrentUser DPAPI."""
    if sys.platform != "win32":
        raise DpapiError("Windows DPAPI chỉ hỗ trợ trên hệ điều hành Windows.")
    data_in, keep_in = _blob_in(plaintext)
    ent_in, _keep_ent = _blob_in(entropy)
    out = DATA_BLOB()
    try:
        ok = _CryptProtectData(
            ctypes.byref(data_in),
            "PDM API Key",
            ctypes.byref(ent_in),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out),
        )
        if not ok:
            err = ctypes.get_last_error() & 0xFFFFFFFF
            raise DpapiError(err, f"CryptProtectData thất bại (0x{err:08X})")
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _free_blob(out, wipe=False)
        ctypes.memset(keep_in, 0, ctypes.sizeof(keep_in))


def dpapi_unprotect(blob: bytes, *, entropy: bytes = DPAPI_ENTROPY) -> bytes:
    """Decrypt bytes previously protected by Windows CurrentUser DPAPI."""
    if sys.platform != "win32":
        raise DpapiError("Windows DPAPI chỉ hỗ trợ trên hệ điều hành Windows.")
    data_in, _keep_in = _blob_in(blob)
    ent_in, _keep_ent = _blob_in(entropy)
    out = DATA_BLOB()
    try:
        ok = _CryptUnprotectData(
            ctypes.byref(data_in),
            None,  # Pass None so OS does not allocate ppszDataDescr
            ctypes.byref(ent_in),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(out),
        )
        if not ok:
            err = ctypes.get_last_error() & 0xFFFFFFFF
            cls = DpapiForeignBlobError if err in _FOREIGN_CODES else DpapiError
            raise cls(err, f"CryptUnprotectData thất bại (0x{err:08X})")
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _free_blob(out, wipe=True)


def dpapi_protect_str(secret: str) -> str:
    """Protect a UTF-8 secret string into a ``dpapi:v1:<base64url>`` token."""
    raw = dpapi_protect(secret.encode("utf-8"))
    return DPAPI_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def dpapi_unprotect_str(token: str) -> str:
    """Unprotect a ``dpapi:v1:<base64url>`` token back into UTF-8 plaintext."""
    if not is_dpapi_token(token):
        raise DpapiForeignBlobError(13, "Định dạng token DPAPI không hợp lệ.")
    body = token[len(DPAPI_PREFIX) :]
    if not body:
        raise DpapiForeignBlobError(13, "Blob DPAPI rỗng.")
    try:
        padded = body + "=" * (-len(body) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        return dpapi_unprotect(raw).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise DpapiForeignBlobError(13, "Blob DPAPI bị hỏng.") from exc


@dataclass(slots=True)
class SecretList:
    """Holds decrypted plaintext secrets alongside opaque foreign-machine DPAPI blobs."""

    plaintext: list[str] = field(default_factory=list, repr=False)
    foreign_blobs: list[str] = field(default_factory=list, repr=False)


class DpapiBlobCache:
    """Caches plaintext -> DPAPI token pairs so unchanged keys keep deterministic disk blobs."""

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._lock = threading.Lock()

    def remember(self, plaintext: str, token: str) -> None:
        if plaintext and is_dpapi_token(token):
            with self._lock:
                self._map[plaintext] = token

    def protect(self, plaintext: str) -> str:
        if is_dpapi_token(plaintext):
            return plaintext
        with self._lock:
            cached = self._map.get(plaintext)
            if cached is not None:
                return cached
        tok = dpapi_protect_str(plaintext)
        with self._lock:
            self._map[plaintext] = tok
        return tok


def load_secret_list(
    raw: list[Any] | None,
    *,
    cache: DpapiBlobCache | None = None,
) -> tuple[SecretList, bool]:
    """Load persisted secrets, preserving foreign DPAPI blobs untouched.

    Returns ``(SecretList, had_plaintext_on_disk)``.
    """
    out = SecretList()
    had_plaintext = False
    seen_plain: set[str] = set()
    seen_foreign: set[str] = set()

    for item in raw or []:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        if not is_dpapi_token(cleaned):
            had_plaintext = True
            if cleaned not in seen_plain:
                seen_plain.add(cleaned)
                out.plaintext.append(cleaned)
            continue
        try:
            plain = dpapi_unprotect_str(cleaned).strip()
        except DpapiError:
            if cleaned not in seen_foreign:
                seen_foreign.add(cleaned)
                out.foreign_blobs.append(cleaned)
        else:
            if plain and plain not in seen_plain:
                seen_plain.add(plain)
                out.plaintext.append(plain)
                if cache is not None:
                    cache.remember(plain, cleaned)

    return out, had_plaintext


def persist_secret_list(
    plaintext: list[str],
    foreign_blobs: list[str],
    cache: DpapiBlobCache,
) -> list[str]:
    """Protect current plaintext secrets via DPAPI while preserving foreign-machine blobs."""
    result: list[str] = []
    seen_plain: set[str] = set()
    for secret in plaintext or []:
        cleaned = str(secret or "").strip()
        if not cleaned or cleaned in seen_plain:
            continue
        seen_plain.add(cleaned)
        result.append(cache.protect(cleaned))

    seen_foreign: set[str] = set()
    for blob in foreign_blobs or []:
        cleaned_blob = str(blob or "").strip()
        if cleaned_blob and is_dpapi_token(cleaned_blob) and cleaned_blob not in seen_foreign:
            seen_foreign.add(cleaned_blob)
            result.append(cleaned_blob)
    return result


# ---------------------------------------------------------------------------
# Windows Native CNG AES-256-GCM + PBKDF2-HMAC-SHA256 (.pdmcfg)
# ---------------------------------------------------------------------------
def _check_ntstatus(status: int, fn_name: str) -> None:
    if status != STATUS_SUCCESS:
        raise CngError(status, f"{fn_name} thất bại (NTSTATUS 0x{status:08X})")


def _ubuf(data: bytes) -> ctypes.Array[ctypes.c_ubyte]:
    buf = (ctypes.c_ubyte * max(len(data), 1))()
    if data:
        ctypes.memmove(buf, data, len(data))
    return buf


@contextmanager
def _aes_gcm_key(key: bytes) -> Iterator[Any]:
    if sys.platform != "win32":
        raise CngError("Windows CNG chỉ hỗ trợ trên hệ điều hành Windows.")
    if len(key) != 32:
        raise ValueError("AES-256 yêu cầu khóa đúng 32 byte.")
    h_alg = BCRYPT_HANDLE()
    h_key = BCRYPT_HANDLE()
    key_buf = _ubuf(key)
    try:
        _check_ntstatus(
            _BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), "AES", None, 0),
            "BCryptOpenAlgorithmProvider",
        )
        mode = ctypes.create_unicode_buffer("ChainingModeGCM")
        _check_ntstatus(
            _BCryptSetProperty(h_alg, "ChainingMode", mode, ctypes.sizeof(mode), 0),
            "BCryptSetProperty",
        )
        _check_ntstatus(
            _BCryptGenerateSymmetricKey(
                h_alg,
                ctypes.byref(h_key),
                None,
                0,
                key_buf,
                32,
                0,
            ),
            "BCryptGenerateSymmetricKey",
        )
        yield h_key
    finally:
        if h_key:
            _BCryptDestroyKey(h_key)
        if h_alg:
            _BCryptCloseAlgorithmProvider(h_alg, 0)
        ctypes.memset(key_buf, 0, ctypes.sizeof(key_buf))


def _build_gcm_auth_info(
    nonce_buf: ctypes.Array[ctypes.c_ubyte],
    aad_buf: ctypes.Array[ctypes.c_ubyte],
    aad_len: int,
    tag_buf: ctypes.Array[ctypes.c_ubyte],
) -> BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO:
    info = BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO()
    info.cbSize = ctypes.sizeof(info)
    info.dwInfoVersion = 1
    info.pbNonce = ctypes.addressof(nonce_buf)
    info.cbNonce = 12
    info.pbAuthData = ctypes.addressof(aad_buf) if aad_len else None
    info.cbAuthData = aad_len
    info.pbTag = ctypes.addressof(tag_buf)
    info.cbTag = 16
    return info


def aes_gcm_encrypt(
    key: bytes,
    nonce: bytes,
    plaintext: bytes,
    aad: bytes,
) -> tuple[bytes, bytes]:
    """Encrypt ``plaintext`` with AES-256-GCM via Windows CNG, returning ``(ciphertext, tag)``."""
    if len(nonce) != 12:
        raise ValueError("Nonce GCM phải dài đúng 12 byte (96-bit).")
    nonce_buf = _ubuf(nonce)
    aad_buf = _ubuf(aad)
    tag_buf = (ctypes.c_ubyte * 16)()
    in_buf = _ubuf(plaintext)
    out_buf = (ctypes.c_ubyte * max(len(plaintext), 1))()
    cb_result = wintypes.ULONG(0)
    try:
        with _aes_gcm_key(key) as h_key:
            info = _build_gcm_auth_info(nonce_buf, aad_buf, len(aad), tag_buf)
            _check_ntstatus(
                _BCryptEncrypt(
                    h_key,
                    in_buf,
                    len(plaintext),
                    ctypes.byref(info),
                    None,
                    0,
                    out_buf,
                    len(plaintext),
                    ctypes.byref(cb_result),
                    0,
                ),
                "BCryptEncrypt",
            )
            return bytes(out_buf[: cb_result.value]), bytes(tag_buf)
    finally:
        ctypes.memset(in_buf, 0, ctypes.sizeof(in_buf))


def aes_gcm_decrypt(
    key: bytes,
    nonce: bytes,
    ciphertext: bytes,
    tag: bytes,
    aad: bytes,
) -> bytes:
    """Decrypt & authenticate AES-256-GCM ciphertext via Windows CNG."""
    if len(nonce) != 12 or len(tag) != 16:
        raise PdmcfgAuthError("Tệp cấu hình không hợp lệ.")
    nonce_buf = _ubuf(nonce)
    aad_buf = _ubuf(aad)
    tag_buf = _ubuf(tag)
    in_buf = _ubuf(ciphertext)
    out_buf = (ctypes.c_ubyte * max(len(ciphertext), 1))()
    cb_result = wintypes.ULONG(0)
    try:
        with _aes_gcm_key(key) as h_key:
            info = _build_gcm_auth_info(nonce_buf, aad_buf, len(aad), tag_buf)
            status = _BCryptDecrypt(
                h_key,
                in_buf,
                len(ciphertext),
                ctypes.byref(info),
                None,
                0,
                out_buf,
                len(ciphertext),
                ctypes.byref(cb_result),
                0,
            )
            if status == STATUS_AUTH_TAG_MISMATCH:
                raise PdmcfgAuthError("Sai Master Password hoặc tệp đã bị chỉnh sửa.")
            _check_ntstatus(status, "BCryptDecrypt")
            return bytes(out_buf[: cb_result.value])
    finally:
        ctypes.memset(out_buf, 0, ctypes.sizeof(out_buf))


def derive_key(password: str, salt: bytes, iterations: int = DEFAULT_ITER) -> bytes:
    """Derive a 32-byte AES key from NFC-normalized UTF-8 password via PBKDF2-HMAC-SHA256."""
    if not isinstance(password, str) or not password:
        raise PdmcfgAuthError("Master Password không được để trống.")
    if not isinstance(iterations, int) or isinstance(iterations, bool) or not (
        MIN_ITER <= iterations <= MAX_ITER
    ):
        raise PdmcfgAuthError("Số vòng KDF không hợp lệ.")
    pw_bytes = unicodedata.normalize("NFC", password).encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", pw_bytes, salt, iterations, dklen=32)


def _b64_exact(
    value: object,
    *,
    exact: int | None = None,
    max_len: int | None = None,
) -> bytes:
    limit = max_len if max_len is not None else (exact or 0)
    if not isinstance(value, str) or len(value) > ((limit * 4) // 3) + 4:
        raise PdmcfgAuthError("Tệp cấu hình không hợp lệ.")
    try:
        raw = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise PdmcfgAuthError("Tệp cấu hình không hợp lệ.") from exc
    if exact is not None and len(raw) != exact:
        raise PdmcfgAuthError("Tệp cấu hình không hợp lệ.")
    if max_len is not None and len(raw) > max_len:
        raise PdmcfgAuthError("Tệp cấu hình quá lớn.")
    return raw


def canonical_aad(header: dict[str, Any]) -> bytes:
    """Produce deterministic ASCII JSON AAD binding format, KDF parameters, salt, nonce & pw_norm."""
    aad_keys = (
        "format",
        "version",
        "kdf",
        "iterations",
        "cipher",
        "salt_b64",
        "nonce_b64",
        "pw_norm",
    )
    return json.dumps(
        {k: header[k] for k in aad_keys},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def parse_bundle(raw: bytes) -> dict[str, Any]:
    """Validate .pdmcfg envelope size, KDF bounds, and Base64 fields BEFORE running PBKDF2."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_PDMCFG_BYTES:
        raise PdmcfgAuthError("Tệp cấu hình vượt quá giới hạn kích thước cho phép.")
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PdmcfgAuthError("Tệp cấu hình không đúng định dạng JSON.") from exc
    if not isinstance(header, dict):
        raise PdmcfgAuthError("Định dạng tệp cấu hình không hợp lệ.")

    iterations = header.get("iterations")
    if (
        header.get("format") != PDMCFG_FORMAT
        or header.get("version") != PDMCFG_VERSION
        or header.get("kdf") != "pbkdf2-hmac-sha256"
        or header.get("cipher") != "aes-256-gcm"
        or header.get("pw_norm") != "NFC"
        or not isinstance(iterations, int)
        or isinstance(iterations, bool)
        or not (MIN_ITER <= iterations <= MAX_ITER)
    ):
        raise PdmcfgAuthError("Định dạng hoặc tham số KDF không được hỗ trợ.")

    header["_salt"] = _b64_exact(header.get("salt_b64"), exact=16)
    header["_nonce"] = _b64_exact(header.get("nonce_b64"), exact=12)
    header["_tag"] = _b64_exact(header.get("tag_b64"), exact=16)
    header["_ct"] = _b64_exact(header.get("ciphertext_b64"), max_len=MAX_CT_BYTES)
    return header


def is_allowed_provider_base_url(url: str | None) -> bool:
    """Validate provider base_url against SSRF/file:// attacks when importing .pdmcfg.

    Allows ``https://`` URLs (any non-loopback/non-metadata host) and local Ollama endpoints
    on ``http://localhost``, ``http://127.0.0.1``, or ``http://[::1]``.
    """
    raw = (url or "").strip()
    if not raw:
        return True
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or parsed.username or parsed.password:
        return False
    if scheme == "https":
        if host in {"169.254.169.254", "metadata.google.internal"}:
            return False
        return True
    if scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}:
        return True
    return False


def validate_decrypted_bundle_payload(payload: object) -> dict[str, Any]:
    """Validate decrypted .pdmcfg JSON payload schema and reject unsafe provider URLs."""
    if not isinstance(payload, dict):
        raise PdmcfgAuthError("Nội dung gói cấu hình không hợp lệ.")
    ai_block = payload.get("ai")
    if ai_block is not None:
        if not isinstance(ai_block, dict):
            raise PdmcfgAuthError("Khối cấu hình AI trong tệp không hợp lệ.")
        keys = ai_block.get("api_keys")
        if keys is not None and (
            not isinstance(keys, list) or not all(isinstance(k, str) for k in keys)
        ):
            raise PdmcfgAuthError("Danh sách API Key trong tệp không hợp lệ.")
        proxy_url = ai_block.get("proxy_url")
        if proxy_url is not None and (
            not isinstance(proxy_url, str) or not is_allowed_provider_base_url(proxy_url)
        ):
            raise PdmcfgAuthError(
                f"Proxy URL không hợp lệ hoặc bị chặn SSRF: {proxy_url!r}"
            )
        providers = ai_block.get("providers")
        if providers is not None:
            if not isinstance(providers, list):
                raise PdmcfgAuthError("Danh sách Provider trong tệp không hợp lệ.")
            for entry in providers:
                if not isinstance(entry, dict):
                    raise PdmcfgAuthError("Mục Provider trong tệp không hợp lệ.")
                base_url = entry.get("base_url")
                if base_url is not None and (
                    not isinstance(base_url, str) or not is_allowed_provider_base_url(base_url)
                ):
                    raise PdmcfgAuthError(
                        f"Base URL của Provider không được phép (chỉ cho phép https:// hoặc Ollama localhost): {base_url!r}"
                    )
                p_keys = entry.get("api_keys")
                if p_keys is not None and (
                    not isinstance(p_keys, list) or not all(isinstance(k, str) for k in p_keys)
                ):
                    raise PdmcfgAuthError("Danh sách API Key của Provider không hợp lệ.")
    return payload


def encrypt_config_bundle(
    payload: dict[str, Any],
    master_password: str,
    *,
    app_version: str = "1.4.0",
    iterations: int = DEFAULT_ITER,
) -> bytes:
    """Serialize & encrypt a portable configuration payload into UTF-8 ``.pdmcfg`` JSON bytes."""
    validate_decrypted_bundle_payload(payload)
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    header: dict[str, Any] = {
        "format": PDMCFG_FORMAT,
        "version": PDMCFG_VERSION,
        "exported_from_app_version": str(app_version),
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": int(iterations),
        "cipher": "aes-256-gcm",
        "pw_norm": "NFC",
        "salt_b64": base64.b64encode(salt).decode("ascii"),
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
    }
    aad = canonical_aad(header)
    key = derive_key(master_password, salt, int(iterations))
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(plaintext) > MAX_CT_BYTES:
        raise PdmcfgAuthError("Nội dung cấu hình quá lớn để xuất.")
    ciphertext, tag = aes_gcm_encrypt(key, nonce, plaintext, aad)
    header["tag_b64"] = base64.b64encode(tag).decode("ascii")
    header["ciphertext_b64"] = base64.b64encode(ciphertext).decode("ascii")
    return (json.dumps(header, ensure_ascii=True, indent=2) + "\n").encode("utf-8")


def decrypt_config_bundle(raw: bytes, master_password: str) -> dict[str, Any]:
    """Validate, authenticate, decrypt, and schema-check a ``.pdmcfg`` bundle."""
    header = parse_bundle(raw)
    aad = canonical_aad(header)
    key = derive_key(master_password, header["_salt"], header["iterations"])
    plaintext = aes_gcm_decrypt(key, header["_nonce"], header["_ct"], header["_tag"], aad)
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PdmcfgAuthError("Nội dung giải mã không phải JSON hợp lệ.") from exc
    return validate_decrypted_bundle_payload(payload)
