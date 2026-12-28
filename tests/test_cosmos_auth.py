"""Cosmos sign-in: the account key, the host's managed identity (2026-11-11), an Entra ID app
registration or DefaultAzureCredential (2026-11-14, user)."""
import sys
import types

from common.db import cosmos_store


def _fake_identity(monkeypatch):
    made = []

    class ManagedIdentityCredential:
        def __init__(self, client_id=None):
            made.append(client_id)

    class ClientSecretCredential:
        def __init__(self, tenant_id, client_id, client_secret):
            made.append(("sp", tenant_id, client_id, bool(client_secret)))

    class DefaultAzureCredential:
        def __init__(self, **kwargs):
            made.append(("default", kwargs.get("managed_identity_client_id")))

    module = types.ModuleType("azure.identity")
    module.ManagedIdentityCredential = ManagedIdentityCredential
    module.ClientSecretCredential = ClientSecretCredential
    module.DefaultAzureCredential = DefaultAzureCredential
    monkeypatch.setitem(sys.modules, "azure.identity", module)
    return made


def test_the_key_by_default(monkeypatch):
    monkeypatch.delenv("COSMOS_AUTH", raising=False)
    monkeypatch.setenv("COSMOS_KEY", "k")
    assert cosmos_store.cosmos_auth() == "key" and cosmos_store.cosmos_credential() == "k"


def test_a_managed_identity_needs_no_key(monkeypatch):
    made = _fake_identity(monkeypatch)
    monkeypatch.setenv("COSMOS_AUTH", "managed_identity")
    monkeypatch.delenv("COSMOS_KEY", raising=False)
    monkeypatch.setenv("COSMOS_CLIENT_ID", "")
    monkeypatch.setenv("AZURE_CLIENT_ID", "abc")
    cosmos_store.cosmos_credential()
    assert made == ["abc"]  # user-assigned: AZURE_CLIENT_ID when COSMOS_CLIENT_ID is blank
    monkeypatch.setenv("COSMOS_AUTH", "managed_entity")  # the spelling the client used
    monkeypatch.setenv("AZURE_CLIENT_ID", "")
    cosmos_store.cosmos_credential()
    assert made[-1] is None  # system-assigned


def test_review_ui_takes_the_same_settings(monkeypatch):
    from app.store.cosmos import credential

    assert credential.configured("https://x", "", "managed_identity")
    assert not credential.configured("https://x", "", "key")
    made = _fake_identity(monkeypatch)
    credential.credential("", "managed_identity", "cid")
    assert made == ["cid"]


