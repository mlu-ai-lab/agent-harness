"""#176 (S3, ADR 0105): auth, tenancy and audit edges U62 and U63 leave out,
and #197 (the server's shutdown closes the harness and its pool)."""

import hashlib
import sqlite3
import time
from typing import LiteralString, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from contract.audit import AuditLine
from kernel.effects import EffectResult
from kernel.ids import RunScope
from runtimes.wiring import Backend
from server.auth import (
    Authenticator,
    OIDCConfig,
    OIDCVerifier,
    Unauthorized,
    api_keys,
)
from server.runs import Runs
from tests.server import leaks
from tests.server_app import journey_harness
from tests.support import backends, postgres_schema

# ---- OIDC ------------------------------------------------------------------------


def verifier(oidc, **options):
    return OIDCVerifier(oidc.config.model_copy(update=options))


def test_a_token_without_a_tenant_or_user_is_refused(fake_oidc):
    check = verifier(fake_oidc)
    assert check.verify(fake_oidc.token("alice", "acme")).tenant_id == "acme"
    for claims in ({"tenant": None}, {"tenant": ""}, {"sub": 7}, {"tenant": ["a"]}):
        with pytest.raises(Unauthorized):
            check.verify(fake_oidc.token("alice", "acme", claims=claims))


def test_claims_are_read_from_the_configured_names(fake_oidc):
    check = verifier(fake_oidc, user_claim="email", tenant_claim="org")
    token = fake_oidc.token("x", "y", claims={"email": "a@b", "org": "acme"})
    caller = check.verify(token)
    assert (caller.user_id, caller.tenant_id, caller.via) == ("a@b", "acme", "oidc")


def unsigned(oidc, alg: str, key) -> str:
    """A token for alice signed with `key` under `alg`, naming the issuer's key id."""
    now = int(time.time())
    claims = {"iss": oidc.issuer, "aud": oidc.audience, "sub": "alice"}
    claims |= {"tenant": "acme", "iat": now, "exp": now + 300}
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": oidc.keys[-1].kid})


def test_only_the_configured_asymmetric_algorithms_verify(fake_oidc):
    check = verifier(fake_oidc)
    jwk = fake_oidc.keys[-1].jwk()
    # HS256 keyed with the issuer's public key (the RS/HS confusion), "none",
    # and a curve key under the RSA key's id: none of them verify.
    public = str(jwk["n"])
    forged = [
        unsigned(fake_oidc, "HS256", public.encode()),
        unsigned(fake_oidc, "none", None),
        unsigned(fake_oidc, "ES256", ec.generate_private_key(ec.SECP256R1())),
    ]
    for token in forged:
        with pytest.raises(Unauthorized):
            check.verify(token)
    rs_only = verifier(fake_oidc, algorithms=("ES256",))
    with pytest.raises(Unauthorized):
        rs_only.verify(fake_oidc.token("alice", "acme"))


def test_a_token_missing_its_expiry_or_key_id_is_refused(fake_oidc):
    check = verifier(fake_oidc)
    key = fake_oidc.keys[-1].private
    now = int(time.time())
    base = {"iss": fake_oidc.issuer, "aud": fake_oidc.audience, "sub": "a"}
    base |= {"tenant": "acme", "iat": now}
    no_exp = jwt.encode(base, key, algorithm="RS256", headers={"kid": "k1"})
    no_kid = jwt.encode(base | {"exp": now + 60}, key, algorithm="RS256")
    for token in (no_exp, no_kid):
        with pytest.raises(Unauthorized):
            check.verify(token)


def test_an_unreachable_jwks_is_a_401(fake_oidc):
    token = fake_oidc.token("alice", "acme")
    check = OIDCVerifier(
        OIDCConfig(
            issuer=fake_oidc.issuer,
            audience=fake_oidc.audience,
            jwks_url="http://127.0.0.1:9/jwks",
            jwks_timeout_s=1,
        )
    )
    with pytest.raises(Unauthorized):
        check.verify(token)


def test_the_jwks_is_cached_until_an_unknown_key_id(fake_oidc):
    check = verifier(fake_oidc)
    for _ in range(3):
        check.verify(fake_oidc.token("alice", "acme"))
    assert fake_oidc.jwks_fetches == 1
    fake_oidc.rotate()
    check.verify(fake_oidc.token("alice", "acme"))
    assert fake_oidc.jwks_fetches == 2


def test_a_cooldown_spaces_refetches_for_unknown_key_ids(fake_oidc):
    check = verifier(fake_oidc, jwks_cooldown_s=60)
    check.verify(fake_oidc.token("alice", "acme"))
    fake_oidc.rotate()
    with pytest.raises(Unauthorized):
        check.verify(fake_oidc.token("alice", "acme"))
    assert fake_oidc.jwks_fetches == 1


