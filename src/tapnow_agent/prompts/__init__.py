"""Layered system prompt builder; rendered full text and SHA-256 go into every trace."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tapnow_agent.config import AS_OF_DATE, DATA_END, DATA_START

PROMPT_DIR = Path(__file__).parent
DEFAULT_PROMPT_VERSION = "system_v1"


@dataclass(frozen=True)
class PromptBuilder:
    """Four-slot prompt assembly: invariants, runtime snapshot, output contract, optional memory."""

    role_and_invariants: str
    runtime_environment: str
    protocol_and_contract: str
    workspace_context: str | None = None

    @classmethod
    def from_version(
        cls,
        version: str = DEFAULT_PROMPT_VERSION,
        *,
        as_of_date: str = AS_OF_DATE,
        data_start: str = DATA_START,
        data_end: str = DATA_END,
        workspace_context: str | None = None,
    ) -> PromptBuilder:
        raw = (PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8").strip()
        rendered = (
            raw.replace("{as_of_date}", as_of_date)
            .replace("{data_start}", data_start)
            .replace("{data_end}", data_end)
        )
        role_part, env_part, contract_part = _split_layers(rendered)
        return cls(
            role_and_invariants=role_part,
            runtime_environment=env_part,
            protocol_and_contract=contract_part,
            workspace_context=workspace_context.strip() if workspace_context else None,
        )

    def render(self) -> str:
        blocks = [
            self.role_and_invariants,
            self.runtime_environment,
            self.protocol_and_contract,
        ]
        if self.workspace_context:
            blocks.append(f"## 会话外部参考上下文\n\n{self.workspace_context}")
        return "\n\n".join(b for b in blocks if b).strip()


def _split_layers(markdown: str) -> tuple[str, str, str]:
    """Split versioned markdown into (role, runtime_environment, protocol_and_contract) slots."""
    env_marker = "## 时间基准"
    work_marker = "## 工作方式"
    if env_marker in markdown and work_marker in markdown:
        role, rest = markdown.split(env_marker, 1)
        env, contract = rest.split(work_marker, 1)
        return role.strip(), f"{env_marker}{env}".strip(), f"{work_marker}{contract}".strip()
    return markdown, "", ""


def load_system_prompt(
    version: str = DEFAULT_PROMPT_VERSION,
    *,
    workspace_context: str | None = None,
) -> str:
    return PromptBuilder.from_version(version, workspace_context=workspace_context).render()
