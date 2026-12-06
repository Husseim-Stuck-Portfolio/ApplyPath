from __future__ import annotations

import json
import ipaddress
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from application_autopilot.agent_access import claude_code_path
from application_autopilot.claude_usage import limit_details, record_call
from application_autopilot.connections import provider_api_key
from application_autopilot.private_store import load_json, save_json


AUTH_CACHE_SECONDS = 15
DEFAULT_TIMEOUT_SECONDS = 180
SUBSCRIPTION_AUTH_METHODS = {"claude.ai", "oauth_token"}
_auth_cache: tuple[float, tuple[bool, str]] | None = None
AI_SETTINGS_FILE = "ai_settings.json"
AI_MODES = ("claude_code", "openai_compatible", "manual")
DEFAULT_AI_SETTINGS = {
    "provider": "manual",
    "provider_name": "OpenAI-compatible service",
    "base_url": "https://api.openai.com/v1",
    "model": "gpt-4o-mini",
}


class AIProviderError(RuntimeError):
    pass


class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward a configured provider's bearer key to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_ai_opener = build_opener(_NoRedirectHandler)


def _cli_environment() -> dict[str, str]:
    """Keep provider API credentials out of Claude Code subprocesses."""
    environment = os.environ.copy()
    excluded = {
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_FOUNDRY",
        "CLAUDE_CODE_USE_VERTEX",
    }
    for name in list(environment):
        upper_name = name.upper()
        if "API_KEY" in upper_name or upper_name in excluded:
            environment.pop(name, None)
    return environment


def claude_subscription_status(*, force: bool = False) -> tuple[bool, str]:
    """Check Claude Code login without making a model request."""
    global _auth_cache
    now = time.monotonic()
    if not force and _auth_cache and now - _auth_cache[0] < AUTH_CACHE_SECONDS:
        return _auth_cache[1]

    executable = claude_code_path()
    if not executable:
        result = (False, "Claude Code CLI is not installed or is not on the dashboard PATH. Install it with `npm i -g @anthropic-ai/claude-code`.")
        _auth_cache = (now, result)
        return result

    try:
        completed = subprocess.run(
            [executable, "auth", "status"],
            cwd=tempfile.gettempdir(),
            env=_cli_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        result = (False, "Claude Code did not return its sign-in status. Try again or run `claude auth status` in Terminal.")
        _auth_cache = (now, result)
        return result
    except OSError:
        result = (False, "Claude Code could not be started. Check its installation and PATH, then try again.")
        _auth_cache = (now, result)
        return result

    try:
        status = json.loads(completed.stdout or "")
    except json.JSONDecodeError:
        status = {}
    auth_method = str(status.get("authMethod") or "") if isinstance(status, dict) else ""
    logged_in = bool(status.get("loggedIn")) if isinstance(status, dict) else False
    if completed.returncode == 0 and logged_in and auth_method in SUBSCRIPTION_AUTH_METHODS:
        result = (True, "Claude Code is signed in with a Claude account.")
    elif auth_method in {"api_key", "api_key_helper", "third_party"}:
        result = (False, "Claude Code is using API-key or third-party authentication. Autopilot requires a Claude account sign-in; open Claude Code in Terminal and sign in there.")
    else:
        result = (False, "Claude Code is not signed in. Open Claude Code in Terminal and sign in with your Claude account.")
    _auth_cache = (now, result)
    return result


def load_ai_settings(directory=None) -> dict:
    value = load_json(AI_SETTINGS_FILE, {}, directory)
    settings = dict(DEFAULT_AI_SETTINGS)
    if isinstance(value, dict):
        settings.update({key: value[key] for key in DEFAULT_AI_SETTINGS if isinstance(value.get(key), str)})
    chosen = isinstance(value, dict) and isinstance(value.get("provider"), str)
    if not chosen and claude_code_path():
        # Nothing chosen yet and Claude Code is installed on this computer: use it, so AI buttons work out of the box.
        # Every AI action still asks before it sends anything.
        settings["provider"] = "claude_code"
    if settings["provider"] not in AI_MODES:
        settings["provider"] = "manual"
    return settings


def save_ai_settings(provider: str, *, provider_name: str = "", base_url: str = "", model: str = "", directory=None) -> Path:
    if provider not in AI_MODES:
        raise AIProviderError("Choose Claude Code, an OpenAI-compatible endpoint, or AI off.")
    label = " ".join(str(provider_name or "").split())[:80]
    endpoint = str(base_url or "").strip()[:500]
    selected_model = " ".join(str(model or "").split())[:160]
    if provider == "openai_compatible":
        _chat_completions_url(endpoint)
        if not selected_model:
            raise AIProviderError("Enter the model name used by your AI endpoint.")
        if not label:
            label = "OpenAI-compatible service"
    return save_json(AI_SETTINGS_FILE, {
        "provider": provider,
        "provider_name": label or "OpenAI-compatible service",
        "base_url": endpoint,
        "model": selected_model,
    }, directory)


def selected_ai_provider() -> str:
    return load_ai_settings()["provider"]


def _resolve_provider(provider_key: str | None) -> str:
    if not provider_key or provider_key in {"default", "claude_code"}:
        return selected_ai_provider()
    return provider_key


def provider_label(provider_key: str | None = None) -> str:
    provider = _resolve_provider(provider_key)
    if provider == "claude_code":
        return "Claude Code"
    if provider == "openai_compatible":
        return load_ai_settings().get("provider_name") or "OpenAI-compatible service"
    return "AI"


def _is_loopback(host: str | None) -> bool:
    normalized = str(host or "").casefold().rstrip(".")
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def is_local_ai_endpoint(base_url: str) -> bool:
    return _is_loopback(urlsplit(str(base_url or "").strip()).hostname)


def _chat_completions_url(base_url: str) -> str:
    parsed = urlsplit(str(base_url or "").strip())
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AIProviderError("AI endpoint must be a URL without embedded credentials or query parameters.")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and _is_loopback(parsed.hostname)):
        raise AIProviderError("AI endpoints must use HTTPS. HTTP is allowed only for a service on this computer.")
    path = parsed.path.rstrip("/")
    final_path = path if path.endswith("/chat/completions") else path + "/chat/completions"
    return parsed._replace(path=final_path).geturl()


