"""The safety check every staff update passes before Ada learns it (spec 2).

    UpdateRules (length, blocklist, prompt-injection patterns)  ->  Llama Guard (user turn)

Same policy file and the same guard model as visitor input. Differences, on purpose:
  * contacts are not a block here: they were already stripped (strip_unlisted), so staff
    get the update with a note instead of a rejection;
  * no crisis rule: "mental health workshop Thursday" is news, not a visitor at risk;
  * a longer timeout: staff can wait a few seconds, and the guard may be cold.
Any error or timeout rejects the update (fail safe), exactly like the visitor path.
"""

from __future__ import annotations

from app.config import Settings
from app.guards.chain import GuardChain
from app.guards.llama_guard import LlamaGuard
from app.guards.normalize import normalize
from app.guards.policy import GuardPolicy
from app.guards.rules import _blocklisted
from app.interfaces import Guard, GuardResult, Message, Role
from app.ollama_client import OllamaClient

ALLOW = GuardResult(True)


class UpdateRules:
    name = "update-rules"

    def __init__(self, policy: GuardPolicy, max_chars: int) -> None:
        self.policy = policy
        self.max_chars = max_chars

    async def check(
        self, text: str, role: Role = "user", context: list[Message] | None = None
    ) -> GuardResult:
        if len(text) > self.max_chars:
            return GuardResult(False, "too_long", f"{len(text)} chars > {self.max_chars}")
        norm = normalize(text)
        if word := _blocklisted(self.policy, norm):
            return GuardResult(False, "blocklist", f"blocklisted term ({len(word)} chars)")
        for rx in self.policy.injection_patterns:
            if m := rx.search(norm):
                return GuardResult(False, "injection", f"pattern matched: {m.group(0)[:60]!r}")
        return ALLOW


def build_update_guard(
    settings: Settings, client: OllamaClient, model: Guard | None = None
) -> GuardChain:
    policy = GuardPolicy.load(
        settings.content_path(settings.guard_policy_file),
        settings.content_path(settings.guard_blocklist_local_file),
    )
    return GuardChain(
        "input",
        UpdateRules(policy, settings.update_max_chars),
        model or LlamaGuard(client, settings),
        policy,
        settings.slack_guard_timeout_s,
    )
