"""
Provider-agnostic LLM client for the Infoflow pipeline.

Two providers are supported behind one ``generate()`` method:

* ``openai``   - OpenAI Responses API, used exactly as the pipeline used it
                 before this abstraction existed (``responses.create`` with
                 ``truncation="disabled"`` and ``output_text``).
* ``deepseek`` - DeepSeek Chat Completions API (OpenAI-compatible SDK pointed
                 at ``https://api.deepseek.com``). Configuration mirrors the
                 reference extractor: temperature 0, reasoning disabled, and
                 ``response_format={"type": "json_object"}`` only on the stages
                 that actually return a single JSON object.

Stages keep their own response parsers; this module only owns the network call
and the small per-provider differences in how a text payload is requested and
read back.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from infoflow_pipeline.config import WorkflowConfig


OPENAI_PROVIDER = "openai"
DEEPSEEK_PROVIDER = "deepseek"
SUPPORTED_PROVIDERS = (OPENAI_PROVIDER, DEEPSEEK_PROVIDER)

# DeepSeek call defaults, kept in line with the reference entity extractor.
DEEPSEEK_TEMPERATURE = 0.0
DEEPSEEK_MAX_TOKENS = 22_000
DEEPSEEK_THINKING_ENABLED = {"type": "enabled"}
DEEPSEEK_THINKING_DISABLED = {"type": "disabled"}
DEEPSEEK_TIMEOUT_SECONDS = 180

_JSON_SYSTEM_MESSAGE = (
    "Return a single valid JSON object only. "
    "Do not use markdown fences and do not add any prose outside the JSON."
)


class LLMClient:
    """Thin wrapper over an OpenAI-compatible client with a uniform call."""

    def __init__(self, provider: str, *, api_key: str | None, base_url: str) -> None:
        if provider not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Unsupported LLM provider {provider!r}; expected one of {SUPPORTED_PROVIDERS}."
            )
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise RuntimeError(
                "The OpenAI SDK is not installed. Install it with: pip install openai"
            ) from exc

        self.provider = provider
        self._client = (
            OpenAI(api_key=api_key, base_url=base_url)
            if api_key
            else OpenAI(base_url=base_url)
        )

    def generate(
        self,
        prompt: str,
        model: str,
        *,
        json_mode: bool = False,
        thinking: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        """Run one completion for ``prompt`` and return the raw text payload.

        ``json_mode``, ``thinking`` and ``max_tokens`` only affect the DeepSeek
        path; the OpenAI Responses path is unchanged and ignores them:

        * ``json_mode``  - enables the ``json_object`` response format for stages
          whose output is a single JSON object.
        * ``thinking``   - enables DeepSeek's reasoning phase (default disabled).
        * ``max_tokens`` - overrides the default DeepSeek output-token cap.
        """
        if self.provider == OPENAI_PROVIDER:
            response = self._client.responses.create(
                model=model,
                input=prompt,
                truncation="disabled",
            )
            return getattr(response, "output_text", "") or ""

        return self._deepseek_generate(
            prompt,
            model,
            json_mode=json_mode,
            thinking=thinking,
            max_tokens=max_tokens,
        )

    def _deepseek_generate(
        self,
        prompt: str,
        model: str,
        *,
        json_mode: bool,
        thinking: bool,
        max_tokens: int | None,
    ) -> str:
        messages: list[dict[str, str]] = []
        if json_mode:
            messages.append({"role": "system", "content": _JSON_SYSTEM_MESSAGE})
        messages.append({"role": "user", "content": prompt})

        thinking_mode = DEEPSEEK_THINKING_ENABLED if thinking else DEEPSEEK_THINKING_DISABLED
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": DEEPSEEK_TEMPERATURE,
            "max_tokens": max_tokens or DEEPSEEK_MAX_TOKENS,
            "extra_body": {"thinking": thinking_mode},
            "timeout": DEEPSEEK_TIMEOUT_SECONDS,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        response = self._client.chat.completions.create(**kwargs)
        choices = getattr(response, "choices", None) or []
        if not choices:
            raise RuntimeError("DeepSeek response did not include any choices.")
        message = getattr(choices[0], "message", None)
        content = getattr(message, "content", None) if message is not None else None
        return content or ""


def build_llm_client(config: "WorkflowConfig") -> LLMClient:
    """Construct an :class:`LLMClient` for the provider selected on ``config``."""
    provider = getattr(config, "provider", OPENAI_PROVIDER)
    if provider == DEEPSEEK_PROVIDER:
        api_key = config.providers.deepseek_api_key.resolve("DeepSeek API key")
        return LLMClient(
            DEEPSEEK_PROVIDER,
            api_key=api_key,
            base_url=config.providers.deepseek_base_url,
        )

    api_key = config.providers.openai_api_key.resolve_optional()
    return LLMClient(
        OPENAI_PROVIDER,
        api_key=api_key,
        base_url=config.providers.openai_base_url,
    )