def test_entra_id_app_registration_and_default(monkeypatch):
    import pytest

    made = _fake_identity(monkeypatch)
    monkeypatch.delenv("COSMOS_KEY", raising=False)
    for name in ("COSMOS_TENANT_ID", "AZURE_TENANT_ID", "COSMOS_CLIENT_SECRET", "AZURE_CLIENT_SECRET", "AZURE_CLIENT_ID"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("COSMOS_AUTH", "service_principal")
    monkeypatch.setenv("COSMOS_CLIENT_ID", "app")
    with pytest.raises(RuntimeError, match="COSMOS_TENANT_ID"):
        cosmos_store.cosmos_credential()
    monkeypatch.setenv("AZURE_TENANT_ID", "t")  # the AZURE_* setting fills a blank COSMOS_* one
    monkeypatch.setenv("COSMOS_CLIENT_SECRET", "s")
    cosmos_store.cosmos_credential()
    assert made[-1] == ("sp", "t", "app", True)
    monkeypatch.setenv("COSMOS_AUTH", "entra")
    assert cosmos_store.cosmos_auth() == "entra"
    cosmos_store.cosmos_credential()
    assert made[-1] == ("default", None)  # 2026-12-28: no managed identity for entra


def test_review_ui_entra_id(monkeypatch):
    from app.store.cosmos import credential

    assert credential.configured("https://x", "", "entra")
    assert not credential.configured("https://x", "", "service_principal", "t", "app", "")
    assert credential.configured("https://x", "", "service_principal", "t", "app", "s")
    made = _fake_identity(monkeypatch)
    credential.credential("", "service_principal", "app", "t", "s")
    credential.credential("", "entra", "")
    assert made == [("sp", "t", "app", True), ("default", None)]


def test_entra_interactive_chains_managed_identity_cli_then_browser(monkeypatch, tmp_path):
    """2026-11-19 (user): managed identity first (the VM never prompts), then az login, then a
    remembered browser sign-in (a laptop); core-pipeline reuses Blob's chain."""
    chain = []

    class Fake:
        def __init__(self, *args, **kwargs):
            chain.append((type(self).__name__, kwargs.get("client_id")))

    names = ("ManagedIdentityCredential", "AzureCliCredential", "InteractiveBrowserCredential",
             "TokenCachePersistenceOptions")
    module = types.ModuleType("azure.identity")
    for name in names:
        setattr(module, name, type(name, (Fake,), {}))

    class ChainedTokenCredential:
        def __init__(self, *parts):
            self.parts = [type(p).__name__ for p in parts]

    class AuthenticationRecord:
        @staticmethod
        def deserialize(text):
            return text

    module.ChainedTokenCredential = ChainedTokenCredential
    module.AuthenticationRecord = AuthenticationRecord
    monkeypatch.setitem(sys.modules, "azure.identity", module)
    monkeypatch.setenv("HOME", str(tmp_path))

    from app.store.cosmos import credential

    assert credential.mode("entra_interactive") == "entra_interactive" and credential.mode("browser") == "entra_interactive"
    assert credential.configured("https://x", "", "entra_interactive")
    made = credential.credential("", "entra_interactive", "cid")
    assert made.parts == ["ManagedIdentityCredential", "AzureCliCredential", "InteractiveBrowserCredential"]
    assert ("ManagedIdentityCredential", "cid") in chain

    from common.db import blob_store

    monkeypatch.setattr(blob_store, "_interactive_credential", lambda: "blob-chain")
    monkeypatch.setenv("COSMOS_AUTH", "entra_interactive")
    assert cosmos_store.cosmos_auth() == "entra_interactive"
    assert cosmos_store.cosmos_credential() == "blob-chain"


def test_db_utilities_clear_takes_core_pipeline_entra_interactive(monkeypatch):
    """2026-12-28 (user): db-utilities (clear, manifest, ground truth) signs in to Cosmos as core-pipeline does."""
    import importlib
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "db-utilities"))
    dbcosmos = importlib.import_module("dbutil.cosmos")
    from common.db import cosmos_store

    monkeypatch.setenv("COSMOS_AUTH", "entra_interactive")
    monkeypatch.setattr(cosmos_store, "cosmos_credential", lambda where=".env": ("core", where))
    assert dbcosmos.cosmos_auth() == "core"
    assert dbcosmos.cosmos_credential("db-utilities/.env") == ("core", "db-utilities/.env")
    monkeypatch.setenv("COSMOS_AUTH", "key")
    monkeypatch.setenv("COSMOS_KEY", "k")
    assert dbcosmos.cosmos_credential() == "k"


def test_entra_is_the_az_login_user_without_the_managed_identity(monkeypatch):
    """2026-12-28 (user): COSMOS_AUTH=entra = the `az login` user (CosmosDbFactory IsLocal=true): on an Azure VM
    whose managed identity can only read, the managed identity must not answer first."""
    import azure.identity as identity
    from common.db import cosmos_store

    seen = {}

    class _Default:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(identity, "DefaultAzureCredential", _Default)
    monkeypatch.setenv("COSMOS_AUTH", "entra")
    assert cosmos_store.cosmos_auth() == "entra"
    cosmos_store.cosmos_credential()
    assert seen == {"exclude_managed_identity_credential": True, "exclude_interactive_browser_credential": True}
