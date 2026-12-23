"""The screen picks an error's text from the language files by its code (`errorText` in
`frontend/src/api/client.ts`). The English text must stay the server's own sentence, so moving a
sentence to the language files does not change what the English screen says."""

import inspect
import json
import re
from pathlib import Path

import pytest

from studio.api import api_keys, catalog, deps, tasks
from studio.models import compare_report
from studio.models.access import Action
from studio.password_auth import hashing, router, service
from studio.services import (
    access,
    agents,
    api_tokens,
    compare,
    compare_reports,
    execution_clusters,
    experiments,
    github_app,
    latest_versions,
    rollouts,
    run_access,
    runs,
    task_sets,
    users,
)
from studio.services import api_keys as stored_keys

LOCALES = Path(__file__).parents[4] / "frontend" / "src" / "locales"

# The values a sentence carries go in as `{{name}}`, the same name the error sends in `params`.
SENTENCES = {
    "sign_in_refused": service.SIGN_IN_REFUSED,
    "too_many_attempts": service.LOCKED,
    "wrong_current_password": service.WRONG_CURRENT_PASSWORD,
    "not_a_password_account": service.NOT_A_PASSWORD_ACCOUNT,
    "password_account_only": router.PASSWORD_ACCOUNT_ONLY,
    "no_token_for_password": router.NO_TOKEN,
    "admin_only": router.ADMIN_ONLY,
    "use_change_password": service.USE_CHANGE_PASSWORD,
    "user_not_found": service.USER_NOT_FOUND,
    "not_a_password_target": service.NOT_A_PASSWORD_TARGET,
    "email_taken": service.EMAIL_TAKEN,
    "email_invalid": service.EMAIL_INVALID,
    "name_invalid": service.NAME_INVALID,
    "password_too_short": hashing.PASSWORD_TOO_SHORT,
    "password_too_long": hashing.PASSWORD_TOO_LONG,
    "password_is_email": hashing.PASSWORD_IS_EMAIL,
    "sign_up_refused": service.SIGN_UP_REFUSED,
    "email_domain": service._email_domain_error("{{domain}}").args[0],
    "sign_up_off": router.SIGN_UP_OFF,
    "api_key_rejected": api_keys.KEY_REJECTED,
    "provider_unavailable": api_keys.PROVIDER_UNAVAILABLE,
    "base_url_required": api_keys.BASE_URL_REQUIRED,
    "api_key_not_found": api_keys.API_KEY_NOT_FOUND,
    "api_key_required": api_keys.API_KEY_REQUIRED,
    "provider_taken": api_keys.PROVIDER_TAKEN,
    "account_email_required": api_keys.ACCOUNT_EMAIL_REQUIRED,
    "invalid_base_url": api_keys.INVALID_BASE_URL,
    "private_base_url": api_keys.PRIVATE_BASE_URL,
    "unknown_agent": runs.UNKNOWN_AGENT,
    "dataset_source_unknown": runs.DATASET_SOURCE_UNKNOWN,
    "agent_not_in_experiment": runs.AGENT_NOT_IN_EXPERIMENT,
    "agent_archived": runs.ARCHIVED_AGENT,
    "task_network_unknown": runs.TASK_NETWORK_UNKNOWN,
    "dataset_image_missing": runs.DATASET_IMAGE_MISSING.format(tasks="{{tasks}}"),
    "unknown_package_version": runs.UNKNOWN_PACKAGE_VERSION.format(
        dataset="{{dataset}}", version="{{version}}"
    ),
    "model_host_missing": runs.MODEL_HOST_MISSING,
    "model_host_not_openable": runs.MODEL_HOST_OFFICIAL,
    "model_host_trailing_dot": runs.MODEL_HOST_TRAILING_DOT,
    "model_host_unresolved": runs.MODEL_HOST_UNRESOLVED.format(host="{{host}}"),
    "key_endpoint_missing": runs.NO_ENDPOINT_FOR_KEY,
    "endpoint_not_openai_compatible": runs.ANTHROPIC_OWN_API,
    "over_capacity": runs.OVER_CAPACITY.format(available="{{available}}"),
    "verifier_model_unused": runs.VERIFIER_MODEL_UNUSED,
    "verifier_model_invalid": runs.VERIFIER_MODEL_INVALID,
    "no_studio_verifier_key": runs.NO_STUDIO_VERIFIER_KEY,
    "no_studio_verifier_model": runs.NO_STUDIO_VERIFIER_MODEL,
    "no_api_key": runs.NO_API_KEY,
    "submission_target_gone": runs.SUBMISSION_TARGET_GONE,
    "commit_required": runs.COMMIT_REQUIRED,
    "commit_not_applicable": runs.COMMIT_NOT_APPLICABLE,
    "version_required": runs.VERSION_REQUIRED,
    "version_not_applicable": runs.VERSION_NOT_APPLICABLE,
    "log_level_not_applicable": runs.LOG_LEVEL_NOT_APPLICABLE,
    "selection_not_applicable": runs.SELECTION_NOT_APPLICABLE,
    "config_specs_not_applicable": runs.CONFIG_SPECS_NOT_APPLICABLE,
    "agent_options_with_config_specs": runs.AGENT_OPTIONS_WITH_CONFIG_SPECS,
    "commit_or_branch_not_found": runs.COMMIT_OR_BRANCH_NOT_FOUND,
    "github_unavailable": runs.GITHUB_UNAVAILABLE,
    "commit_off_branch": runs.COMMIT_OFF_BRANCH.format(branch="{{branch}}"),
    "unknown_task_set": runs.UNKNOWN_TASK_SET,
    "variant_not_found": runs.VARIANT_NOT_FOUND,
    "repeats_full": runs.REPEATS_FULL,
    "sign_in_required": deps.SIGN_IN_REQUIRED,
    "viewer_cannot_write": deps.VIEWER_CANNOT_WRITE,
    "dataset_admin_only": deps.DATASET_ADMIN_ONLY,
    "models_unavailable": catalog.MODELS_UNAVAILABLE,
    "stored_api_key_rejected": catalog.KEY_REJECTED,
    "registry_unavailable": catalog.REGISTRY_UNAVAILABLE,
    "dataset_version_not_found": catalog.DATASET_NOT_FOUND,
    "registry_not_pinnable": catalog.REGISTRY_NOT_PINNABLE,
    "version_not_found": catalog.VERSION_NOT_FOUND,
    "task_definition_unavailable": tasks.DEFINITION_UNAVAILABLE,
    "github_rate_limited_without_token": tasks.GITHUB_RATE_LIMITED_WITHOUT_TOKEN,
    "unknown_time_zone": "Unknown time zone: {{name}}. Use an IANA name such as UTC.",
    "unknown_runtime": agents.UNKNOWN_RUNTIME,
    "repo_required": agents.REPO_REQUIRED,
    "repo_not_applicable": agents.REPO_NOT_APPLICABLE,
    "entry_file_not_applicable": agents.ENTRY_FILE_NOT_APPLICABLE,
    "repo_or_branch_not_found": agents.REPO_OR_BRANCH_NOT_FOUND,
    "agent_already_added": agents.ALREADY_ADDED,
    "agent_archived_in_experiment": agents.ARCHIVED_IN_EXPERIMENT,
    "agent_not_found": agents.AGENT_NOT_FOUND,
    "some_agents_refused": agents.SOME_AGENTS_REFUSED,
    "agent_has_unfinished_runs": agents.UNFINISHED_RUNS,
    "agent_name_taken": agents.DUPLICATE_NAME,
    "trial_has_no_trace": "This trial has no Trace.",
    "span_not_found": (
        "This span could not be found in the Trace. Reload the page and open it again."
    ),
    "run_not_found": runs.RUN_NOT_FOUND,
    "no_token_for_token": api_tokens.TOKEN_CANNOT_CREATE_TOKEN,
    "too_many_tokens": api_tokens.TOO_MANY_TOKENS,
    "token_name_taken": api_tokens.DUPLICATE_TOKEN,
    "token_not_found": api_tokens.TOKEN_NOT_FOUND,
    "task_set_not_found": task_sets.TASK_SET_NOT_FOUND,
    "task_set_locked": task_sets.LOCKED,
    "task_set_archived": task_sets.ARCHIVED_CANNOT_PUBLISH,
    "task_set_in_use": task_sets.DELETE_REFUSED,
    "task_set_name_taken": task_sets.DUPLICATE_NAME,
    "user_list_admin_only": users.LIST_ADMIN_ONLY,
    "no_token_for_roles": users.TOKEN_CANNOT_MANAGE_USERS,
    "role_admin_only": users.ADMIN_ONLY,
    "unknown_cluster": execution_clusters.UNKNOWN_CLUSTER,
    "unknown_cluster_choice": execution_clusters.UNKNOWN_CLUSTER_CHOICE,
    "no_such_user": users.USER_NOT_FOUND,
    "last_admin": users.LAST_ADMIN,
    "delete_user_admin_only": users.DELETE_ADMIN_ONLY,
    "cannot_delete_yourself": users.CANNOT_DELETE_YOURSELF,
    "cannot_delete_last_admin": users.CANNOT_DELETE_LAST_ADMIN,
    "github_app_not_configured": github_app.NOT_CONFIGURED,
    "viewer_cannot_rate": "A Viewer cannot leave a rating. Ask an Admin to change the role.",
    "only_editors_run": access.REASONS[Action.RUN],
    "only_editors_edit": access.REASONS[Action.EDIT],
    "only_editors_delete_run": access.REASONS[Action.DELETE_RUN],
    "only_owner_sets_credential": access.REASONS[Action.SET_CREDENTIAL],
    "only_owner_deletes": access.REASONS[Action.DELETE],
    "only_owner_manages_access": access.REASONS[Action.MANAGE_ACCESS],
    "only_owner_transfers": access.REASONS[Action.TRANSFER],
    "no_token_for_owner": access.TOKEN_CANNOT_TRANSFER,
    "too_many_editors": access.TOO_MANY_EDITORS,
    "editor_is_owner": "{{email}}: The Owner does not need to be added to Editors.",
    "editor_never_signed_in": (
        "{{email}}: This account has never signed in. Ask the account's user to sign in first."
    ),
    "editor_is_viewer": "{{email}}: A Viewer cannot edit. Change their role first.",
    "already_owner": access.ALREADY_OWNER,
    "owner_never_signed_in": access.OWNER_NOT_SIGNED_IN,
    "owner_is_viewer": access.OWNER_IS_VIEWER,
    "compare_report_not_found": compare_reports.REPORT_NOT_FOUND,
    "base_group_out_of_range": compare_report.BASE_GROUP_OUT_OF_RANGE,
    "mixed_batch": compare.MIXED_BATCH,
    "viewer_cannot_create_experiment": experiments.VIEWER_CANNOT_CREATE,
    "experiment_not_found": experiments.EXPERIMENT_NOT_FOUND,
    "experiment_has_unfinished_runs": experiments.UNFINISHED_RUNS,
    "experiment_name_taken": experiments.DUPLICATE_NAME,
    "latest_version_unavailable": latest_versions.LATEST_VERSION_UNAVAILABLE.format(
        runtime="{{runtime}}"
    ),
    "no_stored_key": stored_keys.API_KEY_NOT_FOUND,
    "rollout_not_found": rollouts.ROLLOUT_NOT_FOUND,
    "no_rollout_yet": rollouts.NOT_YET_REGISTERED,
    "no_trajectory_to_fork": rollouts.NOT_REGISTERED,
    "run_already_finished": runs.ALREADY_FINISHED,
    "nothing_to_stop": runs.NOTHING_TO_STOP,
    "problem_not_found": runs.NO_SUCH_PROBLEM,
    "no_artifacts": runs.NO_ARTIFACTS,
    "storage_unavailable": runs.GCS_UNAVAILABLE,
    "trace_storage_unavailable": runs.GCS_TRACE_UNAVAILABLE,
    "trial_file_not_found": runs.NO_SUCH_TRIAL_FILE.format(path="{{path}}"),
    "agent_option_invalid": runs.AGENT_OPTION_INVALID.format(options="{{options}}"),
    "agent_options_not_applicable": runs.AGENT_OPTIONS_NOT_APPLICABLE.format(
        options="{{options}}", version="{{version}}"
    ),
    "agent_options_too_long": runs.AGENT_OPTIONS_TOO_LONG.format(max="{{max}}"),
    "repeat_without_agent": runs.REPEAT_NOT_REPRODUCIBLE.format(
        reasons="it has no registered agent"
    ),
    "repeat_not_reproducible": runs.REPEAT_NOT_REPRODUCIBLE.format(reasons="{{reasons}}"),
    "too_many_trials_to_download": (
        "This run has {{count}} trials, more than the {{max}} a single download allows. "
        "Download the data for each task separately."
    ),
    "too_many_repeat_trials_to_download": (
        "This run has {{count}} trials across its repeats, more than the {{max}} a single "
        "download allows. Download each repeat from its own tab."
    ),
    "dataset_version_not_sha": (
        "The version of {{dataset}} must be a 40-character commit. {{version}} cannot be used; "
        "check the version and submit again."
    ),
}

