from __future__ import annotations

import importlib
import json
import os
from application_autopilot.filesystem_security import restrict_file_descriptor
import platform
import tempfile
from dataclasses import dataclass
from pathlib import Path


KEYRING_SERVICE = "application-autopilot"


@dataclass(frozen=True)
class Provider:
    key: str
    name: str
    environment_name: str
    current_use: str
    legacy_environment_name: str = ""  # read too, so .env files from before a rename keep working


PROVIDERS = (
    Provider("openai_compatible", "OpenAI-compatible AI endpoint", "HIRONDESK_AI_API_KEY", "Optional OpenAI-compatible text generation endpoint",
             legacy_environment_name="APPLYPATH_AI_API_KEY"),
    Provider("anthropic", "Claude · Anthropic API", "ANTHROPIC_API_KEY", "Job extraction and answer translation drafts"),
    Provider("openai", "OpenAI API", "OPENAI_API_KEY", "Job extraction and answer translation drafts"),
    Provider("google", "Google Gemini API", "GEMINI_API_KEY", "Available for a future reviewed provider workflow"),
)
PROVIDERS_BY_KEY = {provider.key: provider for provider in PROVIDERS}
LOCAL_KEYS_FILENAME = "provider_keys.json"


class CredentialStoreError(RuntimeError):
    pass


def secure_store_status() -> tuple[bool, str]:
    """Report whether a supported native OS credential vault is available."""
    try:
        keyring = importlib.import_module("keyring")
        backend = keyring.get_keyring()
        priority = float(getattr(backend, "priority", 0) or 0)
    except ImportError:
        return False, "OS Keychain support is unavailable"
    except Exception:
        return False, "OS credential vault is unavailable"

    module = backend.__class__.__module__.casefold()
    name = backend.__class__.__name__
    system = platform.system().casefold()
    native_backend = (
        (system == "darwin" and ("macos" in module or "keychain" in module or "keychain" in name.casefold()))
        or (system == "windows" and "windows" in module)
        or (system == "linux" and ("secretservice" in module or "kwallet" in module))
    )
    if not native_backend or priority <= 0:
        return False, "A supported native OS credential vault was not detected"
    return True, f"{system.title()} secure credential vault"


def _keyring():
    available, reason = secure_store_status()
    if not available:
        raise CredentialStoreError(
            f"{reason}. Install the project dependencies with `pip install -e .`, then reopen the dashboard."
        )
    return importlib.import_module("keyring")


def _provider(provider_key: str) -> Provider:
    try:
        return PROVIDERS_BY_KEY[provider_key]
    except KeyError as exc:
        raise CredentialStoreError("That provider is not supported by this connection panel.") from exc


def _local_keys_path() -> Path:
    configured = os.environ.get("APPLICATION_AUTOPILOT_DATA_DIR", "").strip()
    data_dir = Path(configured).expanduser() if configured else Path.cwd() / ".application-autopilot"
    return data_dir / LOCAL_KEYS_FILENAME


def _read_local_store() -> tuple[dict[str, str], dict[str, str]]:
    path = _local_keys_path()
    try:
        if path.is_symlink():
            raise CredentialStoreError("The local API-key file is a symbolic link; remove it before using local key storage.")
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, {}
    except CredentialStoreError:
        raise
    except (OSError, json.JSONDecodeError):
        raise CredentialStoreError("The local API-key file could not be read. Check its permissions or use the OS credential vault.") from None
    if not isinstance(value, dict):
        raise CredentialStoreError("The local API-key file has an unsupported format.")
    if isinstance(value.get("keys"), dict):
        keys = {str(key): str(secret) for key, secret in value["keys"].items() if isinstance(secret, str) and secret}
        preferences = value.get("preferred_stores") if isinstance(value.get("preferred_stores"), dict) else {}
        preferences = {str(key): str(store) for key, store in preferences.items() if store in {"keychain", "local_file"}}
        return keys, preferences
    # Read an early flat-file format if a user has one from a pre-release.
    return {str(key): str(secret) for key, secret in value.items() if isinstance(secret, str) and secret}, {}