def provider_status(provider_key: str | None = None, *, force: bool = False) -> tuple[bool, str]:
    provider = _resolve_provider(provider_key)
    if provider == "manual":
        return False, ("AI is not set up yet. Install Claude Code (or a free local model such as Ollama) and choose it in "
                       "Setup → Connections. Everything else keeps working without AI.")
    if provider == "claude_code":
        return claude_subscription_status(force=force)
    if provider != "openai_compatible":
        return False, "That AI provider is not supported."
    settings = load_ai_settings()
    try:
        _chat_completions_url(settings.get("base_url", ""))
    except AIProviderError as exc:
        return False, str(exc)
    if not settings.get("model", "").strip():
        return False, "Enter the model name in Connections."
    if _is_loopback(urlsplit(settings["base_url"]).hostname):
        return True, f"{provider_label(provider)} selected on this computer. ApplyPath will check it when you choose an AI action."
    if not provider_api_key("openai_compatible"):
        return False, f"Add an API key for {provider_label(provider)} in Connections."
    return True, f"{provider_label(provider)} is configured. ApplyPath checks the endpoint only when you choose an AI action."


def provider_is_configured(provider_key: str | None = None) -> bool:
    return provider_status(provider_key)[0]


def _generate_openai_compatible(
    *, system_prompt: str, user_content: str, json_schema: dict, max_output_tokens: int, operation: str,
) -> tuple[str, str]:
    settings = load_ai_settings()
    ready, reason = provider_status("openai_compatible")
    if not ready:
        raise AIProviderError(reason)
    endpoint = _chat_completions_url(settings["base_url"])
    key = provider_api_key("openai_compatible") or ""
    schema_instruction = (
        " Return exactly one valid JSON value matching this JSON Schema; do not include Markdown fences or commentary: "
        + json.dumps(json_schema, ensure_ascii=False, separators=(",", ":"))
    )
    payload = json.dumps({
        "model": settings["model"],
        "messages": [
            {"role": "system", "content": system_prompt + schema_instruction},
            {"role": "user", "content": user_content},
        ],
        "max_completion_tokens": max(1, min(int(max_output_tokens or 2048), 16_000)),
    }, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "ApplyPath/0.1"}
    if key:
        headers["Authorization"] = "Bearer " + key
    payload_data = json.loads(payload.decode("utf-8"))
    try:
        timeout = min(max(int(float(os.environ.get("APPLICATION_AUTOPILOT_AI_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))), 1), 900)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    def send(payload_value: dict) -> bytes:
        request = Request(
            endpoint,
            data=json.dumps(payload_value, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with _ai_opener.open(request, timeout=timeout) as response:
            return response.read(10_000_001)

    try:
        try:
            raw = send(payload_data)
        except HTTPError as exc:
            try:
                error_text = exc.read(8_000).decode("utf-8", errors="replace").casefold()
            except OSError:
                error_text = ""
            unsupported_limit_parameter = (
                exc.code == 400
                and "max_completion_tokens" in error_text
                and any(term in error_text for term in ("unsupported", "unknown", "unrecognized", "not allowed", "extra field"))
            )
            if not unsupported_limit_parameter:
                raise
            compatible_payload = dict(payload_data)
            compatible_payload["max_tokens"] = compatible_payload.pop("max_completion_tokens")
            raw = send(compatible_payload)
    except HTTPError as exc:
        raise AIProviderError(f"{provider_label('openai_compatible')} returned HTTP {exc.code} during {operation}. Check the endpoint, model, and API-key permissions.") from None
    except (URLError, TimeoutError, OSError):
        raise AIProviderError(f"Could not reach {provider_label('openai_compatible')} during {operation}. Check the endpoint and local network settings.") from None
    if len(raw) > 10_000_000:
        raise AIProviderError("The AI response exceeded the 10 MB safety limit.")
    try:
        envelope = json.loads(raw.decode("utf-8"))
        choices = envelope.get("choices") if isinstance(envelope, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
    except (UnicodeDecodeError, json.JSONDecodeError, IndexError, AttributeError):
        content = None
        envelope = {}
    if isinstance(content, list):
        content = "".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
    if not isinstance(content, str) or not content.strip():
        raise AIProviderError(f"{provider_label('openai_compatible')} returned no text for {operation}. No result was saved.")
    model = str(envelope.get("model") or settings["model"])[:160] if isinstance(envelope, dict) else settings["model"]
    return content.strip(), model


def _generate_claude_json(
    provider_key: str,
    *,
    system_prompt: str,
    user_content: str,
    schema_name: str,
    json_schema: dict,
    max_output_tokens: int,
    operation: str,
) -> tuple[str, str]:
    """Run a one-shot, tool-disabled Claude Code CLI task using account sign-in."""
    _ = provider_key, schema_name, max_output_tokens
    ready, reason = claude_subscription_status()
    if not ready:
        raise AIProviderError(reason)

    executable = claude_code_path()
    if not executable:
        raise AIProviderError("Claude Code CLI is no longer available on the dashboard PATH. Restart the dashboard after installing it.")
    try:
        timeout_seconds = int(float(os.environ.get("APPLICATION_AUTOPILOT_CLAUDE_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS)))
    except (TypeError, ValueError):
        timeout_seconds = DEFAULT_TIMEOUT_SECONDS
    timeout_seconds = min(max(timeout_seconds, 1), 900)

    arguments = [
        executable,
        "--safe-mode",
        "-p",
        "--no-session-persistence",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(json_schema, ensure_ascii=False, separators=(",", ":")),
        "--max-turns",
        "1",
        "--tools",
        "",
        "--disallowedTools",
        "mcp__*",
        "--append-system-prompt",
        system_prompt,
    ]
    try:
        with tempfile.TemporaryDirectory(prefix="application-autopilot-claude-") as working_directory:
            Path(working_directory).chmod(0o700)
            completed = subprocess.run(
                arguments,
                cwd=working_directory,
                env=_cli_environment(),
                input=user_content,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
    except subprocess.TimeoutExpired:
        raise AIProviderError(f"Claude Code timed out during {operation} after {timeout_seconds} seconds. No result was saved.") from None
    except OSError:
        raise AIProviderError(f"Claude Code could not be started for {operation}. Check the CLI installation and PATH.") from None

    if completed.returncode != 0:
        failure_text = f"{completed.stdout or ''} {completed.stderr or ''}"
        record_call(operation, None, ok=False, error=failure_text or f"exit code {completed.returncode}")
        limit = limit_details(failure_text)
        if limit:
            raise AIProviderError(f"Claude plan limit reached during {operation}" + (f"; it resets {limit['resets_text']}" if limit["resets_text"] else "") + ". No result was saved.")
        raise AIProviderError(f"Claude Code failed during {operation} (exit code {completed.returncode}). No result was saved. Check its sign-in in Connections.")
    stdout = str(completed.stdout or "").strip()
    if not stdout:
        raise AIProviderError(f"Claude Code returned no text for {operation}. No result was saved.")

    response_text = stdout
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        envelope = None
    if isinstance(envelope, dict):
        record_call(operation, envelope, ok=not envelope.get("is_error"))
        if envelope.get("is_error"):
            raise AIProviderError(f"Claude Code reported an error during {operation}. No result was saved.")
        structured = envelope.get("structured_output")
        if isinstance(structured, dict):
            response_text = json.dumps(structured, ensure_ascii=False)
        elif isinstance(envelope.get("result"), str):
            response_text = str(envelope["result"])

    if not response_text.strip():
        raise AIProviderError(f"Claude Code returned no structured result for {operation}. No result was saved.")
    model = str(envelope.get("model") or "Claude Code CLI") if isinstance(envelope, dict) else "Claude Code CLI"
    return response_text, model


def generate_json_text(
    provider_key: str | None,
    *,
    system_prompt: str,
    user_content: str,
    schema_name: str,
    json_schema: dict,
    max_output_tokens: int,
    operation: str,
) -> tuple[str, str]:
    """Use the selected AI provider for one structured, user-invoked task."""
    provider = _resolve_provider(provider_key)
    if provider == "openai_compatible":
        return _generate_openai_compatible(
            system_prompt=system_prompt, user_content=user_content, json_schema=json_schema,
            max_output_tokens=max_output_tokens, operation=operation,
        )
    if provider == "claude_code":
        return _generate_claude_json(
            provider, system_prompt=system_prompt, user_content=user_content, schema_name=schema_name,
            json_schema=json_schema, max_output_tokens=max_output_tokens, operation=operation,
        )
    raise AIProviderError("AI is not set up yet. Choose a provider in Connections or continue with manual workflows.")