# One code is one sentence. Where modules keep their own copy of a sentence, the copies must match,
# or the screen would show the code's text for a sentence the server no longer sends.
SAME_SENTENCE = {
    "run_not_found": [compare.NO_SUCH_RUN, run_access.RUN_NOT_FOUND],
    "variant_not_found": [run_access.VARIANT_NOT_FOUND],
    "experiment_not_found": [
        inspect.signature(run_access.require_experiment).parameters["missing"].default
    ],
}


def _key(code: str) -> str:
    """The same name `apiErrorKey` in `frontend/src/api/client.ts` makes of a code."""
    return re.sub(r"_([a-z0-9])", lambda match: match.group(1).upper(), code)


def _texts(language: str) -> dict[str, str]:
    return json.loads((LOCALES / language / "common.json").read_text())["apiError"]


@pytest.mark.parametrize(("code", "sentence"), SENTENCES.items())
def test_the_english_text_of_a_code_is_the_server_sentence(code, sentence):
    assert _texts("en")[_key(code)] == sentence


def test_every_error_text_belongs_to_a_code_listed_here():
    assert set(_texts("en")) == {_key(code) for code in SENTENCES}


@pytest.mark.parametrize("code", SENTENCES)
def test_the_korean_text_keeps_the_values_of_the_sentence(code):
    def names(text):
        return set(re.findall(r"\{\{(\w+)\}\}", text))

    assert names(_texts("ko")[_key(code)]) == names(SENTENCES[code])


@pytest.mark.parametrize(("code", "copies"), SAME_SENTENCE.items())
def test_copies_of_a_sentence_match_the_sentence_of_its_code(code, copies):
    assert all(copy == SENTENCES[code] for copy in copies)


def test_every_access_refusal_code_has_the_sentence_of_its_action():
    sentences = {action: SENTENCES.get(code) for action, code in access.REASON_CODES.items()}

    assert sentences == access.REASONS