def _write_local_store(keys: dict[str, str], preferred_stores: dict[str, str]) -> None:
    path = _local_keys_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        if path.is_symlink():
            raise CredentialStoreError("The local API-key file is a symbolic link; remove it before using local key storage.")
        descriptor, temporary_name = tempfile.mkstemp(prefix=".provider-keys-", dir=path.parent)
        try:
            restrict_file_descriptor(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(json.dumps({"keys": keys, "preferred_stores": preferred_stores}, ensure_ascii=False, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
            path.chmod(0o600)
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
    except CredentialStoreError:
        raise
    except OSError:
        raise CredentialStoreError("The local API-key file could not be saved. Check the data-folder permissions and available disk space.") from None


def stored_api_key(provider_key: str) -> str | None:
    provider = _provider(provider_key)
    try:
        return _keyring().get_password(KEYRING_SERVICE, f"{provider.key}:api-key")
    except CredentialStoreError:
        return None
    except Exception as exc:
        raise CredentialStoreError("The OS credential vault could not be read. Unlock it and try again.") from exc


def _environment_key(provider: Provider) -> str:
    names = [provider.environment_name, provider.legacy_environment_name]
    return next((os.environ.get(name, "").strip() for name in names if name and os.environ.get(name, "").strip()), "")


def provider_api_key(provider_key: str) -> str | None:
    """Read the explicitly preferred store, then other local stores and legacy .env."""
    provider = _provider(provider_key)
    local_keys, preferred_stores = _read_local_store()
    local_value = local_keys.get(provider_key)
    if preferred_stores.get(provider_key) == "local_file" and local_value:
        return local_value
    try:
        value = stored_api_key(provider_key)
    except CredentialStoreError:
        value = None
    if value:
        return value
    return local_value or _environment_key(provider) or None


def provider_key_source(provider_key: str) -> str:
    local_keys, preferred_stores = _read_local_store()
    if preferred_stores.get(provider_key) == "local_file" and local_keys.get(provider_key):
        return "local permission-restricted file (not encrypted)"
    try:
        stored = stored_api_key(provider_key)
    except CredentialStoreError:
        stored = None
    if stored:
        return "OS credential vault"
    if local_keys.get(provider_key):
        return "local permission-restricted file (not encrypted)"
    provider = _provider(provider_key)
    return ".env" if _environment_key(provider) else ""


def save_provider_api_key(provider_key: str, secret: str, *, storage: str = "keychain") -> None:
    provider = _provider(provider_key)
    cleaned = str(secret or "").strip()
    if not cleaned:
        raise CredentialStoreError("Paste an API key or leave the field blank to keep the saved key.")
    if storage == "local_file":
        local_keys, preferred_stores = _read_local_store()
        local_keys[provider.key] = cleaned
        preferred_stores[provider.key] = "local_file"
        _write_local_store(local_keys, preferred_stores)
        return
    if storage != "keychain":
        raise CredentialStoreError("Choose the OS credential vault or the local restricted-permissions file.")
    local_keys, preferred_stores = _read_local_store()
    if provider.key in local_keys:
        preferred_stores[provider.key] = "keychain"
        _write_local_store(local_keys, preferred_stores)
    try:
        _keyring().set_password(KEYRING_SERVICE, f"{provider.key}:api-key", cleaned)
    except CredentialStoreError:
        raise
    except Exception as exc:
        raise CredentialStoreError("The OS credential vault could not save this key. Unlock it and retry, or choose the local permission-restricted file option.") from exc


def forget_provider_api_key(provider_key: str) -> bool:
    provider = _provider(provider_key)
    local_keys, preferred_stores = _read_local_store()
    local_removed = provider.key in local_keys
    local_keys.pop(provider.key, None)
    preferred_stores.pop(provider.key, None)
    if local_keys or preferred_stores:
        _write_local_store(local_keys, preferred_stores)
    else:
        try:
            _local_keys_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            raise CredentialStoreError("The local API-key file could not be removed. Check its permissions.") from None
    keyring_error = None
    try:
        keyring = _keyring()
    except CredentialStoreError as exc:
        keyring_error = exc
    except Exception:
        keyring_error = CredentialStoreError("The OS credential vault could not be accessed. Check that it is unlocked.")
    if keyring_error is None:
        try:
            keyring.delete_password(KEYRING_SERVICE, f"{provider.key}:api-key")
            return True
        except keyring.errors.PasswordDeleteError:
            return local_removed
        except Exception:
            keyring_error = CredentialStoreError("The OS credential vault could not remove this key. Check that it is unlocked.")
    if keyring_error:
        if local_removed:
            raise CredentialStoreError("The local key copy was removed, but the OS credential vault is still unavailable. Unlock it and remove any vault copy separately.") from keyring_error
        raise keyring_error
    return local_removed
