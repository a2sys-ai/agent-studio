"""Model class imported by mini-swe-agent's own python inside the container.

Picked through `model.model_class` in regular runs and forks alike. It imports `minisweagent`,
so the host never imports it.

Unlike `LitellmModel`, it drops `provider_specific_fields` from the outgoing copy, which some
routers reject with a 400 `non-canonical field`. The saved history keeps it.
"""

from minisweagent.models.litellm_model import LitellmModel


class CanonicalLitellmModel(LitellmModel):
    def _prepare_messages_for_api(self, messages: list[dict]) -> list[dict]:
        return super()._prepare_messages_for_api(
            [{k: v for k, v in m.items() if k != "provider_specific_fields"} for m in messages]
        )
