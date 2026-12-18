"""Works out which run options LiteLLM drops from a call, per model.

harbor always sets `drop_params`, so LiteLLM silently removes parameters the model does not
accept. The screen warns ahead by asking the runner's LiteLLM version; no model is called.
"""

import logging
from importlib.metadata import version
from typing import Any

from studio.services.runs import Runtime

logger = logging.getLogger(__name__)

# The LiteLLM version the runner installs. The runner image and this server pin the same version
# (`harbor/test_runtime_table.py` checks it).
LITELLM_VERSION = "1.111.1"


def option_drops(
    runtime: Runtime, model_names: dict[str, str], options: dict[str, Any]
) -> dict[str, list[str]]:
    """Option names LiteLLM drops from the call, per model.

    `model_names` maps each submitted model to its job.yaml name, which LiteLLM receives. An option
    is dropped when the result with it equals the result without it, so renamed options count as
    kept. Models that cannot be checked give an empty list.
    """
    # Importing LiteLLM is heavy and adds filters to loggers, so it is loaded on first use, not at
    # app startup.
    import litellm
    from litellm.utils import get_optional_params

    checked = {o.name for o in runtime.options if o.via_litellm}
    chosen = {name: value for name, value in options.items() if name in checked}
    drops: dict[str, list[str]] = {}
    for submitted, sent in model_names.items():
        drops[submitted] = []
        try:
            model, provider, _, _ = litellm.get_llm_provider(sent)
            base = get_optional_params(model=model, custom_llm_provider=provider, drop_params=True)
        except Exception:  # noqa: BLE001 - no warning for models LiteLLM does not know
            logger.info("option drops not computed for %s", sent, exc_info=True)
            continue
        # Check each option separately, so one value raising keeps the model's other warnings.
        for name, value in chosen.items():
            try:
                with_option = get_optional_params(
                    model=model, custom_llm_provider=provider, drop_params=True, **{name: value}
                )
            except Exception:  # noqa: BLE001 - no warning for values that cannot be checked
                logger.info("option drop of %s not computed for %s", name, sent, exc_info=True)
                continue
            if with_option == base:
                drops[submitted].append(name)
    return drops


def installed_litellm_version() -> str:
    """The LiteLLM version installed on this server. A test compares it with `LITELLM_VERSION`."""
    return version("litellm")
