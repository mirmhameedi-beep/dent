"""Fail-closed production / prep deployment env contracts."""
from __future__ import annotations

import pytest

from persistence.object_storage_config import ObjectStorageConfigError
from persistence.production_env import (
    ProductionEnvError,
    assert_cutover_authorisation,
    assert_cutover_not_authorised,
    assert_deployment_ready,
    assert_production_object_storage_contract,
    parse_cutover_authorised,
    production_env_contract_doc,
    resolve_deployment_mode,
)


def test_resolve_deployment_mode_defaults_to_development():
    assert resolve_deployment_mode({}) == "development"
    assert resolve_deployment_mode({"DENT_DEPLOYMENT_MODE": "dev"}) == "development"
    assert resolve_deployment_mode({"DENT_DEPLOYMENT_MODE": "prep"}) == "prep"
    assert resolve_deployment_mode({"DENT_DEPLOYMENT_MODE": "workers-prep"}) == "prep"
    assert resolve_deployment_mode({"DENT_DEPLOYMENT_MODE": "production"}) == "production"


def test_unknown_deployment_mode_fails_closed():
    with pytest.raises(ProductionEnvError, match="not supported"):
        resolve_deployment_mode({"DENT_DEPLOYMENT_MODE": "staging-ish"})


def test_production_refuses_unset_object_storage():
    with pytest.raises(ObjectStorageConfigError, match="DENT_OBJECT_STORAGE=s3"):
        assert_production_object_storage_contract(
            {"DENT_DEPLOYMENT_MODE": "production"}
        )


def test_production_refuses_memory_even_with_allow():
    with pytest.raises(ObjectStorageConfigError, match="refuses"):
        assert_production_object_storage_contract(
            {
                "DENT_DEPLOYMENT_MODE": "production",
                "DENT_OBJECT_STORAGE": "memory",
                "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
            }
        )


def _external_s3_env(**extra: str) -> dict[str, str]:
    env = {
        "DENT_DEPLOYMENT_MODE": "production",
        "DENT_OBJECT_STORAGE": "s3",
        "DENT_S3_EMBEDDED": "0",
        "DENT_S3_ENDPOINT_URL": "https://t3.storageapi.dev",
        "DENT_S3_BUCKET": "dent-snapshots-example",
        "DENT_S3_ACCESS_KEY_ID": "AKIATESTEXAMPLEKEY01",
        "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value-not-logged",
        "DENT_S3_REGION": "iad",
        "DENT_S3_ADDRESSING_STYLE": "virtual",
    }
    env.update(extra)
    return env


def test_production_accepts_external_s3_settings():
    # Does not construct the boto3 client; validates settings shape only.
    backend = assert_production_object_storage_contract(_external_s3_env())
    assert backend == "s3"


def test_production_refuses_incomplete_s3_settings():
    with pytest.raises(ObjectStorageConfigError, match="missing or blank"):
        assert_production_object_storage_contract(
            {
                "DENT_DEPLOYMENT_MODE": "production",
                "DENT_OBJECT_STORAGE": "s3",
            }
        )


def test_production_refuses_loopback_when_not_embedded():
    with pytest.raises(ObjectStorageConfigError, match="loopback"):
        assert_production_object_storage_contract(
            _external_s3_env(DENT_S3_ENDPOINT_URL="http://127.0.0.1:9000")
        )


def test_production_allows_loopback_only_with_embedded_minio():
    backend = assert_production_object_storage_contract(
        _external_s3_env(
            DENT_S3_EMBEDDED="1",
            DENT_S3_ENDPOINT_URL="http://127.0.0.1:9000",
            DENT_S3_ADDRESSING_STYLE="path",
            DENT_S3_REGION="us-east-1",
            DENT_S3_BUCKET="dent-snapshots",
        )
    )
    assert backend == "s3"


def test_assert_deployment_ready_development_is_noop():
    report = assert_deployment_ready({})
    assert report["deployment_mode"] == "development"
    assert report["cutover_authorised"] is False
    assert report["cutover_env"] == "unset"
    assert report["object_storage"] == "memory"


def test_assert_deployment_ready_accepts_explicit_cutover_false():
    report = assert_deployment_ready({"DENT_CUTOVER_AUTHORISED": "false"})
    assert report["cutover_authorised"] is False
    assert report["cutover_env"] == "false"


def test_assert_cutover_not_authorised_refuses_truthy():
    with pytest.raises(ProductionEnvError, match="refused"):
        assert_cutover_not_authorised({"DENT_CUTOVER_AUTHORISED": "true"})


def test_prep_refuses_truthy_cutover_via_deployment_ready():
    with pytest.raises(ProductionEnvError, match="production"):
        assert_deployment_ready(
            {
                "DENT_DEPLOYMENT_MODE": "prep",
                "DENT_OBJECT_STORAGE": "memory",
                "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
                "DENT_CUTOVER_AUTHORISED": "true",
            }
        )


def test_parse_cutover_authorised_truthy_and_falsy():
    assert parse_cutover_authorised({}) is None
    assert parse_cutover_authorised({"DENT_CUTOVER_AUTHORISED": "false"}) is False
    assert parse_cutover_authorised({"DENT_CUTOVER_AUTHORISED": "true"}) is True
    assert parse_cutover_authorised({"DENT_CUTOVER_AUTHORISED": "authorised"}) is True


def test_assert_cutover_authorisation_production_allows_truthy():
    assert (
        assert_cutover_authorisation(
            {"DENT_CUTOVER_AUTHORISED": "1"},
            deployment_mode="production",
        )
        is True
    )


def test_assert_deployment_ready_production_requires_dsn():
    with pytest.raises(ProductionEnvError, match="DSN"):
        assert_deployment_ready(
            {
                **{
                    "DENT_DEPLOYMENT_MODE": "production",
                    "DENT_OBJECT_STORAGE": "s3",
                    "DENT_S3_EMBEDDED": "0",
                    "DENT_S3_ENDPOINT_URL": "https://t3.storageapi.dev",
                    "DENT_S3_BUCKET": "dent-snapshots-example",
                    "DENT_S3_ACCESS_KEY_ID": "AKIATESTEXAMPLEKEY01",
                    "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value-not-logged",
                    "DENT_S3_REGION": "iad",
                    "DENT_S3_ADDRESSING_STYLE": "virtual",
                },
                "DENT_CUTOVER_AUTHORISED": "false",
            }
        )


def test_contract_doc_mentions_durability_knobs():
    doc = production_env_contract_doc()
    assert "synchronous_commit" in doc
    assert "DENT_OBJECT_STORAGE=s3" in doc
    assert "DENT_S3_EMBEDDED=0" in doc
    assert "cutover" in doc.lower()
    assert "DENT_CUTOVER_AUTHORISED=false" in doc
    assert "DENT_CUTOVER_AUTHORISED=true" in doc
