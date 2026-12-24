"""Appels à Claude : recherche web (texte libre) puis mise en forme JSON validée par Pydantic.

On sépare les deux étapes : la recherche web produit un texte avec ses sources, puis un
second appel sans outil le convertit dans le schéma demandé (sortie structurée stricte).
"""
from __future__ import annotations

import copy
import json
import logging
from typing import Protocol, TypeVar

from pydantic import BaseModel

from .config import settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_TOOLS = [
    {"type": "web_search_20260318", "name": "web_search", "max_uses": 12},
    {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 12},
]


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    def research(self, system: str, prompt: str) -> str: ...

    def structured(self, system: str, prompt: str, schema: type[T]) -> T: ...


def strict_schema(model: type[BaseModel]) -> dict:
    """Schéma JSON compatible avec les sorties structurées strictes."""
    schema = copy.deepcopy(model.model_json_schema())

    def walk(node):
        if isinstance(node, dict):
            node.pop("default", None)
            node.pop("title", None)
            if node.get("type") == "object" and "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node["properties"].keys())
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


def _text(content) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", "") == "text").strip()


class ClaudeLLM:
    def __init__(self, model: str | None = None, effort: str = "medium"):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.model = model or settings.model
        self.effort = effort

    def _create(self, *, system: str, messages: list, tools=None, output_format=None, effort=None):
        output_config = {"effort": effort or self.effort}
        if output_format:
            output_config["format"] = output_format
        kwargs = dict(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config=output_config,
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        if tools:
            kwargs["tools"] = tools
        try:
            return self.client.beta.messages.create(**kwargs)
        except self._anthropic.RateLimitError as e:
            raise LLMError("Limite de débit de l'API Claude atteinte, réessaie plus tard.") from e
        except self._anthropic.AuthenticationError as e:
            raise LLMError("Clé API Claude invalide ou absente (ANTHROPIC_API_KEY).") from e
        except self._anthropic.APIStatusError as e:
            raise LLMError(f"Erreur de l'API Claude ({e.status_code}) : {e.message}") from e
        except self._anthropic.APIConnectionError as e:
            raise LLMError("Impossible de joindre l'API Claude (réseau).") from e

    def research(self, system: str, prompt: str) -> str:
        messages = [{"role": "user", "content": prompt}]
        for _ in range(6):
            resp = self._create(system=system, messages=messages, tools=WEB_TOOLS, effort="high")
            if resp.stop_reason == "refusal":
                raise LLMError("Claude a refusé la demande de recherche.")
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            return _text(resp.content)
        return _text(resp.content)

    def structured(self, system: str, prompt: str, schema: type[T]) -> T:
        resp = self._create(
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_format={"type": "json_schema", "schema": strict_schema(schema)},
        )
        if resp.stop_reason == "refusal":
            raise LLMError("Claude a refusé la demande.")
        if resp.stop_reason == "max_tokens":
            raise LLMError("Réponse de Claude tronquée (max_tokens).")
        text = _text(resp.content)
        try:
            return schema.model_validate_json(text)
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"Réponse JSON invalide : {e}") from e


_llm: LLM | None = None


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = ClaudeLLM()
    return _llm


def set_llm(llm: LLM | None) -> None:
    """Pour les tests : remplace le client Claude par un faux."""
    global _llm
    _llm = llm


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)
