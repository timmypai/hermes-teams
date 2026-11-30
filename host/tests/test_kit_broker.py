"""Offline contract checks using real RSA signatures, Unix sockets and SQLite."""
import base64
import importlib.util
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

PATH = Path(__file__).resolve().parents[1] / "kit-broker.py"
spec = importlib.util.spec_from_file_location("kit_broker", PATH)
broker = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = broker
spec.loader.exec_module(broker)

SHA = "a" * 40
DIGEST = "b" * 64
AUDIENCE = "https://controller.example/kit"


def jwk_integer(value):
    return base64.urlsafe_b64encode(value.to_bytes((value.bit_length() + 7) // 8, "big")).rstrip(b"=").decode("ascii")


class BrokerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = cls.key.public_key().public_numbers()
        cls.jwks = {"keys": [{"kty": "RSA", "alg": "RS256", "use": "sig", "kid": "signing-key",
                              "n": jwk_integer(public.n), "e": jwk_integer(public.e)}]}

    def setUp(self):
        state = self.enterContext(tempfile.TemporaryDirectory())
        self.settings = {"KIT_REPOSITORY": "octo/kit", "KIT_REPOSITORY_ID": "74", "KIT_REPOSITORY_OWNER_ID": "65",
                         "KIT_DEFAULT_BRANCH": "release/current", "KIT_ENVIRONMENT": "Prod:Kit",
                         "KIT_OIDC_AUDIENCE": AUDIENCE, "KIT_STATE_DIR": state, "KIT_CONTAINER": "kit-controller",
                         "KIT_DISPATCH_ACTOR_ID": "15"}
        self.site = broker.read_config(self.settings)
        now = int(time.time())
        self.claims = {"iss": "https://token.actions.githubusercontent.com", "aud": AUDIENCE,
                       "iat": now - 5, "nbf": now - 305, "exp": now + 295, "jti": "token-97",
                       "sub": "repo:octo@65/kit@74:environment:Prod%3AKit", "environment": "Prod:Kit",
                       "repository": "octo/kit", "repository_id": "74", "repository_owner_id": "65",
                       "ref": "refs/heads/release/current", "sha": SHA, "workflow_sha": SHA,
                       "workflow_ref": "octo/kit/.github/workflows/deploy-devflow-kit.yml@refs/heads/release/current",
                       "event_name": "workflow_dispatch", "run_attempt": "1", "run_id": "9876543210",
                       "run_number": "97"}

    def authorize(self, *, key=None, algorithm="RS256", kid="signing-key", omit=None, **changes):
        claims = self.claims | changes
        if omit is not None:
            del claims[omit]
        token = jwt.encode(claims, key if key is not None else self.key, algorithm=algorithm, headers={"kid": kid})
        return broker.authorize(token, self.site, self.jwks)

    def assert_rejected(self, code, call, *args, **kwargs):
        with self.assertRaises(broker.Rejected) as failure:
            call(*args, **kwargs)
        self.assertEqual(failure.exception.code, code)

    def test_accepts_only_the_immutable_site_workflow_identity(self):
        grant = self.authorize()
        self.assertEqual((grant.sha, grant.run_id, grant.run_number, grant.jti), (SHA, "9876543210", 97, "token-97"))
        for claim, value in {
            "iss": "https://github.com", "aud": [AUDIENCE],
            "repository": "octo/elsewhere", "repository_id": "75", "repository_owner_id": "66",
            "ref": "refs/heads/main", "workflow_ref": "octo/kit/.github/workflows/other.yml@refs/heads/release/current",
            "workflow_sha": "c" * 40, "sha": "0123", "environment": "prod:kit",
            "sub": "repo:octo/kit:environment:Prod%3AKit", "event_name": "push", "run_attempt": "2",
            "run_id": "00042", "run_number": None, "jti": "",
        }.items():
            with self.subTest(claim=claim):
                self.assert_rejected("unauthorized", self.authorize, **{claim: value})

    def test_rejects_wrong_signature_algorithm_key_and_invalid_times(self):
        self.assert_rejected("unauthorized", self.authorize, key=self.other_key)
        self.assert_rejected("unauthorized", self.authorize, key=b"0" * 32, algorithm="HS256")
        self.assert_rejected("unauthorized", self.authorize, kid="unknown-key")
        now = int(time.time())
        for changes in ({"exp": now - 1}, {"nbf": now + 30}, {"iat": now + 30}, {"exp": str(now + 30)}, {"exp": None}):
            with self.subTest(changes=changes):
                self.assert_rejected("unauthorized", self.authorize, **changes)
        for claim in ("exp", "iat", "nbf", "run_id", "jti"):
            with self.subTest(omit=claim):
                self.assert_rejected("unauthorized", self.authorize, omit=claim)

    def test_consumes_run_once_and_refuses_an_older_workflow_run(self):
        grant = self.authorize()
        with broker.install_lock(self.site.state_dir) as state_fd:
            broker.consume_run(self.site, state_fd, grant)
            with self.assertRaises(broker.Rejected) as contention:
                with broker.install_lock(self.site.state_dir):
                    self.fail("concurrent install acquired the lock")
            self.assertEqual(contention.exception.code, "busy")
        with broker.install_lock(self.site.state_dir) as state_fd:
            for changes, code in (
                ({}, "duplicate_run"), ({"run_number": "98", "jti": "new-token"}, "duplicate_run"),
                ({"run_number": "98", "run_id": "9876543211"}, "duplicate_run"),
                ({"run_number": "96", "run_id": "9876543209", "jti": "older-token"}, "stale_run"),
            ):
                with self.subTest(changes=changes):
                    self.assert_rejected(code, broker.consume_run, self.site, state_fd, self.authorize(**changes))
            broker.consume_run(self.site, state_fd, self.authorize(run_number="98", run_id="9876543211", jti="next-token"))

    def test_site_requires_an_explicit_immutable_dispatch_actor_id(self):
        for value in ("", "deploy-app[bot]", "015", "-15"):
            with self.subTest(value=value):
                self.assert_rejected("misconfigured", broker.read_config,
                                     self.settings | {"KIT_DISPATCH_ACTOR_ID": value})

    def test_app_dispatch_must_match_the_signed_run_and_have_successful_source(self):
        grant = self.authorize()
        app = {"id": 15, "type": "Bot"}
        human = {"id": 2, "type": "User"}
        run = {"id": int(grant.run_id), "run_number": grant.run_number, "run_attempt": 1,
               "event": "workflow_dispatch", "path": broker.WORKFLOW, "head_sha": grant.sha,
               "head_branch": self.site.branch, "actor": app, "triggering_actor": app,
               "head_repository": {"id": 74}, "repository": {"id": 74}}
        environment = {"id": 42, "name": self.site.environment, "can_admins_bypass": False,
                       "deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
        jobs = {"total_count": 1, "jobs": [{"name": "source", "conclusion": "success"}]}
        broker.require_app_run(self.site, grant, run, environment, jobs)
        for code, records in (
            ("run_binding_changed", (run | {"run_attempt": 2}, environment, jobs)),
            ("run_binding_changed", (run | {"head_sha": "c" * 40}, environment, jobs)),
            ("environment_unprotected", (run, environment | {"can_admins_bypass": True}, jobs)),
            ("dispatch_actor_unauthorized", (run | {"actor": human, "triggering_actor": human}, environment, jobs)),
            ("dispatch_actor_unauthorized", (run | {"actor": {"id": 15, "type": "User"}}, environment, jobs)),
            ("dispatch_actor_unauthorized", (run | {"triggering_actor": app | {"id": 16}}, environment, jobs)),
            ("github_unavailable", ({key: val for key, val in run.items() if key != "triggering_actor"}, environment, jobs)),
            ("source_validation_missing", (run, environment, {"total_count": 0, "jobs": []})),
            ("source_validation_missing", (run, environment, jobs | {"total_count": 2})),
            ("source_validation_missing", (run, environment, {"total_count": 1, "jobs": [
                {"name": "source", "conclusion": "failure"}]})),
        ):
            with self.subTest(code=code, records=records):
                self.assert_rejected(code, broker.require_app_run, self.site, grant, *records)

    def test_environment_can_deploy_only_the_literal_default_branch(self):
        rule = {"type": "branch", "name": "release/current"}
        broker.require_default_branch_policy(self.site, {"total_count": 1, "branch_policies": [rule]})
        for rules in ([], [rule | {"name": "release/*"}], [rule | {"type": "tag"}], [rule, rule]):
            with self.subTest(rules=rules):
                self.assert_rejected("environment_unprotected", broker.require_default_branch_policy, self.site,
                                     {"total_count": len(rules), "branch_policies": rules})

    def test_request_is_one_bounded_json_line_with_no_extra_fields(self):
        payload = {"token": "abc.def.ghi", "expected_current_cli_sha256": DIGEST}
        for line in (json.dumps(payload | {"sha": SHA}).encode() + b"\n", b" " * broker.MAX_REQUEST,
                     b'{"token":"abc.def.ghi","token":"abc.def.ghi","expected_current_cli_sha256":"' + DIGEST.encode() + b'"}\n'):
            with self.subTest(line_size=len(line)):
                client, service = socket.socketpair()
                with client, service:
                    client.sendall(line)
                    self.assert_rejected("invalid_request", broker.read_request, service)
        client, service = socket.socketpair()
        with client, service:
            client.sendall(json.dumps(payload).encode() + b"\n")
            self.assertEqual(broker.read_request(service), ("abc.def.ghi", DIGEST))
