from typing import List
from .base import BaseAgent
from .prompts import CONTEXT_SYSTEM_PROMPT, CONTEXT_USER_PROMPT
from .prompts_v2 import CONTEXT_V2_SYSTEM_PROMPT, CONTEXT_V2_USER_PROMPT

class ContextAgent(BaseAgent):
    """
    Agent responsible for determining contextual meaning to reduce false positives.
    """

    def __init__(self):
        super().__init__(
            agent_name="Context Agent",
            system_prompt_template=CONTEXT_SYSTEM_PROMPT,
            user_prompt_template=CONTEXT_USER_PROMPT,
            v2_system_prompt_template=CONTEXT_V2_SYSTEM_PROMPT,
            v2_user_prompt_template=CONTEXT_V2_USER_PROMPT,
        )

    def get_v2_labels(self) -> List[str]:
        return self.get_labels() + [
            "insufficient context / unknown",
            "quoted or fictional dialogue",
        ]

    def get_labels(self) -> List[str]:
        return [
            "sarcasm",
            "humour",
            "romantic conversation",
            "parent-child conversation",
            "support message",
            "genuine concern",
            "formal / standard communication",
            "suspicious / adversarial"
        ]
