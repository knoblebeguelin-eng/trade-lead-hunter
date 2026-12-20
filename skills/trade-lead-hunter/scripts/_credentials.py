"""OS Native Credential Manager wrapper & secret sanitizer (Python 3.9+ stdlib only).

- Windows: Win32 Credential Manager (`Advapi32.dll` CredWriteW / CredReadW / CredDeleteW via ctypes)
- macOS  : macOS Keychain (`/usr/bin/security`)
- Linux  : freedesktop Secret Service (`secret-tool`), with 0o600 local vault fallback on headless CI
- Isolated temp-dir runs (`TLH_HOME` inside system temp dir): isolated vault inside `TLH_HOME` so tests
  never pollute the user's real OS Credential Manager.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import config_home  # noqa: E402

SERVICE_PREFIX = "TradeLeadHunter"

TOKEN_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]{6,}", re.I),
    re.compile(r"([?&]key=)[A-Za-z0-9._\-]{6,}", re.I),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r'("password"\s*:\s*)"[^"]+"', re.I),
    re.compile(r'("api_key"\s*:\s*)"[^"]+"', re.I),
]


def sanitize_secrets(text: str, *known_secrets: str) -> str:
    """Strip any password, app auth code, API key or bearer token from logs/errors/prompts."""
    s = str(text or "")
    if not s:
        return ""
    for sec in known_secrets:
        clean = (sec or "").strip()
        if len(clean) >= 4:
            s = s.replace(clean, "[已隐藏凭据]")
    for rx in TOKEN_PATTERNS:
        if rx.groups >= 1:
            s = rx.sub(r"\1[已隐藏凭据]", s)
        else:
            s = rx.sub("[已隐藏凭据]", s)
    return s


def campaign_cred_key(campaign_dir: Path) -> str:
    norm = str(campaign_dir.resolve()).lower().encode("utf-8")
    digest = hashlib.sha256(norm).hexdigest()[:20]
    return f"mail:{digest}"


def _is_isolated_temp_home() -> bool:
    if os.environ.get("TLH_FORCE_FILE_VAULT") == "1":
        return True
    try:
        home_s = str(config_home().resolve()).lower()
        tmp_s = str(Path(tempfile.gettempdir()).resolve()).lower()
        if home_s.startswith(tmp_s):
            return True
        # Also isolate when TLH_HOME is explicitly pointed outside user's real ~/.trade-lead-hunter
        real_default = str((Path.home() / ".trade-lead-hunter").resolve()).lower()
        if os.environ.get("TLH_HOME") and home_s != real_default:
            return True
    except Exception:
        pass
    return False


# ---------------- Windows Native Credential Manager (Advapi32.dll) ----------------
if os.name == "nt":
    from ctypes import wintypes

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)
    _advapi32 = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    _advapi32.CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
    _advapi32.CredWriteW.restype = wintypes.BOOL
    _advapi32.CredReadW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCREDENTIALW)]
    _advapi32.CredReadW.restype = wintypes.BOOL
    _advapi32.CredDeleteW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    _advapi32.CredDeleteW.restype = wintypes.BOOL
    _advapi32.CredFree.argtypes = [ctypes.c_void_p]
    _advapi32.CredFree.restype = None

    # Windows DPAPI for isolated temp-home vault encryption
    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    _crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    _kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def win32_cred_set(target_key: str, secret: str, username: str = "TradeLeadHunter") -> bool:
    if os.name != "nt":
        return False
    target = f"{SERVICE_PREFIX}:{target_key}"
    raw = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * max(1, len(raw))).from_buffer_copy(raw if raw else b"\x00")
    cred = _CREDENTIALW()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.CredentialBlobSize = len(raw)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = username or "TradeLeadHunter"
    return bool(_advapi32.CredWriteW(ctypes.byref(cred), 0))


def win32_cred_get(target_key: str) -> str:
    if os.name != "nt":
        return ""
    target = f"{SERVICE_PREFIX}:{target_key}"
    pcred = _PCREDENTIALW()
    if not _advapi32.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        return ""
    try:
        size = pcred.contents.CredentialBlobSize
        if size == 0:
            return ""
        raw = ctypes.string_at(pcred.contents.CredentialBlob, size)
        return raw.decode("utf-16-le", errors="replace")
    finally:
        _advapi32.CredFree(pcred)


def win32_cred_delete(target_key: str) -> bool:
    if os.name != "nt":
        return False
    target = f"{SERVICE_PREFIX}:{target_key}"
    return bool(_advapi32.CredDeleteW(target, _CRED_TYPE_GENERIC, 0))


def _dpapi_encrypt(plain: bytes) -> str:
    if os.name != "nt":
        return base64.b64encode(plain).decode("ascii")
    buf = (ctypes.c_ubyte * max(1, len(plain))).from_buffer_copy(plain if plain else b"\x00")
    in_blob = _DATA_BLOB(len(plain), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    if not _crypt32.CryptProtectData(ctypes.byref(in_blob), "TLH", None, None, None, 0x01, ctypes.byref(out_blob)):
        return base64.b64encode(plain).decode("ascii")
    try:
        enc = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return "dpapi:" + base64.b64encode(enc).decode("ascii")
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def _dpapi_decrypt(token: str) -> bytes:
    if not token.startswith("dpapi:") or os.name != "nt":
        return base64.b64decode(token.encode("ascii"))
    raw = base64.b64decode(token[6:].encode("ascii"))
    buf = (ctypes.c_ubyte * max(1, len(raw))).from_buffer_copy(raw)
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DATA_BLOB()
    if not _crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob)):
        return b""
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


# ---------------- Local Encrypted / 0o600 Vault (Isolated Tests & Headless Linux) ----------------
def _vault_file() -> Path:
    home = config_home()
    home.mkdir(parents=True, exist_ok=True)
    return home / ".credentials.vault"


def _vault_load() -> dict[str, str]:
    p = _vault_file()
    if not p.exists():
        return {}
    try:
        raw = _dpapi_decrypt(p.read_text(encoding="utf-8").strip())
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _vault_save(data: dict[str, str]) -> None:
    p = _vault_file()
    enc = _dpapi_encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".vtmp")
    try:
        if os.name != "nt":
            os.chmod(tmp, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(enc)
    os.replace(tmp, p)


# ---------------- Unified Public Credential API ----------------
def set_secret(key: str, secret: str, username: str = "TradeLeadHunter") -> str:
    """Save secret to OS Credential Manager (or DPAPI/0600 isolated vault in temp test homes)."""
    val = (secret or "").strip()
    if not val:
        delete_secret(key)
        return "cleared"
    if not _is_isolated_temp_home():
        if os.name == "nt" and win32_cred_set(key, val, username=username):
            return "windows_credential_manager"
        if sys.platform == "darwin" and shutil.which("security"):
            r = subprocess.run(
                ["security", "add-generic-password", "-U", "-s", SERVICE_PREFIX, "-a", key, "-w", val],
                stdin=subprocess.DEVNULL, capture_output=True,
            )
            if r.returncode == 0:
                return "macos_keychain"
        if shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and not os.environ.get("CI"):
            try:
                r = subprocess.run(
                    ["secret-tool", "store", f"--label={SERVICE_PREFIX}", "service", SERVICE_PREFIX, "account", key],
                    input=val.encode("utf-8"), capture_output=True, timeout=4,
                )
                if r.returncode == 0:
                    return "linux_secret_service"
            except subprocess.TimeoutExpired:
                pass
    data = _vault_load()
    data[key] = val
    _vault_save(data)
    return "dpapi_vault" if os.name == "nt" else "local_vault_0600"


def get_secret(key: str) -> str:
    if not _is_isolated_temp_home():
        if os.name == "nt":
            v = win32_cred_get(key)
            if v:
                return v
        elif sys.platform == "darwin" and shutil.which("security"):
            r = subprocess.run(
                ["security", "find-generic-password", "-s", SERVICE_PREFIX, "-a", key, "-w"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        elif shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and not os.environ.get("CI"):
            try:
                r = subprocess.run(
                    ["secret-tool", "lookup", "service", SERVICE_PREFIX, "account", key],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=4,
                )
                if r.returncode == 0 and r.stdout.strip():
                    return r.stdout.strip()
            except subprocess.TimeoutExpired:
                pass
    return _vault_load().get(key, "")


def delete_secret(key: str) -> None:
    if not _is_isolated_temp_home():
        if os.name == "nt":
            win32_cred_delete(key)
        elif sys.platform == "darwin" and shutil.which("security"):
            subprocess.run(
                ["security", "delete-generic-password", "-s", SERVICE_PREFIX, "-a", key],
                stdin=subprocess.DEVNULL, capture_output=True,
            )
        elif shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and not os.environ.get("CI"):
            try:
                subprocess.run(
                    ["secret-tool", "clear", "service", SERVICE_PREFIX, "account", key],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=4,
                )
            except subprocess.TimeoutExpired:
                pass
    data = _vault_load()
    if key in data:
        data.pop(key, None)
        _vault_save(data)


def has_secret(key: str) -> bool:
    return bool(get_secret(key))
