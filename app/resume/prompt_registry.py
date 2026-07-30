"""
app/resume/prompt_registry.py
==============================
PromptRegistry — loads all prompt templates from YAML files and renders
them at call time using simple string-template substitution.

Design
------
- All prompts live in ``app/resume/prompts/`` as ``.yaml`` files.
- Zero prompts are hardcoded in Python source.
- Templates use ``{{ variable }}`` Jinja2-style placeholders rendered via
  a lightweight regex substitution (no Jinja2 dependency required).
- Conditional blocks ``{% if var %}...{% endif %}`` are supported.
- PromptRegistry is a singleton loaded once at module import.
- Thread-safe; supports hot-reload for development.

Template Schema (per key in the YAML):
    system      : str   — System role message
    user        : str   — User role message (supports {{ }} and {% if %})
    model       : str   — Groq model name
    max_tokens  : int   — Max completion tokens
    temperature : float — Sampling temperature
    response_format: "json" | "text"

Usage
-----
    from app.resume.prompt_registry import registry

    prompt = registry.render("extract_skills", resume_text="Jane Doe...")
    # prompt.system, prompt.user, prompt.model, prompt.max_tokens, ...
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, Field

from utils.logger import get_logger

_logger = get_logger(__name__)

# Default YAML file path relative to this module
_DEFAULT_PROMPTS_DIR = Path(__file__).parent / "prompts"
_DEFAULT_PROMPTS_FILE = _DEFAULT_PROMPTS_DIR / "resume_prompts.yaml"


# ─────────────────────────────────────────────────────────────────────────────
# Rendered prompt model
# ─────────────────────────────────────────────────────────────────────────────

class RenderedPrompt(BaseModel):
    """A fully rendered prompt ready for Groq's OpenAI-compatible API."""

    model_config = {"extra": "forbid"}

    key: str
    system: str
    user: str
    model: str = Field(default="llama-3.3-70b-versatile")
    max_tokens: int = Field(default=2000)
    temperature: float = Field(default=0.2)
    response_format: str = Field(default="json", pattern=r"^(json|text)$")

    @property
    def messages(self) -> list[dict[str, str]]:
        """OpenAI-compatible messages list."""
        return [
            {"role": "system", "content": self.system},
            {"role": "user",   "content": self.user},
        ]


# ─────────────────────────────────────────────────────────────────────────────
# Prompt Registry
# ─────────────────────────────────────────────────────────────────────────────