# ---- the authenticator -------------------------------------------------------------


def test_a_bad_bearer_token_never_falls_back_to_an_api_key(tmp_path, fake_oidc):
    keys = api_keys(tmp_path / "h.sqlite")
    _, secret = keys.create("carol", "acme")
    auth = Authenticator(oidc=verifier(fake_oidc), keys=keys)
    assert auth.authenticate({"x-api-key": secret}).user_id == "carol"
    for authorization in ("Bearer nope", "Basic abc", "Bearer ", "Token x"):
        with pytest.raises(Unauthorized):
            auth.authenticate({"Authorization": authorization, "X-API-Key": secret})
    good = fake_oidc.headers("alice", "acme")
    assert auth.authenticate({"AUTHORIZATION": good["Authorization"]}).via == "oidc"


def test_an_authenticator_without_a_method_refuses_it(tmp_path, fake_oidc):
    keys = api_keys(tmp_path / "h.sqlite")
    _, secret = keys.create("carol", "acme")
    with pytest.raises(Unauthorized):
        Authenticator(keys=keys).authenticate(fake_oidc.headers("alice", "acme"))
    with pytest.raises(Unauthorized):
        Authenticator(oidc=verifier(fake_oidc)).authenticate({"X-API-Key": secret})
    with pytest.raises(Unauthorized):
        Authenticator().authenticate({})


# ---- API keys ----------------------------------------------------------------------


def where(tmp_path, tmp_stores):
    if tmp_stores.backend == "postgres":
        return tmp_stores.database
    return tmp_path / "harness.sqlite"


def column(database, table: str, name: str, *, key: str | None = None) -> dict:
    """`table`'s `name` by `key` (or by row number), NULLs kept."""
    picked = name if key is None else f"{key}, {name}"
    query = f"SELECT {picked} FROM {table}"
    if isinstance(database, str):
        with psycopg.connect(database) as db:
            found = db.execute(cast(LiteralString, query)).fetchall()
    else:
        with sqlite3.connect(database) as db:
            found = db.execute(query).fetchall()
    if key is None:
        return dict(enumerate(row[0] for row in found))
    return {row[0]: row[1] for row in found}


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_api_keys_are_random_hashed_and_revoked_once(tmp_path, tmp_stores):
    database = where(tmp_path, tmp_stores)
    keys = api_keys(database)
    first, secret = keys.create("carol", "acme")
    other, second = keys.create("carol", "acme")
    assert secret.startswith("hk_") and len(secret) > 40
    assert secret != second and first.key_id != other.key_id
    digests = column(database, "api_keys", "digest", key="key_id")
    assert digests[first.key_id] == hashlib.sha256(secret.encode()).hexdigest()
    assert not leaks([secret, second], database)
    assert keys.verify(secret + "x") is None
    assert keys.verify(secret[3:]) is None

    keys.revoke(first.key_id)
    revoked = column(database, "api_keys", "revoked_at", key="key_id")
    keys.revoke(first.key_id)  # revoking again keeps the first time
    assert column(database, "api_keys", "revoked_at", key="key_id") == revoked
    assert revoked[first.key_id] is not None and revoked[other.key_id] is None
    assert keys.verify(secret) is None
    assert keys.verify(second) is not None, "only that key is revoked"
    with pytest.raises(ValueError):
        keys.create("", "acme")


# ---- tenancy in the stores ---------------------------------------------------------


