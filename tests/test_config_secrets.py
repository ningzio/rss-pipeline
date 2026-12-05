import concurrent.futures
import json
import stat

import pytest

from rss_pipeline.config_secrets import (
    REDACTED,
    SecretStore,
    check_plaintext,
    redact_config,
    resolve_secret,
    restore_config,
)


def test_secret_storage_is_private_and_prefers_saved_value(tmp_path, monkeypatch):
    monkeypatch.setenv("CPA_API_KEY", "fixture-environment-credential")
    store = SecretStore(tmp_path / "state" / "secrets.json")
    assert resolve_secret("CPA_API_KEY", store.read()) == "fixture-environment-credential"

    store.write("CPA_API_KEY", "fixture-saved-credential")

    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert resolve_secret("CPA_API_KEY", store.read()) == "fixture-saved-credential"
    assert resolve_secret("MISSING_CREDENTIAL", store.read()) is None
    assert SecretStore(store.path).read() == {"CPA_API_KEY": "fixture-saved-credential"}


def test_concurrent_writes_keep_each_secret(tmp_path):
    path = tmp_path / "secrets.json"
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda i: SecretStore(path).write(f"KEY_{i}", f"fixture-{i}"), range(8)))
    assert SecretStore(path).read() == {f"KEY_{i}": f"fixture-{i}" for i in range(8)}


def test_redaction_covers_sensitive_query_names_fields_and_embedded_known_keys():
    credential = "fixture-known-provider-key"
    original = {
        "ai": {"providers": [{"legacy_api_key_env": "CPA_API_KEY", "api_key": credential}]},
        "workflows": [
            {
                "title": f"A title carrying {credential}",
                "token_env": "WORKFLOW_TOKEN",
                "sources": [
                    {
                        "url": "https://example.test/feed?mode=a%20b&%41CCESS%5fKEY=one%26two"
                        "&access_key=again%2Bthird&token=four#fragment"
                    }
                ],
            }
        ],
    }
    visible = redact_config(original, [credential])
    serialized = json.dumps(visible)
    assert not any(
        part in serialized for part in (credential, "one%26two", "again%2Bthird", "four")
    )
    assert visible["ai"]["providers"][0]["legacy_api_key_env"] == "CPA_API_KEY"
    assert visible["ai"]["providers"][0]["api_key"] == REDACTED
    assert visible["workflows"][0]["token_env"] == "WORKFLOW_TOKEN"
    assert visible["workflows"][0]["sources"][0]["url"].endswith("#fragment")
    assert restore_config(visible, original, [credential]) == original


def test_url_restoration_preserves_encoded_values_after_other_query_changes():
    original = {
        "url": "https://example.test/rss?key=old%2fkey&keep=1&KEY=two+words&key=third%26value"
    }
    visible = redact_config(original)
    visible["url"] = visible["url"].replace("keep=1", "keep=two%20words")
    assert restore_config(visible, original) == {
        "url": "https://example.test/rss?key=old%2fkey&keep=two%20words&KEY=two+words&key=third%26value"
    }


def test_placeholders_follow_existing_source_ids_when_lists_shift():
    original = {
        "workflows": [
            {
                "id": "main",
                "sources": [
                    {"id": "first", "url": "https://example.test/feed?access_key=aa"},
                    {"id": "second", "url": "https://example.test/feed?access_key=bb"},
                ],
            }
        ]
    }
    visible = redact_config(original)
    visible["workflows"][0]["sources"].pop(0)
    rehydrated = restore_config(visible, original)
    assert rehydrated["workflows"][0]["sources"][0]["url"].endswith("access_key=bb")


def test_cannot_move_placeholder_to_a_new_host_or_new_source_id():
    original = {
        "sources": [{"id": "main", "url": "https://example.test/feed?key=original-fixture-value"}]
    }
    visible = redact_config(original)
    visible["sources"][0]["url"] = visible["sources"][0]["url"].replace(
        "example.test", "other.test"
    )
    with pytest.raises(ValueError, match="占位符"):
        restore_config(visible, original)
    visible = redact_config(original)
    visible["sources"][0]["id"] = "copied"
    with pytest.raises(ValueError, match="占位符"):
        restore_config(visible, original)


def test_missing_or_extra_placeholders_are_rejected():
    original = {"url": "https://example.test/feed?key=first-fixture-value"}
    with pytest.raises(ValueError, match="占位符"):
        restore_config(
            {"url": f"https://example.test/feed?key={REDACTED}&key={REDACTED}"}, original
        )
    with pytest.raises(ValueError, match="占位符"):
        restore_config({"new_url": f"https://example.test/feed?key={REDACTED}"}, original)


def test_only_references_are_allowed_as_sensitive_fields():
    check_plaintext({"ai_key_env": "CPA_API_KEY", "token_env": "TECH_TOKEN", "max_tokens": 1000})
    leaked = "fixture-do-not-display-in-errors"
    with pytest.raises(ValueError, match=r"workflows.0.params.apiSecret") as error:
        check_plaintext({"workflows": [{"params": {"apiSecret": leaked}}]})
    assert leaked not in str(error.value)


def test_circular_yaml_references_are_rejected_as_configuration_errors():
    recursive = []
    recursive.append(recursive)
    with pytest.raises(ValueError, match="引用形成循环"):
        restore_config({"workflows": recursive}, {})