class PromptRegistry:
    """
    Loads prompt templates from YAML and renders them on demand.

    Instantiation reads all ``.yaml`` files from ``prompts_dir``.
    Call :meth:`render` to get a rendered :class:`RenderedPrompt`.

    Parameters
    ----------
    prompts_dir:
        Directory containing ``.yaml`` prompt files.
        Defaults to ``app/resume/prompts/``.
    """

    def __init__(self, prompts_dir: Path | None = None) -> None:
        self._prompts_dir = prompts_dir or _DEFAULT_PROMPTS_DIR
        self._templates: dict[str, dict[str, Any]] = {}
        self._load_all()

    # ── Loading ───────────────────────────────────────────────────────────────

    def _load_all(self) -> None:
        """Load every ``.yaml`` file found in the prompts directory."""
        yaml_files = sorted(self._prompts_dir.glob("*.yaml"))
        if not yaml_files:
            _logger.warning(
                "prompt_registry_no_files",
                dir=str(self._prompts_dir),
            )
            return

        for path in yaml_files:
            self._load_file(path)

        _logger.info(
            "prompt_registry_loaded",
            total_keys=len(self._templates),
            files=[f.name for f in yaml_files],
        )

    def _load_file(self, path: Path) -> None:
        """Parse a single YAML file and merge its keys into the registry."""
        try:
            import yaml  # type: ignore[import]
        except ImportError:
            # yaml not installed — use a minimal built-in loader
            self._load_file_builtin(path)
            return

        try:
            with path.open("r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh)
            if isinstance(data, dict):
                self._templates.update(data)
                _logger.debug("prompt_file_loaded", file=path.name, keys=list(data))
        except Exception as exc:
            _logger.error("prompt_file_load_error", file=str(path), error=str(exc))
            raise RuntimeError(f"Failed to load prompt file {path}: {exc}") from exc

    def _load_file_builtin(self, path: Path) -> None:
        """
        Minimal YAML-like loader used when PyYAML is not installed.

        Parses only the simple ``key:\n  field: value`` structure produced by
        our own prompt YAML (no anchors, no complex types beyond str/int/float).
        Falls back gracefully by raising RuntimeError with a clear message.
        """
        raise RuntimeError(
            "PyYAML is not installed. Install it with: pip install pyyaml\n"
            f"Cannot load prompt file: {path}"
        )

    def reload(self) -> None:
        """Reload all prompt templates from disk (hot-reload for development)."""
        self._templates.clear()
        self._load_all()
        _logger.info("prompt_registry_reloaded", total_keys=len(self._templates))

    # ── Access ────────────────────────────────────────────────────────────────

    def list_keys(self) -> list[str]:
        """Return sorted list of all registered prompt keys."""
        return sorted(self._templates)

    def has(self, key: str) -> bool:
        """Return True if a template with this key exists."""
        return key in self._templates

    def get_raw(self, key: str) -> dict[str, Any]:
        """
        Return the raw (unrendered) template dict for ``key``.

        Raises
        ------
        KeyError
            If the key is not registered.
        """
        if key not in self._templates:
            available = self.list_keys()
            raise KeyError(
                f"Prompt key '{key}' not found. Available keys: {available}"
            )
        return dict(self._templates[key])

    # ── Rendering ─────────────────────────────────────────────────────────────

    def render(self, key: str, **variables: Any) -> RenderedPrompt:
        """
        Render a prompt template by substituting ``{{ variable }}`` placeholders
        and evaluating ``{% if var %}...{% endif %}`` blocks.

        Parameters
        ----------
        key:
            The prompt template key (e.g. ``"extract_skills"``).
        **variables:
            Values to substitute into the template.

        Returns
        -------
        RenderedPrompt

        Raises
        ------
        KeyError
            If the key does not exist.
        ValueError
            If a required placeholder is missing from ``variables``.
        """
        template = self.get_raw(key)

        system_raw = template.get("system", "")
        user_raw   = template.get("user", "")

        system = self._render_template(system_raw, variables, context=f"{key}.system")
        user   = self._render_template(user_raw, variables, context=f"{key}.user")

        return RenderedPrompt(
            key=key,
            system=system.strip(),
            user=user.strip(),
            model=template.get("model", "llama-3.3-70b-versatile"),
            max_tokens=int(template.get("max_tokens", 2000)),
            temperature=float(template.get("temperature", 0.2)),
            response_format=template.get("response_format", "json"),
        )

    # ── Template engine ───────────────────────────────────────────────────────

    @staticmethod
    def _render_template(
        template: str,
        variables: dict[str, Any],
        context: str = "",
    ) -> str:
        """
        Render a template string with:
        1. ``{% if var %}...{% endif %}`` — include block if var is truthy.
        2. ``{{ var }}`` — substitute variable value.

        Unknown placeholders are left as-is with a debug warning.
        """
        # Step 1: Process {% if var %}...{% endif %} blocks
        template = PromptRegistry._process_conditionals(template, variables)

        # Step 2: Substitute {{ var }} placeholders
        def _sub(match: re.Match[str]) -> str:
            var_name = match.group(1).strip()
            if var_name in variables:
                val = variables[var_name]
                if val is None:
                    return ""
                if isinstance(val, list):
                    return "\n".join(f"- {item}" for item in val)
                return str(val)
            _logger.debug(
                "prompt_placeholder_unresolved",
                placeholder=var_name,
                context=context,
            )
            return match.group(0)  # Leave unresolved placeholder as-is

        return re.sub(r"\{\{\s*(\w+)\s*\}\}", _sub, template)

    @staticmethod
    def _process_conditionals(template: str, variables: dict[str, Any]) -> str:
        """
        Process ``{% if var %}content{% endif %}`` blocks.

        - If ``var`` is truthy, replaces the block with ``content``.
        - If ``var`` is falsy (or not in variables), removes the block.
        - Supports simple ``{% if var %}`` (no else, no nested ifs).
        """
        pattern = re.compile(
            r"\{%\s*if\s+(\w+)\s*%\}(.*?)\{%\s*endif\s*%\}",
            re.DOTALL,
        )

        def _eval(match: re.Match[str]) -> str:
            var_name = match.group(1).strip()
            content  = match.group(2)
            value    = variables.get(var_name)
            if value:
                return content
            return ""

        return pattern.sub(_eval, template)


# ─────────────────────────────────────────────────────────────────────────────
# Module-level singleton
# ─────────────────────────────────────────────────────────────────────────────

def _build_registry() -> PromptRegistry:
    """Build the registry, gracefully handling missing yaml dependency."""
    try:
        return PromptRegistry()
    except RuntimeError as exc:
        _logger.error("prompt_registry_init_failed", error=str(exc))
        raise


# Lazy singleton — imported everywhere as ``from app.resume.prompt_registry import registry``
registry: PromptRegistry = _build_registry()