def scope(thread: str) -> RunScope:
    return RunScope(thread_id=thread, run_id="r1", path=("tool:0",))


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_rows_carry_their_thread_owners_tenant(tmp_path, tmp_stores):
    database = where(tmp_path, tmp_stores)
    stores = Backend(database)
    assert stores.owners.owner("t1") is None
    assert stores.owners.claim("t1", tenant_id="acme", user_id="alice") == "acme"
    assert stores.owners.claim("t1", tenant_id="globex", user_id="bob") == "acme"
    assert stores.owners.owner("t1") == "acme"

    for thread in ("t1", "nobody"):
        key = f"key-{thread}"
        stores.ledger.record(key, scope(thread), "publish")
        stores.ledger.start(key)
        stores.ledger.finish(key, EffectResult(effect_id="tool:0", value="x"))
        stores.outbox.append(f'["{thread}","r1","e"]', {"type": "RUN_STARTED"})
        stores.attempts.increment(scope(thread))
        stores.attempts.increment(scope(thread))
    stores.outbox.append("not-json", {"type": "X"})

    both = {"key-t1": "acme", "key-nobody": None}
    assert column(database, "ledger", "tenant_id", key="key") == both
    assert column(database, "ledger_scopes", "tenant_id", key="key") == both
    assert column(database, "attempts", "tenant_id", key="thread_id") == {
        "t1": "acme",
        "nobody": None,
    }
    assert column(database, "outbox", "tenant_id", key="key") == {
        '["t1","r1","e"]': "acme",
        '["nobody","r1","e"]': None,
        "not-json": None,
    }
    # The outbox's thread read filters by tenant when asked.
    assert [e.run_id for e in stores.outbox.thread("t1", tenant_id="acme")] == ["r1"]
    assert stores.outbox.thread("t1", tenant_id="globex") == []
    assert stores.outbox.thread("nobody", tenant_id="acme") == []
    assert len(stores.outbox.thread("nobody")) == 1


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_audit_lines_are_kept_in_order_and_read_by_tenant(tmp_path, tmp_stores):
    audit = Backend(where(tmp_path, tmp_stores)).audit
    lines = [
        AuditLine(
            at=1.0, who=None, tenant_id=None, action="POST /threads", outcome="401"
        ),
        AuditLine(
            at=2.0,
            who="alice",
            tenant_id="acme",
            action="POST /threads/{thread_id}/runs/{run_id}/resume",
            thread_id="t",
            run_id="r",
            outcome="200",
            detail={"answers": ["a1"]},
        ),
        AuditLine(
            at=3.0, who="bob", tenant_id="globex", action="POST /threads", outcome="200"
        ),
    ]
    for line in lines:
        audit.write(line)
    assert audit.lines() == lines
    assert audit.lines(tenant_id="acme") == [lines[1]]


# ---- the app -----------------------------------------------------------------------

GREETER = {"greeter": "---\ndescription: Greets\n---\nYou greet.\n"}


async def test_every_refusal_and_failure_writes_one_audit_line(
    api_client, tmp_path, monkeypatch
):
    async def failed_cancel(*args, **kwargs):
        raise RuntimeError("cancel store failed")

    monkeypatch.setattr(Runs, "cancel", failed_cancel)
    api = await api_client(harness=journey_harness(tmp_path / "j"))
    alice = api.client("alice", "acme")
    thread = (await alice.post("/threads")).json()["thread_id"]
    before = len(api.audit())

    assert (await alice.post(f"/threads/{thread}/runs", json={})).status_code == 422
    assert (await alice.get("/threads/nowhere/runs")).status_code == 404
    with pytest.raises(RuntimeError, match="cancel store failed"):
        await alice.post(f"/threads/{thread}/runs/r/cancel")
    refused = await api.anonymous({"X-API-Key": "hk_x"}).get(f"/threads/{thread}/runs")
    assert refused.status_code == 401
    assert refused.headers["www-authenticate"] == "Bearer"

    lines = api.audit()[before:]
    assert [(line.who, line.outcome) for line in lines] == [
        ("alice", "422"),
        ("alice", "404"),
        ("alice", "500"),
        (None, "401"),
    ]
    assert lines[1].action == "GET /threads/{thread_id}/runs"
    assert lines[1].thread_id == "nowhere"
    assert lines[2].run_id == "r"


async def test_a_thread_id_another_tenant_owns_starts_nothing(api_client, tmp_path):
    api = await api_client(harness=journey_harness(tmp_path / "j"))
    alice, bob = api.client("alice", "acme"), api.client("bob", "globex")
    thread = (await alice.post("/threads")).json()["thread_id"]
    started = await bob.post(
        f"/threads/{thread}/runs", json={"agent": "lead", "task": "Publish"}
    )
    assert started.status_code == 404
    # A thread id nobody owns yet becomes the starter's.
    mine = await bob.post("/threads/bobs-own/runs", json={"agent": "lead", "task": "x"})
    assert mine.status_code == 200, mine.text
    assert (await alice.get("/threads/bobs-own/runs")).status_code == 404
    assert await api.runs(alice, thread) == []


def with_application_name(url: str, name: str) -> str:
    parts = urlsplit(url)
    query = [*parse_qsl(parts.query), ("application_name", name)]
    return urlunsplit(parts._replace(query=urlencode(query)))


async def test_the_server_shutdown_closes_the_harness_pool(api_client, tmp_path):
    """#197: after the app's lifespan exits, the pool is closed and no pooled
    connection is left in pg_stat_activity."""
    from server.app import create_app
    from tests.server import HeaderAuth

    with postgres_schema() as url:
        name = f"h197-{time.time_ns()}"
        harness = journey_harness(
            tmp_path / "j", database=with_application_name(url, name)
        )
        app = create_app(harness, auth=HeaderAuth())
        async with app.router.lifespan_context(app):
            assert harness.pool is not None and not harness.pool.closed
        assert harness.pool.closed
        with psycopg.connect(url, autocommit=True) as watcher:
            left = watcher.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s",
                (name,),
            ).fetchone()
        assert left == (0,)
