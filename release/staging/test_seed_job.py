"""Exercise the reviewed HTTP/receipt paths against an in-memory provider, without credentials."""
import contextlib
import base64
import hashlib
import gzip
import copy
import datetime as dt
import json
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import urlsplit

import seed_job as seed
import seed_job_output as output
from test_stage import World, Response, OLD_ID
from test_stage_contract import IMAGES, APP, PG, VK, receipt as stage_receipt
from test_stage_fixture import setup_state

INSTALL = "88888888-8888-4888-8888-888888888888"
REMOVE = "99999999-9999-4999-8999-999999999999"


class Provider:
    def __init__(self, world):
        self.world = world
        self.sent = []
        self.fail_response = False
        self.log_links = []

    def open(self, request, timeout):
        url = request.full_url
        path = urlsplit(url).path
        world = self.world
        inventory = world.inventory()
        if request.get_method() == "PUT":
            assert path == "/v2/apps/" + APP
            payload = json.loads(request.data)
            assert set(payload) == {"spec", "update_all_source_versions"} and payload["update_all_source_versions"] is False
            self.sent.append(payload["spec"])
            world.spec = payload["spec"]
            prior = world.active
            world.active = (INSTALL, REMOVE)[len(self.sent) - 1]
            world.deployments[world.active] = world.deployment(world.active, world.spec, "ACTIVE")
            world.deployments[world.active].update(previous_deployment_id=prior, cause="App spec updated",
                created_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"))
            if world.active == INSTALL:
                world.deployments[INSTALL]["jobs"].append({"name": seed.NAME, "source_image_digest": seed.WEB})
            if self.fail_response:
                raise TimeoutError
            value = {"app": world.app()}
        elif path == f"/v2/apps/{APP}/deployments/{INSTALL}/components/{seed.NAME}/logs":
            assert urlsplit(url).query == "type=DEPLOY&follow=false"
            assert request.get_header("Authorization").startswith("Bearer ")
            value = {"historic_urls": self.log_links}
        elif path == "/v2/account":
            value = {"account": inventory["account"]}
        elif path == "/v2/apps":
            value = {"apps": inventory["apps"], "meta": {"total": 1}}
        elif path == "/v2/databases":
            value = {"databases": inventory["clusters"]}
        elif path.endswith("/firewall"):
            value = {"rules": inventory["firewalls"][path.split("/")[-2]]}
        elif path == "/v2/apps/" + APP:
            value = {"app": world.app()}
        elif path == "/v2/apps/" + APP + "/deployments":
            value = {"deployments": [{"id": k} for k in world.deployments], "meta": {"total": len(world.deployments)}}
        else:
            assert path.startswith("/v2/apps/" + APP + "/deployments/")
            value = {"deployment": world.deployments[path.split("/")[-1]]}
        return Response(url, value)


class ReviewSourceContractTests(unittest.TestCase):
    """Check the actual reviewed source before introducing any unbound fixture."""
    EXPECT_CONFIGURED = True

    def test_source_literal_and_mode(self):
        getter = seed.reviewed_rejection_pin
        self.assertIsNone(getter.__defaults__)
        self.assertIsNone(getter.__kwdefaults__)
        self.assertEqual(getter.__code__.co_argcount, 0)
        self.assertEqual(getter.__code__.co_kwonlyargcount, 0)
        self.assertFalse(getter.__code__.co_names or getter.__code__.co_freevars)
        actual = getter()
        self.assertIs(seed.predecessor_required(), self.EXPECT_CONFIGURED)
        if self.EXPECT_CONFIGURED:
            self.assertIs(type(actual), str)
            self.assertTrue(len(actual) == 64 and set(actual) <= set("0123456789abcdef") and actual != "0"*64)
            self.assertTrue(actual in getter.__code__.co_consts)
        else:
            self.assertIsNone(actual)
        with self.assertRaises(TypeError):
            getter("no argument may select the binding")

    def test_ordinary_entry_depends_on_real_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "rereply-staging"
            folder.mkdir()
            surface = SimpleNamespace(pins={"app_id_sha256": "a"*64}, original_deployment="b"*64)
            op = seed.Installation(folder, surface, mock.Mock())
            path = folder / "state.json"
            records = seed.window_records(path, op.runner, "11111111-0000-4000-8000-000000000002")
            if self.EXPECT_CONFIGURED:
                with self.assertRaisesRegex(seed.setup.Refused, "^reviewed-predecessor-required$"):
                    op.for_window(path, records)
                with self.assertRaisesRegex(seed.setup.Refused, "^reviewed-prepare-predecessor$"):
                    op.prepare(mock.Mock())
            else:
                self.assertIs(op.for_window(path, records), op)
            self.assertFalse(any(folder.iterdir()))

    def test_untrusted_payload_cannot_select_source(self):
        op = object()
        original = seed.reviewed_rejection_pin()
        with mock.patch.object(seed, "_protected_review_bytes", return_value=b"{}\n") as read:
            with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
                seed.private_review(op, "0"*64)
            if self.EXPECT_CONFIGURED:
                read.assert_called_once_with(op)
            else:
                read.assert_not_called()
        self.assertTrue(seed.reviewed_rejection_pin() == original)


class SeedTests(unittest.TestCase):
    def setUp(self):
        # Normal first-window fixtures run in explicitly unbound mode.
        self.enterContext(mock.patch.object(seed, "reviewed_rejection_pin", return_value=None))
        self.world = World()
        w = self.world
        self.images = dict(IMAGES, web=seed.WEB)
        self.base = seed.contract.expected_spec(w.target, w.template, self.images)
        for component in self.base["services"] + self.base["jobs"]:
            for env in component["envs"]:
                if env["type"] == "SECRET":
                    env["value"] = "EV[1:ZW5j:b2RlZA==]"
        w.spec = copy.deepcopy(self.base)
        w.deployments[OLD_ID] = w.deployment(OLD_ID, w.spec, "ACTIVE")
        self.provider = Provider(w)
        self.prior_id = seed.common.sha256_text(OLD_ID)
        self.prior = stage_receipt(candidate_images=self.images, candidate_source_sha=seed.SOURCE,
                                   candidate_deployment_sha256=self.prior_id)
        self.enterContext(mock.patch.object(seed, "ORIGINAL_BINDING", seed.original_binding(w.target, self.prior_id)))
        self.enterContext(mock.patch.object(seed, "STAGE_RECEIPT", seed.common.sha256_bytes(seed.contract.receipt_bytes(self.prior))))
        self.surface = seed.Surface(w.target, w.template, w.pins, w.production, self.images, self.prior_id)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rereply-staging"
        self.directory.mkdir()
        self.enterContext(mock.patch.object(seed.setup, "check_private_state"))
        self.runner = seed.setup.Runner()
        self.runner.health = mock.Mock()
        self.op = seed.Installation(self.directory, self.surface, self.runner)
        self.window = {"opens": int(time.time()) - 60, "stop_collection": int(time.time()) + 300, "custody": str(self.directory),
                       "id": "11111111-0000-4000-8000-000000000001"}
        self.reservation = SimpleNamespace(
            hold=lambda key, phase: contextlib.nullcontext(self.window),
            recheck_install=lambda window, before, intent=None: self.assertEqual(window, self.window),
        )

    def client(self, write=False):
        return seed.SeedClient(self.world.target, "synthetic-fixture-not-a-credential",
                     expected_app_id_sha256=self.world.pins["app_id_sha256"], allow_put=write, opener=self.provider)

    def begin(self):
        self.op.prepare(self.client())
        self.op.change("install", self.client(True), self.reservation)

    def _history_ids(self, count):
        return ["22222222-2222-4222-8222-%012d" % i for i in range(count, 0, -1)]

    def _history_responses(self, ids):
        pages = []
        for start in range(0, len(ids), 45):
            rows = [{"id": item} for item in ids[start:start+45]]
            page = {"deployments": rows, "meta": {"total": len(ids)}}
            if start + 45 < len(ids):
                link = seed.common.API_ORIGIN + f"/v2/apps/{APP}/deployments?page={len(pages)+2}&per_page=45"
                page["links"] = {"pages": {"next": link}}
            pages.append(page)
        return pages

    def _read_history_responses(self, pages, requests, body_bytes=None):
        def transport(request, timeout):
            index = len(requests)
            self.assertEqual(request.get_method(), "GET")
            path = seed.common.API_ORIGIN + f"/v2/apps/{APP}/deployments?page={index+1}&per_page=45"
            self.assertEqual(request.full_url, path)
            requests.append(path)
            self.assertLess(index, len(pages))
            response = Response(path, pages[index])
            if body_bytes is not None:
                response.raw += b" " * (body_bytes-len(response.raw))
                self.assertEqual(len(response.raw), body_bytes)
            return response

        with mock.patch.object(self.provider, "open", side_effect=transport):
            return self.client().history()

    def test_history_two_requests_keep_all_saved_ids(self):
        ids = self._history_ids(84)
        requests = []
        current = self._read_history_responses(self._history_responses(ids), requests)
        self.assertEqual(len(requests), 2)
        self.assertEqual(current, sorted(ids))
        self.assertEqual(self.provider.sent, [])

    def test_history_allowlist_is_fixed_to_23_pages_of_45(self):
        client = self.client()
        base = f"/v2/apps/{APP}/deployments?"
        with mock.patch.object(self.provider, "open", side_effect=AssertionError("invalid URL reached transport")) as opener:
            for query in ("page=0&per_page=45", "page=24&per_page=45", "page=1&per_page=10",
                          "page=1&per_page=22", "page=1&per_page=30", "page=1&per_page=46",
                          "page=1&per_page=44", "page=1&per_page=45&phase=ACTIVE",
                          "per_page=45&page=1", "page=01&per_page=45", "page=1&per_page=45&page=2"):
                with self.assertRaises(seed.common.ReleaseError):
                    client._get(base+query, "staging-deployment-history")
            opener.assert_not_called()
        self.assertEqual(client._url(base+"page=23&per_page=45"), seed.common.API_ORIGIN+base+"page=23&per_page=45")

    def test_history_boundaries_include_exact_full_last_and_1000(self):
        for size in (1, 29, 30, 31, 44, 45, 46, 60, 84, 85, 86, 89, 90, 91, 989, 990, 991, 998, 999, 1000):
            with self.subTest(count=size):
                ids, requests = self._history_ids(size), []
                self.assertEqual(self._read_history_responses(self._history_responses(ids), requests), sorted(ids))
                self.assertEqual(len(requests), (size+44)//45)

    def test_history_saved_digest_independent_of_prior_page_sizes_and_order(self):
        ids = self._history_ids(84)
        current = self._read_history_responses(self._history_responses(ids[22:] + ids[:22]), [])
        for width, count in ((10, 9), (22, 4), (30, 3)):
            pages = [ids[i:i+width] for i in range(0, len(ids), width)]
            self.assertEqual(len(pages), count)
            previous = sorted(value for page in pages for value in page)
            self.assertEqual(current, previous)
            self.assertEqual(seed.common.sha256_value(current), seed.common.sha256_value(previous))
        changed = self._read_history_responses(self._history_responses(ids[:-1]+[REMOVE]), [])
        self.assertEqual(len(changed), len(current))
        self.assertNotEqual(seed.common.sha256_value(current), seed.common.sha256_value(changed))

    def test_history_rejects_invalid_or_changing_totals(self):
        for value in (0, -1, True, "46", 1001, None):
            pages, requests = self._history_responses(self._history_ids(46)), []
            pages[0]["meta"]["total"] = value
            with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-incomplete"):
                self._read_history_responses(pages, requests)
            self.assertEqual(len(requests), 1)
        pages = self._history_responses(self._history_ids(46))
        pages[1]["meta"]["total"] = 47
        with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-incomplete"):
            self._read_history_responses(pages, [])

    def test_history_rejects_short_long_and_incomplete_pages(self):
        for mode in ("short", "long", "absent", "empty", "extra", "wrong-shape"):
            with self.subTest(mode=mode):
                pages = self._history_responses(self._history_ids(46))
                if mode == "short":
                    pages[0]["deployments"].pop()
                elif mode == "long":
                    pages[0]["deployments"] += pages[1]["deployments"]
                elif mode == "absent":
                    pages[0].pop("links")
                elif mode == "empty":
                    pages[1]["deployments"] = []
                elif mode == "extra":
                    pages[1]["links"] = {"pages": {"next": seed.common.API_ORIGIN+self.client().history_path(3)}}
                else:
                    pages[1]["deployments"] = {}
                with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-(pagination|incomplete)"):
                    self._read_history_responses(pages, [])

    def test_history_rejects_wrong_next_link_before_another_get(self):
        for mode in ("repeated", "skip", "other-origin", "another-width", "filter"):
            pages, requests = self._history_responses(self._history_ids(46)), []
            next_link = pages[0]["links"]["pages"]["next"]
            pages[0]["links"]["pages"]["next"] = {
                "repeated": next_link.replace("page=2", "page=1"),
                "skip": next_link.replace("page=2", "page=3"),
                "other-origin": next_link.replace(seed.common.API_ORIGIN, "https://foreign.invalid"),
                "another-width": next_link.replace("per_page=45", "per_page=30"),
                "filter": next_link+"&phase=ACTIVE",
            }[mode]
            with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-pagination"):
                self._read_history_responses(pages, requests)
            self.assertEqual(len(requests), 1)

    def test_history_rejects_duplicate_and_noncanonical_ids(self):
        ids = self._history_ids(46)
        for value in (ids[0], ids[29], ids[44], "00000000-0000-0000-0000-000000000000",
                      "ABCDEFAB-2222-4222-8222-222222222222", 17, None):
            pages = self._history_responses(ids)
            pages[1]["deployments"][0]["id"] = value
            with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-duplicate"):
                self._read_history_responses(pages, [])

    def test_history_rejects_hidden_1001st_on_last_allowed_page(self):
        pages = self._history_responses(self._history_ids(1001))
        self.assertEqual(len(pages), 23)
        for page in pages:
            page["meta"]["total"] = 1000
        requests = []
        with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-incomplete"):
            self._read_history_responses(pages, requests)
        self.assertEqual(len(requests), 23)

    def test_history_duplicate_across_first_and_last_pages(self):
        pages = self._history_responses(self._history_ids(1000))
        pages[-1]["deployments"][-1] = pages[0]["deployments"][0]
        with self.assertRaisesRegex(seed.setup.Refused, "deployment-history-duplicate"):
            self._read_history_responses(pages, [])

    def test_history_retains_provider_body_limit(self):
        pages = self._history_responses([OLD_ID])
        limit = 4 * 1024 * 1024
        self.assertEqual(self._read_history_responses(pages, [], limit), [OLD_ID])
        with self.assertRaisesRegex(seed.common.ReleaseError, "provider-invalid:size"):
            self._read_history_responses(pages, [], limit+1)

    def test_full_signed_shape_and_inverse(self):
        self.begin()
        candidate = self.provider.sent[0]
        self.assertEqual(candidate["jobs"][:-1], self.base["jobs"])
        self.assertEqual(dict(candidate, jobs=self.base["jobs"]), self.base)
        added = candidate["jobs"][-1]
        self.assertEqual((added["kind"], added["instance_count"], added["run_command"], added["image"]["digest"]),
                         ("POST_DEPLOY", 1, seed.seed_job_frame.COMMAND, seed.WEB))
        self.assertEqual([v["value"] for v in added["envs"]], ["${staging-owner.DATABASE_PRIVATE_URL}", "staging", self.window["id"]])
        self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.op.change("remove", self.client(True), self.reservation)
        self.assertEqual(self.provider.sent[1], self.base)
        self.assertEqual(self.op.confirm_cleanup(self.client())["result"], "original-spec-and-health-verified")
        self.runner.health.assert_called_once_with(self.world.target["origin"])
        self.assertEqual(len(self.provider.sent), 2)

    def test_same_app_target_and_encrypted_original_required(self):
        bad = {**self.world.target, "postgres_id": VK}
        with self.assertRaises(seed.setup.Refused):
            seed.verify_original(bad, self.prior_id)
        env = next(e for c in self.world.spec["services"] for e in c["envs"] if e["type"] == "SECRET")
        env["value"] = "REDACTED"
        with self.assertRaisesRegex(seed.setup.Refused, "unreplayable"):
            seed.verify_baseline(self.world.spec, self.world.target, self.world.template, self.images)

    def test_private_target_and_earlier_receipt_bind_every_identity_before_readback(self):
        path = self.directory / "reviewed-receipts.json"
        def use(target=None, data=None):
            path.write_bytes(seed.encoded({"receipt": self.prior if data is None else data}))
            return seed.prior_deployment(target or self.world.target, self.directory, self.runner, path)
        with self.assertRaisesRegex(seed.setup.Refused, "original-staging-receipt-required"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)
        self.assertEqual(use(), self.prior_id)
        for key in ("postgres_id", "valkey_id", "vpc_id", "app_id", "origin"):
            with self.subTest(key=key), self.assertRaises(seed.setup.Refused):
                use({**self.world.target, key: INSTALL})
        for key, changed in (("candidate_deployment_sha256", "e"*64), ("run_id", "2345678"),
                             ("candidate_source_sha", "e"*40), ("after_spec_sha256", "e"*64)):
            with self.subTest(key=key), self.assertRaises(seed.setup.Refused):
                use(data={**self.prior, key: changed})
        with self.assertRaisesRegex(seed.setup.Refused, "prior-staging-deployment-changed"):
            self.surface.original({"deployment": INSTALL, "spec": self.base})
        # Even a mutually consistent new receipt and new local deployment cannot adopt a new original.
        forged = {**self.prior, "candidate_deployment_sha256": seed.common.sha256_text(INSTALL)}
        with mock.patch.object(seed, "STAGE_RECEIPT", seed.common.sha256_bytes(seed.contract.receipt_bytes(forged))):
            with self.assertRaisesRegex(seed.setup.Refused, "original-resource-changed"):
                use(data=forged)

    def test_restart_original_cannot_be_replaced_with_new_provider_deployment(self):
        self.op.prepare(self.client())
        self.assertEqual(seed.prior_deployment(self.world.target, self.directory, self.runner, None), self.prior_id)
        baseline = self.op.saved("baseline")
        baseline["original"]["deployment"] = INSTALL
        self.op.path("baseline").write_bytes(seed.encoded(baseline))
        with self.assertRaisesRegex(seed.setup.Refused, "original-baseline-drift"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)
        baseline["prior_deployment_sha256"] = seed.common.sha256_text(INSTALL)
        self.op.path("baseline").write_bytes(seed.encoded(baseline))
        with self.assertRaisesRegex(seed.setup.Refused, "original-resource-changed"):
            seed.prior_deployment(self.world.target, self.directory, self.runner, None)

    def test_only_disabled_deploy_on_push_and_job_env_defaults_normalize(self):
        desired = seed.installed(self.base, self.window["id"])
        observed = copy.deepcopy(desired)
        observed["jobs"][-1]["image"]["deploy_on_push"] = {}
        for env in observed["jobs"][-1]["envs"]:
            del env["scope"], env["type"]
        seed.same_spec(observed, desired, "drift")
        observed["jobs"][-1]["image"]["deploy_on_push"] = {"enabled": True}
        with self.assertRaises(seed.setup.Refused):
            seed.same_spec(observed, desired, "drift")

    def test_private_input_and_installation_fences(self):
        self.op.prepare(self.client())
        with self.assertRaisesRegex(seed.setup.Refused, "writer-capability"):
            self.op.change("install", self.client(), self.reservation)
        self.window["stop_collection"] = int(time.time()) - 1
        with self.assertRaisesRegex(seed.setup.Refused, "expired"):
            self.op.change("install", self.client(True), self.reservation)
        self.window["stop_collection"] += 1000
        self.world.inventory_hook = lambda w: None
        self.world.updated = "2026-10-07T12:00:01Z"
        with self.assertRaisesRegex(seed.setup.Refused, "baseline-changed"):
            self.op.change("install", self.client(True), self.reservation)
        self.assertEqual(self.provider.sent, [])

    def http_refusal(self, phase, status, request_id, *, matching=False, collision=False):
        from urllib.error import HTTPError
        self.op.prepare(self.client())
        if phase == "remove":
            self.op.change("install", self.client(True), self.reservation)
            self.op.result(self.client(), close=True)
        provider_open = self.provider.open
        attempted = []

        def answer(request, timeout):
            if request.get_method() == "PUT":
                attempted.append(True)
                if matching:
                    # Simulate an independently visible, otherwise identical deployment.
                    provider_open(request, timeout)
                if collision:
                    self.op.publish("install-http", {"prior": "kept"})
                raise HTTPError("https://example.invalid/redacted", status, "sensitive-message",
                                {"x-request-id": request_id}, io.BytesIO(b"sensitive-body"))
            return provider_open(request, timeout)

        with mock.patch.object(self.provider, "open", side_effect=answer):
            with self.assertRaises(seed.common.ReleaseError) as caught:
                self.op.change(phase, self.client(True), self.reservation)
            with self.assertRaises((OSError, seed.setup.Refused)):
                self.op.change(phase, self.client(True), self.reservation)
        self.assertEqual(attempted, [True])
        self.assertTrue(self.op.path(phase + "-intent").is_file())
        for suffix in ("-ack", "-unsent", "-readback"):
            self.assertFalse(self.op.path(phase + suffix).exists())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertFalse(self.op.path("install-unsent").exists())
        return caught.exception

    def check_rejected_deployment(self, phase):
        error = self.http_refusal(phase, 403, INSTALL, matching=True)
        self.assertEqual(error.reason, "provider-rejected")
        self.assertEqual(self.world.active, INSTALL if phase == "install" else REMOVE)
        before = {name: self.op.path(phase + name).read_bytes() for name in ("-intent", "-http")}
        for _ in range(2):
            restarted = seed.Installation(self.directory, self.surface, self.runner)
            with self.assertRaisesRegex(seed.setup.Refused, "provider-rejection-on-record"):
                restarted.reconcile(phase, self.client(), self.reservation)
            self.assertEqual(restarted.saved(phase + "-incident")["status"], "cleanup-pending-owner-reconciliation")
            for name, data in before.items():
                self.assertEqual(restarted.path(phase + name).read_bytes(), data)
            for name in (phase + "-ack", phase + "-readback", "cleanup"):
                self.assertFalse(restarted.path(name).exists())
            self.assertEqual(restarted.result_exists(), phase == "remove")
        self.assertEqual(len(self.provider.sent), 1 if phase == "install" else 2)

    def test_rejected_install_cannot_claim_matching_deployment(self):
        self.check_rejected_deployment("install")

    def test_rejected_remove_cannot_claim_matching_deployment(self):
        self.check_rejected_deployment("remove")

    def test_uncertain_install_can_recover_matching_deployment(self):
        error = self.http_refusal("install", 503, INSTALL, matching=True)
        self.assertIsInstance(error, seed.common.AmbiguousMutation)
        self.assertFalse(self.op.path("install-http").exists())
        restarted = seed.Installation(self.directory, self.surface, self.runner)
        self.assertEqual(restarted.reconcile("install", self.client(), self.reservation)["to"], INSTALL)
        self.assertEqual(restarted.saved("install-readback")["ack"], restarted.saved("install-ack"))
        self.assertEqual(len(self.provider.sent), 1)

    def test_cancellation_preserves_marker_when_expiry_and_rejection_conflict(self):
        _, private, owner = self.reserve_then_expire_before_send()
        before = private.read_bytes()
        self.op.publish("install-http", {"intent_sha256": seed.common.sha256_value(self.op.saved("install-intent")),
                                         "status": 403})
        with self.assertRaisesRegex(seed.setup.Refused, "provider-rejection-on-record"):
            owner.execute("cancel-before-install", self.client())
        self.assertEqual(private.read_bytes(), before)
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(self.provider.sent, [])

    def test_orphan_rejection_cannot_cancel_unused_reservation(self):
        self.next_window()
        current = self.reopen("reserve")
        before = self.private.read_bytes()
        current.publish("remove-http", {})
        with self.assertRaisesRegex(seed.setup.Refused, "provider-rejection-on-record"):
            self.reopen("cancel-before-install")
        self.assertEqual(self.private.read_bytes(), before)
        self.assertFalse(current.path("cleanup").exists())
        self.assertEqual(self.provider.sent, [])

    def test_orphan_rejection_cannot_start_installation(self):
        self.next_window()
        current = self.reopen("reserve")
        current.publish("install-http", {})
        with self.assertRaisesRegex(seed.setup.Refused, "provider-rejection-on-record"):
            self.reopen("install")
        self.assertFalse(current.path("install-intent").exists())
        self.assertEqual(self.provider.sent, [])

    def test_late_rejection_cannot_clear_owner_marker(self):
        _, private, owner = self.reserve_then_expire_before_send()
        before = private.read_bytes()
        with mock.patch.object(owner, "finish", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                owner.execute("cancel-before-install", self.client())
        self.assertTrue(self.op.path("cleanup").is_file())
        self.runner.release_idle.side_effect = lambda: self.op.publish("install-http", {})
        with self.assertRaisesRegex(seed.setup.Refused, "provider-rejection-on-record"):
            owner.finish()
        self.assertEqual(private.read_bytes(), before)
        self.assertEqual(self.provider.sent, [])

    def test_refused_install_retains_only_bounded_provider_evidence(self):
        error = self.http_refusal("install", 422, INSTALL)
        self.assertEqual(error.reason, "provider-rejected")
        evidence = self.op.saved("install-http")
        self.assertEqual(evidence, {"intent_sha256": seed.common.sha256_value(self.op.saved("install-intent")),
                                    "status": 422, "request_id": INSTALL})
        with self.assertRaises(seed.setup.Refused):
            self.op.no_submission_history(self.op.baseline(), self.window)
        with self.assertRaisesRegex(seed.setup.Refused, "no-unique-new-deployment"):
            self.op.reconcile("install", self.client(), self.reservation)
        self.assertTrue(self.op.path("install-incident").exists())

    def test_refused_removal_discards_malformed_request_id(self):
        self.http_refusal("remove", 403, "sensitive-message")
        self.assertEqual(self.op.saved("remove-http"),
                         {"intent_sha256": seed.common.sha256_value(self.op.saved("remove-intent")), "status": 403})

    def test_uncertain_provider_failures_are_not_rejections(self):
        error = self.http_refusal("install", 503, INSTALL)
        self.assertIsInstance(error, seed.common.AmbiguousMutation)
        self.assertFalse(self.op.path("install-http").exists())

    def test_refusal_evidence_cannot_replace_intent_or_authorize_retry(self):
        error = self.http_refusal("install", 400, INSTALL, collision=True)
        self.assertEqual(error.reason, "provider-rejected")
        self.assertEqual(self.op.saved("install-http"), {"prior": "kept"})

    def test_timeout_consumes_persistent_intent_and_read_only_reconciliation(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        self.assertTrue(self.op.path("install-intent").exists())
        self.assertFalse(self.op.path("install-ack").exists())
        with self.assertRaises((OSError, seed.setup.Refused)):
            self.op.change("install", self.client(True), self.reservation)
        self.assertEqual(len(self.provider.sent), 1)

    def test_cleanup_after_failed_deployment_with_original_active(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())
        self.assertEqual(self.provider.sent[-1], self.base)

    def test_restart_after_lost_install_and_remove_responses(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        for phase in ("install", "remove"):
            with self.assertRaises(seed.common.AmbiguousMutation):
                self.op.change(phase, self.client(True), self.reservation)
            self.op = seed.Installation(self.directory, self.surface, self.runner)
            self.assertFalse(self.op.path(phase+"-ack").exists())
            self.op.reconcile(phase, self.client(), self.reservation)
            self.assertEqual(self.op.saved(phase+"-readback")["evidence"], "provider-deployment-history")
            if phase == "install":
                self.op.result(self.client(), close=True)
        self.assertEqual(len(self.provider.sent), 2)
        self.op.confirm_cleanup(self.client())

    def test_restart_before_indivisible_intent_can_prepare_install_or_cleanup(self):
        self.op.prepare(self.client())
        for phase in ("install", "remove"):
            publish = self.op.publish
            def crash(name, record):
                if name == phase + "-intent":
                    raise InterruptedError
                publish(name, record)
            with mock.patch.object(self.op, "publish", side_effect=crash), self.assertRaises(InterruptedError):
                self.op.change(phase, self.client(True), self.reservation)
            self.assertFalse(self.op.path(phase + "-intent").exists())
            self.op = seed.Installation(self.directory, self.surface, self.runner)
            self.op.change(phase, self.client(True), self.reservation)
            if phase == "install":
                self.op.result(self.client(), close=True)
        self.op.confirm_cleanup(self.client())
        self.assertEqual(len(self.provider.sent), 2)

    def test_install_deadline_checked_after_history_and_at_final_transport(self):
        self.op.prepare(self.client())
        for edge in ("history", "intent"):
            now = [self.window["opens"]+1]
            client = self.client(True)
            owner, operation = (client, "history") if edge == "history" else (self.op, "publish")
            original = getattr(owner, operation)
            def advance(*args):
                result = original(*args)
                now[0] = self.window["stop_collection"]
                return result
            with mock.patch.object(seed.time, "time", side_effect=lambda: now[0]), mock.patch.object(owner, operation, side_effect=advance):
                with self.assertRaisesRegex(seed.setup.Refused, "expired"):
                    self.op.change("install", client, self.reservation)
            self.assertEqual(self.provider.sent, [])
            self.assertEqual(self.op.path("install-intent").exists(), edge == "intent")

    def test_stale_put_reply_cannot_poison_actual_fresh_removal(self):
        self.begin()
        self.op.result(self.client(), close=True)
        client = self.client(True)
        send = client.send_once
        def stale(*args):
            response = send(*args)
            response["app"]["active_deployment"]["id"] = OLD_ID
            return response
        with mock.patch.object(client, "send_once", side_effect=stale), self.assertRaisesRegex(seed.setup.Refused, "ambiguous"):
            self.op.change("remove", client, self.reservation)
        self.assertFalse(self.op.path("remove-ack").exists())
        op = seed.Installation(self.directory, self.surface, self.runner)
        self.assertEqual(op.reconcile("remove", self.client(), self.reservation)["to"], REMOVE)
        op.confirm_cleanup(self.client())
        self.assertEqual(len(self.provider.sent), 2)

    def test_restart_unknown_lineage_two_matches_or_absent_stays_incident(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        op = seed.Installation(self.directory, self.surface, self.runner)
        good = copy.deepcopy(self.world.deployments[INSTALL])
        for mode in ("absent", "second", "clone", "wrong-prior", "mismatched-spec", "preexisting"):
            with self.subTest(mode=mode):
                self.world.deployments.pop(REMOVE, None)
                self.world.deployments[INSTALL] = copy.deepcopy(good)
                if mode == "absent":
                    del self.world.deployments[INSTALL]
                elif mode == "second":
                    self.world.deployments[REMOVE] = dict(good, id=REMOVE)
                elif mode == "clone":
                    self.world.deployments[INSTALL]["cloned_from"] = OLD_ID
                elif mode == "wrong-prior":
                    self.world.deployments[INSTALL]["previous_deployment_id"] = PG
                elif mode == "mismatched-spec":
                    self.world.deployments[INSTALL]["spec"]["jobs"][-1]["run_command"] += " extra"
                else:
                    self.world.deployments[INSTALL]["created_at"] = "1980-01-01T00:00:00Z"
                with self.assertRaises(seed.setup.Refused):
                    op.reconcile("install", self.client(), self.reservation)
                self.assertFalse(op.path("install-ack").exists())
                self.assertEqual(op.saved("install-incident")["status"], "cleanup-pending-owner-reconciliation")
        self.assertEqual(len(self.provider.sent), 1)

    def test_changed_failed_deployment_cannot_authorize_cleanup(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        self.world.deployments[INSTALL]["spec"]["jobs"][-1]["kind"] = "SCHEDULED"
        with self.assertRaisesRegex(seed.setup.Refused, "failed-install-drift"):
            self.op.result(self.client(), close=True)
        self.assertEqual(len(self.provider.sent), 1)

    def test_verified_provider_return_needs_no_second_submission(self):
        self.begin()
        self.world.active = OLD_ID
        self.world.spec = copy.deepcopy(self.base)
        with self.assertRaisesRegex(seed.setup.Refused, "not-terminal"):
            self.op.confirm_provider_return(self.client(), self.reservation)
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        receipt = self.op.confirm_provider_return(self.client(), self.reservation)
        self.assertEqual(receipt["result"], "provider-return-original-and-health-verified")
        with self.assertRaisesRegex(seed.setup.Refused, "installation-already-closed"):
            self.op.change("remove", self.client(True), self.reservation)
        self.assertEqual(len(self.provider.sent), 1)

    def test_lost_install_ack_then_provider_restores_original_can_close_without_put(self):
        self.op.prepare(self.client())
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.op.change("install", self.client(True), self.reservation)
        self.world.active, self.world.spec = OLD_ID, copy.deepcopy(self.base)
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        restarted = seed.Installation(self.directory, self.surface, self.runner)
        self.world.deployments[REMOVE] = dict(self.world.deployments[INSTALL], id=REMOVE)
        with self.assertRaisesRegex(seed.setup.Refused, "no-unique-new-deployment"):
            restarted.reconcile("install", self.client(), self.reservation)
        del self.world.deployments[REMOVE]
        self.world.spec["jobs"][0]["run_command"] = "changed"
        with self.assertRaisesRegex(seed.setup.Refused, "failed-desired-spec-drift"):
            restarted.reconcile("install", self.client(), self.reservation)
        self.world.spec = copy.deepcopy(self.base)
        self.assertEqual(restarted.reconcile("install", self.client(), self.reservation)["to"], INSTALL)
        self.assertTrue(restarted.saved("install-readback")["original_already_returned"])
        restarted.confirm_provider_return(self.client(), self.reservation)
        self.assertEqual(restarted.saved("cleanup")["result"],"provider-return-original-and-health-verified")
        self.assertEqual(len(self.provider.sent),1)

    def test_cleanup_requires_actual_accepted_deployment_and_healthy_return(self):
        self.begin()
        self.op.result(self.client(), close=True)
        self.window["id"] = REMOVE
        with self.assertRaisesRegex(seed.setup.Refused, "reservation-changed"):
            self.op.change("remove", self.client(True), self.reservation)
        self.window["id"] = self.op.saved("install-intent")["window"]["id"]
        self.op.change("remove", self.client(True), self.reservation)
        self.runner.health.side_effect = seed.setup.Refused("synthetic-probe")
        with self.assertRaisesRegex(seed.setup.Refused, "synthetic-probe"):
            self.op.confirm_cleanup(self.client())
        self.assertFalse(self.op.path("cleanup").exists())

    def process(self, platform=1):
        payload = {"version": 1, "purpose": "seed_diagnostic", "diagnostic_only": True,
                   "writes": False, "complete_visibility": True, "session_before_after_match": True, "session_disposed": True,
                   "permissions": {"expected_count": 141, "missing": [], "state": "clear"},
                   "reseller": {**dict.fromkeys(output.COUNTS, 0), output.COUNTS[0]: platform,
                                "state": "clear" if platform == 1 else "conflict"}}
        return seed.encoded(payload)+b"\n"

    def archive(self, platform=1):
        raw = self.process(platform)
        prefix = (self.world.deployments[INSTALL]["created_at"]+" REREPLY_SEED_V1 "+self.window["id"]+" "+f"{platform:032x} ").encode()
        content = base64.b64encode(raw)
        chunks = [content[i:i+512] for i in range(0,len(content),512)]
        rows = [prefix+b"DATA "+str(i).encode()+b" "+chunk+b"\n" for i,chunk in enumerate(chunks)]
        rows.append(prefix+f"OK {len(chunks)} {len(raw)} ".encode()+hashlib.sha256(raw).hexdigest().encode()+b"\n")
        return b"".join(rows)

    def enable_archive(self):
        self.provider.log_links = ["https://"+seed.seed_job_archive.HOST+"/a/b/c/d?test=1"]

    def test_closed_output_and_execution_provenance(self):
        self.begin()
        self.enable_archive()
        entry = self.world.deployments[INSTALL]
        saved = entry["jobs"][-1]
        for field, value in (("name","rereply-other"), ("source_image_digest","sha256:"+"f"*64)):
            with self.subTest(field=field), mock.patch.dict(saved, {field:value}):
                self.assertIsNone(self.op.result(self.client()))
        with mock.patch.object(seed.seed_job_archive, "download", return_value=(b"2026-11-29T00:00:00Z fake REREPLY_SEED_V1 x\n","identity")):
            self.assertEqual(self.op.result(self.client(), close=True)["result"], "indeterminate")
        self.assertNotIn("counts", self.op.saved("result"))

    def test_first_verified_aggregate_wins_across_process_receipt_publication(self):
        self.begin()
        self.enable_archive()
        barrier = threading.Barrier(2)
        local = threading.local()
        def fetch(*args):
            barrier.wait(timeout=5)
            return self.archive(local.platform), "identity"
        def collect(platform):
            local.platform = platform
            return self.op.result(self.client())
        with mock.patch.object(seed.seed_job_archive,"download",side_effect=fetch), ThreadPoolExecutor(max_workers=2) as pool:
            left, right = list(pool.map(collect, (1,2)))
        self.assertEqual(left,right)
        self.assertEqual(left["evidence"], "successful-database-child-exit")
        self.assertIn(left["counts"]["reseller"][output.COUNTS[0]], (1,2))
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())
        resumed = seed.Installation(self.directory,self.surface,self.runner)
        self.assertEqual(resumed.result(self.client()),left)

    def test_verified_archived_child_can_survive_failed_installation(self):
        self.begin()
        self.enable_archive()
        self.world.active = OLD_ID
        self.world.deployments[INSTALL]["phase"] = "ERROR"
        archive = self.archive(2)
        blob = gzip.compress(archive)
        with mock.patch.object(seed.seed_job_archive.http.client, "HTTPSConnection") as factory:
            con = factory.return_value
            body = con.getresponse.return_value
            body.status = 200
            body.getheaders.return_value = [("Content-Encoding","gzip"),("Content-Length",str(len(blob)))]
            body.read1.side_effect = io.BytesIO(blob).read
            result = self.op.result(self.client())
            con.request.assert_called_once_with("GET","/a/b/c/d?test=1",headers={"Accept-Encoding":"identity"})
        self.assertEqual(result["evidence"], "successful-database-child-exit")
        self.assertEqual(result["counts"]["reseller"]["state"], "conflict")
        self.assertEqual(result["payload_sha256"], hashlib.sha256(self.process(2)).hexdigest())
        self.assertNotIn("historic_urls", str(result))
        self.op.change("remove", self.client(True), self.reservation)
        self.op.confirm_cleanup(self.client())

    def test_runtime_image_drift_during_read_discards_complete_frame(self):
        self.begin()
        self.enable_archive()
        def read(*args):
            self.world.deployments[INSTALL]["jobs"][-1]["source_image_digest"] = "sha256:"+"f"*64
            return self.archive(), "identity"
        with mock.patch.object(seed.seed_job_archive, "download", side_effect=read):
            result = self.op.result(self.client(), close=True)
        self.assertEqual(result["result"], "indeterminate")
        self.assertNotIn("counts", result)

    def test_provider_return_before_or_during_archive_keeps_genuine_read(self):
        for return_during in (False, True):
            with self.subTest(return_during=return_during):
                temp=self.enterContext(tempfile.TemporaryDirectory())
                directory=Path(temp)/"rereply-staging"
                directory.mkdir()
                self.op=seed.Installation(directory,self.surface,self.runner)
                self.window["custody"]=str(directory)
                self.world.active, self.world.spec=OLD_ID,copy.deepcopy(self.base)
                self.world.deployments={OLD_ID:self.world.deployment(OLD_ID,self.base,"ACTIVE")}
                self.provider.sent.clear()
                self.begin()
                self.enable_archive()
                self.world.deployments[INSTALL]["phase"]="ERROR" if not return_during else "ACTIVE"
                def returned():
                    self.world.active,self.world.spec=OLD_ID,copy.deepcopy(self.base)
                    self.world.deployments[INSTALL]["phase"]="ERROR"
                if not return_during:
                    returned()
                def fetch(*args):
                    returned()
                    return self.archive(2),"identity"
                with mock.patch.object(seed.seed_job_archive,"download",side_effect=fetch):
                    if return_during:
                        self.assertEqual(self.op.result(self.client())["result"],"verified")
                    self.op.confirm_provider_return(self.client(),self.reservation)
                self.assertEqual(self.op.require_result_closed()["result"],"verified")
                self.assertEqual(self.op.saved("cleanup")["result"],"provider-return-original-and-health-verified")
                self.assertEqual(len(self.provider.sent),1)

    def test_no_archive_before_deadline_and_expiry(self):
        self.begin()
        self.assertIsNone(self.op.result(self.client()))
        with mock.patch.object(seed.time,"time",return_value=self.window["stop_collection"]):
            self.assertEqual(self.op.result(self.client())["result"],"indeterminate")
        self.assertEqual(self.provider.sent,[seed.installed(self.base,self.window["id"])])

    def test_empty_archive_crossing_deadline_closes_slot_in_same_call(self):
        self.begin()
        current = [self.window["stop_collection"]-1]
        def empty(*args):
            current[0] = self.window["stop_collection"]
            return {"historic_urls":[]}
        client = self.client()
        with mock.patch.object(seed.time,"time",side_effect=lambda:current[0]),mock.patch.object(client,"component_archives",side_effect=empty):
            outcome = self.op.result(client)
        self.assertEqual(outcome["result"],"indeterminate")

    def test_storage_deadline_applies_when_acceptance_enters_transaction(self):
        self.begin()
        self.enable_archive()
        original = self.op.store_result
        def at_past_deadline(candidate, fallback, deadline):
            self.assertEqual(candidate["result"], "verified")
            return original(candidate, fallback, int(time.time())-1)
        with mock.patch.object(self.op, "store_result", side_effect=at_past_deadline), mock.patch.object(
                seed.seed_job_archive,"download",return_value=(self.archive(),"identity")):
            result = self.op.result(self.client())
        self.assertEqual(result["result"], "indeterminate")

    def test_persisted_verified_result_rechecks_nested_grammar(self):
        self.begin()
        self.enable_archive()
        with mock.patch.object(seed.seed_job_archive,"download",return_value=(self.archive(),"identity")):
            accepted = self.op.result(self.client())
        for path, value in ((("permissions", "missing_count"), True), (("permissions", "expected_count"), 140),
                            (("reseller", output.COUNTS[0]), -1), (("reseller", "state"), "drift"),
                            (("validated_payload_sha256",), "truncated")):
            edited = copy.deepcopy(accepted)
            target = edited["counts"]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.op.result_db() as db:
                db.execute("UPDATE result SET payload=? WHERE slot=1", (seed.encoded(edited),))
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.op.require_result_closed()

    def test_operator_cli_uses_canonical_marker_and_ordinary_one_put_clients(self):
        self.exercise_operator_cli(self.directory)

    def test_operator_cli_accepts_separate_owner_only_doctl_directory(self):
        config_directory = self.directory.parent / "credential" / "rereply-staging"
        config_directory.mkdir(parents=True)
        self.exercise_operator_cli(config_directory)
        self.assertEqual([path.name for path in config_directory.iterdir()], ["doctl.yaml"])

    def test_operator_cli_refuses_separate_config_with_extra_acl_before_client(self):
        config_directory = self.directory.parent / "credential" / "rereply-staging"
        config_directory.mkdir(parents=True)
        config = config_directory / "doctl.yaml"
        config.write_bytes(b"synthetic")
        target = self.directory / "target.json"
        target.write_bytes(seed.encoded(self.world.target))
        def check(path, runner):
            if path == config:
                raise seed.setup.Refused("private-state-access")
        with mock.patch.object(seed.setup, "check_private_state", side_effect=check) as checks, \
             mock.patch.object(seed, "SeedClient") as client, mock.patch.object(seed.setup, "parse_doctl_config") as parse, \
             mock.patch.dict(seed.os.environ, {}, clear=True), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(seed.main(["inspect", "--config", str(config), "--target", str(target)]), 1)
            self.assertEqual([args.args[0] for args in checks.call_args_list], [target, config])
            parse.assert_not_called()
            client.assert_not_called()
        self.assertFalse(self.op.path("baseline").exists())

    def exercise_operator_cli(self, config_directory):
        state = setup_state()
        private = self.directory / "private.json"
        config = config_directory / "doctl.yaml"
        target = self.directory / "target.json"
        private.write_bytes(seed.encoded(state))
        target.write_bytes(seed.encoded(self.world.target))
        config.write_text("context: rereply-staging\nauth-contexts:\n  rereply-staging: fixture-credential-only-xxxxxxxx\n")
        real_decode = seed.setup.object_json
        tracked_pins = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup, "object_json", side_effect=lambda raw:
                                            self.world.pins if raw == tracked_pins else real_decode(raw)))
        self.runner.release_idle, self.runner.ci = mock.Mock(), mock.Mock()
        self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0]=="status" else "a"*40)
        self.enterContext(mock.patch.object(seed.reset, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed.setup, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed, "verify_subject", return_value=self.images))
        self.enterContext(mock.patch.dict(seed.os.environ, {}, clear=True))
        client = seed.SeedClient
        self.enterContext(mock.patch.object(seed, "SeedClient", side_effect=lambda *a, **kw: client(*a, **kw, opener=self.provider)))
        stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        prior = self.directory.parent / "staging-receipts.json"
        prior.write_bytes(seed.encoded({"receipt": self.prior}))
        self.assertEqual(seed.main(["inspect", "--config", str(config), "--target", str(target),
                                    "--stage-receipts", str(prior)]), 0)
        prior.unlink()  # The protected baseline is sufficient for restart, cleanup and offline report.
        self.assertTrue(self.op.path("baseline").is_file())
        args = ["--config", str(config), "--target", str(target), "--private-file", str(private),
                "--window-id", self.window["id"]]
        def run(command, *extras):
            return seed.main([command, *args, "--confirm-maintenance-window", *extras])
        def report():
            calls = self.runner.release_idle.call_count
            with mock.patch.object(seed,"SeedClient",side_effect=AssertionError("report must not create a provider client")):
                self.assertEqual(seed.main(["report","--private-file",str(private),"--window-id",self.window["id"]]),0)
            self.assertEqual(self.runner.release_idle.call_count,calls)
            return json.loads(stdout.getvalue().splitlines()[-1])
        self.assertEqual(seed.main(["install", *args]), 1)
        self.assertEqual(run("reserve", "--stop-collection", str(self.window["stop_collection"])), 0)
        self.assertEqual(report(),{"result":"not-started","cleanup":"no-update-issued"})
        self.assertFalse(self.op.path("result").with_suffix(".sqlite").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], "seed:"+self.window["id"])
        self.assertEqual(run("install"), 0)
        self.assertEqual(run("observe"), 0)
        self.assertIn("staging seed collection pending",stdout.getvalue())
        self.assertEqual(report(),{"result":"pending","cleanup":"pending"})
        self.assertEqual(run("close-observation"), 0)
        self.assertEqual(report(),{"result":"indeterminate","cleanup":"pending"})
        altered = json.loads(private.read_bytes())
        altered["extra"] = "unrelated change"
        prior = private.read_bytes()
        private.write_bytes(seed.encoded(altered))
        self.assertEqual(run("remove"), 1)
        self.assertEqual(len(self.provider.sent), 1)
        private.write_bytes(prior)
        self.assertEqual(run("remove"), 0)
        self.assertEqual(run("finish"), 0)
        self.assertEqual(run("finish"), 0)
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(report(),{"result":"indeterminate","cleanup":"original-spec-and-health-verified"})
        tampered=self.op.saved("cleanup")
        tampered["deployment_sha256"]="e"*64
        self.op.path("cleanup").write_bytes(seed.encoded(tampered))
        self.assertEqual(seed.main(["report","--private-file",str(private),"--window-id",self.window["id"]]),1)
        self.assertEqual(self.provider.sent, [seed.installed(self.base, self.window["id"]), self.base])
        self.assertEqual(self.runner.ci.call_count, 2)

    def test_local_report_returns_only_revalidated_counts_after_cleanup(self):
        private=self.directory/"canonical.json"
        private.write_bytes(seed.encoded(setup_state()))
        self.runner.release_idle=mock.Mock()
        self.runner.git=mock.Mock(side_effect=lambda *args: "" if args[0]=="status" else "a"*40)
        decode=seed.setup.object_json
        pinned=(self.runner.root/"release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup,"object_json",side_effect=lambda raw:self.world.pins if raw==pinned else decode(raw)))
        owner=seed.seed_job_owner.OwnerWindow(self.op,private,self.window["id"],True)
        owner.execute("reserve",self.client(),self.window["stop_collection"])
        owner.execute("install",self.client(True))
        self.enable_archive()
        with mock.patch.object(seed.seed_job_archive,"download",return_value=(self.archive(2),"identity")):
            accepted=owner.execute("observe",self.client())
        owner.execute("remove",self.client(True))
        owner.execute("finish",self.client())
        with mock.patch.object(self.runner,"release_idle",side_effect=AssertionError):
            result=seed.owner_report(self.runner,private,self.window["id"])
        self.assertEqual(result,{"result":"verified","permissions":accepted["counts"]["permissions"],
            "reseller":accepted["counts"]["reseller"],"cleanup":"original-spec-and-health-verified"})
        with self.assertRaises(seed.setup.Refused):
            seed.owner_report(self.runner,private,REMOVE)

    def test_unissued_owner_cancellation_after_reserve_and_expiry(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        self.runner.release_idle = mock.Mock()
        for expired in (False, True):
            with self.subTest(expired=expired):
                for name in ("baseline", "owner", "cleanup"):
                    self.op.path(name).unlink(missing_ok=True)
                private.write_bytes(seed.encoded(state))
                owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
                owner.execute("reserve", self.client(), self.window["stop_collection"])
                clock = self.window["stop_collection"] + 1 if expired else self.window["opens"] + 65
                with mock.patch.object(seed.time, "time", return_value=clock):
                    owner.execute("cancel-before-install", self.client())
                    owner.execute("cancel-before-install", self.client())
                self.assertEqual(self.op.saved("cleanup")["result"], "no-submission-original-and-health-verified")
                self.assertEqual(json.loads(private.read_bytes()), state)
                self.assertEqual(self.provider.sent, [])

    def test_lost_install_reply_cannot_cancel_as_unused(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            owner.execute("install", self.client(True))
        self.assertFalse(self.op.path("install-unsent").exists())
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)
        self.assertEqual(len(self.provider.sent), 1)

    def reserve_then_expire_before_send(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0] == "status" else "a" * 40)
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        publish = self.op.publish
        clock = [self.window["opens"] + 65]

        def expire_after_intent(name, value):
            publish(name, value)
            if name == "install-intent":
                clock[0] = self.window["stop_collection"]

        with mock.patch.object(self.op, "publish", side_effect=expire_after_intent), \
             mock.patch.object(seed.time, "time", side_effect=lambda: clock[0]), \
             self.assertRaisesRegex(seed.setup.Refused, "expired"):
            owner.execute("install", self.client(True))
        self.assertEqual(self.provider.sent, [])
        self.assertTrue(self.op.path("install-intent").is_file())
        return state, private, owner

    def test_cancel_install_that_expired_before_network(self):
        state, private, owner = self.reserve_then_expire_before_send()
        with self.assertRaisesRegex(seed.setup.Refused, "refused-before-send"):
            owner.execute("recover-install", self.client())
        owner.execute("cancel-before-install", self.client())
        owner.execute("cancel-before-install", self.client())
        self.assertEqual(self.op.saved("cleanup")["result"], "no-submission-original-and-health-verified")
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(self.provider.sent, [])
        decode = seed.setup.object_json
        pinned = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        with mock.patch.object(seed.setup, "object_json", side_effect=lambda raw: self.world.pins if raw == pinned else decode(raw)):
            self.assertEqual(seed.owner_report(self.runner, private, self.window["id"]),
                             {"result": "not-started", "cleanup": "no-submission-original-and-health-verified"})

    def test_missing_partial_or_contradictory_unsent_evidence_keeps_reservation(self):
        _, private, owner = self.reserve_then_expire_before_send()
        proof = self.op.path("install-unsent")
        complete = proof.read_bytes()
        proof.unlink()
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        for damaged in (b"{}", complete[:12], seed.encoded({"intent_sha256": "0" * 64})):
            with self.subTest(damaged=damaged):
                proof.write_bytes(damaged)
                with self.assertRaises((seed.setup.Refused, seed.common.ReleaseError)):
                    owner.execute("cancel-before-install", self.client())
                self.assertFalse(self.op.path("cleanup").exists())
        proof.write_bytes(complete)
        self.op.publish("install-ack", {})
        with self.assertRaisesRegex(seed.setup.Refused, "may-have-been-submitted"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)

    def test_unsent_readback_rejects_unrelated_history_even_when_original_is_active(self):
        _, private, owner = self.reserve_then_expire_before_send()
        def change_history(origin):
            self.world.deployments[REMOVE] = self.world.deployment(REMOVE, self.world.spec, "CANCELED")
        self.runner.health.side_effect = change_history
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(json.loads(private.read_bytes())["pending_operation"], owner.marker)
        self.assertEqual(self.provider.sent, [])

    def test_interrupted_owner_registration_can_close_exact_unmarked_state(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        with mock.patch.object(seed.setup, "save_private", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            owner.execute("reserve", self.client(), self.window["stop_collection"])
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertTrue(self.op.path("owner").exists())
        with mock.patch.object(seed.time, "time", return_value=self.window["stop_collection"]+1):
            private.write_bytes(seed.encoded(dict(state, pending_operation="other")))
            with self.assertRaisesRegex(seed.setup.Refused, "owner-marker-lost"):
                owner.execute("cancel-before-install", self.client())
            private.write_bytes(seed.encoded(dict(state, extra="drift")))
            with self.assertRaisesRegex(seed.setup.Refused, "unmarked-original-drift"):
                owner.execute("cancel-before-install", self.client())
            private.write_bytes(seed.encoded(state))
            owner.execute("cancel-before-install", self.client())
        self.assertEqual(json.loads(private.read_bytes()), state)
        self.assertEqual(self.provider.sent, [])

    def test_registered_operator_must_survive_cleanup_or_unused_cancellation(self):
        state = setup_state()
        private = self.directory / "canonical.json"
        private.write_bytes(seed.encoded(state))
        self.runner.release_idle = mock.Mock()
        owner = seed.seed_job_owner.OwnerWindow(self.op, private, self.window["id"], True)
        owner.execute("reserve", self.client(), self.window["stop_collection"])
        with mock.patch.object(self.runner, "git", return_value="f"*40), self.assertRaisesRegex(seed.setup.Refused, "registered-operator-changed"):
            owner.execute("cancel-before-install", self.client())
        self.assertFalse(self.op.path("cleanup").exists())

    # These cases reopen the registered window from disk for every command.
    def next_window(self, *, close=True):
        state, self.private, previous = self.reserve_then_expire_before_send()
        self.original_state = state
        self.first_id = previous.window_id
        if close:
            previous.execute("cancel-before-install", self.client())
        self.next_deadline = self.window["stop_collection"] + 7200
        self.enterContext(mock.patch.object(time, "time", return_value=self.next_deadline - 3600))
        self.new_id = "11111111-0000-4000-8000-000000000002"
        self.third_id = "11111111-0000-4000-8000-000000000003"
        self.saved_first = {f: f.read_bytes() for f in self.directory.iterdir() if f != self.private}
        decode = seed.setup.object_json
        pins = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup, "object_json",
                          side_effect=lambda raw: self.world.pins if raw == pins else decode(raw)))

    def reopen(self, command, *, identity=None, deadline=None):
        op = seed.Installation(self.directory, self.surface, self.runner)
        owner = seed.seed_job_owner.OwnerWindow(op, self.private, identity or self.new_id, True)
        owner.execute(command, self.client(command in ("install", "remove")),
                      deadline or (self.next_deadline if command == "reserve" else None))
        return owner.op

    def test_next_window_runs_full_cycle_on_fresh_instances(self):
        self.next_window()
        second = self.reopen("reserve")
        self.assertEqual(self.reopen("reserve").saved("owner"), second.saved("owner"))
        self.assertNotEqual(second.prefix, self.op.prefix)
        self.assertEqual(second.baseline(), self.op.baseline())
        def report():
            return seed.owner_report(self.runner, self.private, self.new_id)
        self.assertEqual(report(), {"result": "not-started", "cleanup": "no-update-issued"})
        self.reopen("install")
        self.assertEqual(self.provider.sent[0]["jobs"][-1]["envs"][-1]["value"], self.new_id)
        self.assertEqual(report(), {"result": "pending", "cleanup": "pending"})
        self.reopen("close-observation")
        self.reopen("remove")
        self.reopen("finish")
        self.assertEqual(report(), {"result": "indeterminate", "cleanup": "original-spec-and-health-verified"})
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve", identity=self.third_id)
        self.assertEqual(self.saved_first, {p: p.read_bytes() for p in self.saved_first})
        self.assertEqual(len(self.provider.sent), 2)

    def test_next_window_closed_unused_can_be_followed_by_third(self):
        self.next_window()
        second = self.reopen("reserve")
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve", identity=self.third_id)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve", deadline=self.next_deadline + 5)
        self.reopen("cancel-before-install")
        self.assertEqual(self.reopen("cancel-before-install").prefix, second.prefix)
        third = self.reopen("reserve", identity=self.third_id, deadline=self.next_deadline + 100)
        self.assertEqual(len({third.prefix, second.prefix, self.op.prefix}), 3)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("install", identity=self.first_id)
        self.reopen("cancel-before-install", identity=self.third_id)
        for identity in (self.first_id, self.new_id, self.third_id):
            self.assertEqual(seed.owner_report(self.runner, self.private, identity),
                             {"result": "not-started", "cleanup": "no-submission-original-and-health-verified"})
        self.assertEqual(self.saved_first, {p: p.read_bytes() for p in self.saved_first})
        self.assertEqual(self.provider.sent, [])

    def test_next_window_refuses_unknown_and_unclosed_submissions(self):
        self.next_window(close=False)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve")
        self.reopen("cancel-before-install", identity=self.first_id)
        self.op.path("install-unsent").unlink()
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve")
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_refuses_earlier_conflicts_and_drift(self):
        self.next_window()
        for name in ("install-ack", "install-readback", "install-incident", "remove-intent", "remove-readback",
                     "remove-ack", "remove-incident", "result.sqlite", "result.sqlite-journal"):
            path = self.op.path(name) if "." not in name else self.directory / (self.op.prefix + name)
            with self.subTest(name=name):
                path.write_bytes(b"{}")
                with self.assertRaises(seed.setup.Refused):
                    self.reopen("reserve")
                path.unlink()
        for name, key in (("owner", "state_sha256"), ("owner", "baseline_sha256"), ("cleanup", "deployment_sha256"),
                          ("install-unsent", "intent_sha256")):
            path = self.op.path(name)
            original = path.read_bytes()
            with self.subTest(record=name, field=key):
                path.write_bytes(seed.encoded(dict(json.loads(original), **{key: "0" * 64})))
                with self.assertRaises(seed.setup.Refused):
                    self.reopen("reserve")
                path.write_bytes(original)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_requires_stable_history_across_health(self):
        self.next_window()
        self.runner.health.side_effect = lambda _: self.world.deployments.update({INSTALL: {}})
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            self.reopen("reserve")
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_cancellation_after_registration_interruption(self):
        self.next_window()
        with mock.patch.object(seed.setup, "save_private", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.reopen("reserve")
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        with mock.patch.object(time, "time", return_value=self.next_deadline + 1):
            with self.assertRaises(seed.setup.Refused):
                self.reopen("reserve")
            with self.assertRaises(seed.setup.Refused):
                self.reopen("reserve", identity=self.third_id, deadline=self.next_deadline + 100)
            self.reopen("cancel-before-install")
        self.assertEqual(self.saved_first, {p: p.read_bytes() for p in self.saved_first})
        self.assertEqual(self.provider.sent, [])

    def test_next_window_binds_prior_cancelled_files_after_restart(self):
        self.next_window()
        self.reopen("reserve")
        self.op.path("install-incident").write_bytes(b"{}")
        with self.assertRaises(seed.setup.Refused):
            self.reopen("install")
        with self.assertRaises(seed.setup.Refused):
            seed.owner_report(self.runner, self.private, self.new_id)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_requires_original_operator_ancestry(self):
        self.next_window()
        allowed = False
        def git(*args):
            if args[0] == "merge-base":
                self.assertEqual(args, ("merge-base", "--is-ancestor", "a" * 40, "b" * 40))
                if not allowed:
                    raise seed.setup.Refused("unrelated-operator")
                return ""
            return "" if args[0] == "status" else "b" * 40
        self.runner.git.side_effect = git
        with self.assertRaisesRegex(seed.setup.Refused, "unrelated-operator"):
            self.reopen("reserve")
        allowed = True
        second = self.reopen("reserve")
        self.assertEqual(second.saved("owner")["operator_sha"], "b" * 40)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("cancel-before-install", identity=self.first_id)
        self.reopen("cancel-before-install")
        self.assertEqual(self.provider.sent, [])

    def test_next_window_blocks_install_if_history_changed_after_reservation(self):
        self.next_window()
        current = self.reopen("reserve")
        self.world.deployments[REMOVE] = {}
        for command in ("reserve", "install"):
            with self.subTest(command=command), self.assertRaisesRegex(seed.setup.Refused, "history"):
                self.reopen(command)
        self.assertFalse(current.path("install-intent").exists())
        self.assertEqual(self.provider.sent, [])

    def test_next_window_changed_metadata_cannot_poison_new_baseline(self):
        self.next_window()
        observed = self.op.baseline()
        with mock.patch.object(self.surface, "read", return_value=dict(observed, updated="2029-01-05T00:00:00Z")):
            with self.assertRaisesRegex(seed.setup.Refused, "baseline"):
                self.reopen("reserve")
        self.assertEqual(set(self.directory.iterdir()), set(self.saved_first) | {self.private})
        self.reopen("reserve")
        self.reopen("cancel-before-install")
        self.assertEqual(self.provider.sent, [])

    def test_next_window_rechecks_parent_after_health(self):
        self.next_window()
        self.runner.health.side_effect = lambda _: self.op.path("remove-incident").write_bytes(b"{}")
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve")
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_no_predecessor_intent_still_checks_history(self):
        self.next_window()
        self.reopen("reserve")
        self.reopen("cancel-before-install")
        third = self.reopen("reserve", identity=self.third_id)
        self.world.deployments[REMOVE] = {}
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            self.reopen("install", identity=self.third_id)
        self.assertFalse(third.path("install-intent").exists())
        self.assertEqual(self.provider.sent, [])

    def test_next_window_no_new_slot_while_old_marker_remains(self):
        self.next_window(close=False)
        with mock.patch.object(seed.setup, "save_private", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.reopen("cancel-before-install", identity=self.first_id)
        self.assertTrue(self.op.path("cleanup").is_file())
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve")
        self.reopen("cancel-before-install", identity=self.first_id)
        self.reopen("reserve")
        self.reopen("cancel-before-install")
        self.assertEqual(self.provider.sent, [])

    def next_window_cli(self):
        self.next_window()
        path = self.directory / "target.json"
        path.write_bytes(seed.encoded(self.world.target))
        config = self.directory / "doctl.yaml"
        config.write_text("context: rereply-staging\nauth-contexts:\n  rereply-staging: fixture-credential-only-xxxxxxxx\n")
        self.runner.ci = mock.Mock()
        self.enterContext(mock.patch.object(seed.reset, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed.setup, "Runner", return_value=self.runner))
        self.enterContext(mock.patch.object(seed, "verify_subject", return_value=self.images))
        self.enterContext(mock.patch.dict(seed.os.environ, {}, clear=True))
        client = seed.SeedClient
        self.enterContext(mock.patch.object(seed, "SeedClient", side_effect=lambda *a, **kw: client(*a, **kw, opener=self.provider)))
        output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        local = ["--private-file", str(self.private), "--window-id", self.new_id]
        args = [*local, "--config", str(config), "--target", str(path), "--confirm-maintenance-window"]
        return output, errors, local, args

    def rejected_cli(self, phase, status):
        output, errors, local, args = self.next_window_cli()
        self.assertEqual(seed.main(["reserve", *args, "--stop-collection", str(self.next_deadline)]), 0)
        if phase == "remove":
            self.assertEqual(seed.main(["install", *args]), 0)
            self.assertEqual(seed.main(["close-observation", *args]), 0)
        attempts = []
        send = self.provider.open

        def answer(request, timeout):
            if request.get_method() == "PUT":
                attempts.append(True)
                raise seed.urllib.error.HTTPError("https://example.invalid/private", status, "private",
                    {"x-request-id": INSTALL if phase == "install" else "private"}, io.BytesIO(b"private"))
            return send(request, timeout)

        with mock.patch.object(self.provider, "open", side_effect=answer):
            self.assertEqual(seed.main([phase, *args]), 1)
        self.assertEqual(attempts, [True])
        current = self.op.reopen(self.private, self.new_id)
        self.assertFalse(current.path("install-unsent").exists())
        self.assertFalse(current.path("cleanup").exists())
        before = {p: p.read_bytes() for p in self.directory.iterdir()}
        with mock.patch.object(seed, "SeedClient", side_effect=AssertionError("Unexpected provider call")):
            self.assertEqual(seed.main(["report", *local]), 0)
        self.assertEqual(before, {p: p.read_bytes() for p in self.directory.iterdir()})
        return current, errors.getvalue().splitlines(), json.loads(output.getvalue().splitlines()[-1])

    def test_denial_install_reports_only_phase_and_status(self):
        current, errors, report = self.rejected_cli("install", 403)
        self.assertEqual(current.saved("install-http")["request_id"], INSTALL)
        self.assertEqual(errors, ["staging seed install rejected (HTTP 403). Keep the reservation. Do not retry the update."])
        self.assertEqual(report, {"cleanup": "pending", "result": "pending",
                                  "provider_rejection": {"phase": "install", "status": 403}})

    def test_denial_remove_preserves_collection_and_pending_cleanup(self):
        current, errors, report = self.rejected_cli("remove", 403)
        self.assertNotIn("request_id", current.saved("remove-http"))
        self.assertEqual(errors, ["staging seed remove rejected (HTTP 403). Keep the reservation. Do not retry the update."])
        self.assertEqual(report, {"cleanup": "pending", "result": "indeterminate",
                                  "provider_rejection": {"phase": "remove", "status": 403}})

    def test_denial_uncertain_put_has_no_status(self):
        current, errors, report = self.rejected_cli("install", 503)
        self.assertFalse(current.path("install-http").exists())
        self.assertEqual(errors, ["staging seed phase refused; retain existing custody for reconciliation"])
        self.assertEqual(report, {"cleanup": "pending", "result": "pending"})

    def test_denial_report_refuses_contradictory_or_malformed_evidence(self):
        self.check_held_submission(422, successor=True)
        current = self.op.reopen(self.private, self.new_id)
        valid = current.saved("install-http")
        for change in ({"status": 503}, {"status": "403"}, {"request_id": "private"},
                       {"extra": "private"}, {"intent_sha256": "0" * 64}):
            with self.subTest(change=change):
                current.path("install-http").write_bytes(seed.encoded({**valid, **change}))
                with self.assertRaises(seed.setup.Refused):
                    seed.owner_report(self.runner, self.private, self.new_id)
        current.path("install-http").write_bytes(seed.encoded(valid))
        current.path("install-readback").write_bytes(seed.encoded({}))
        with self.assertRaises(seed.setup.Refused):
            seed.owner_report(self.runner, self.private, self.new_id)

    def test_next_window_cli_routes_successor_and_report_independently(self):
        output, _, local, args = self.next_window_cli()
        self.assertEqual(seed.main(["reserve", *args, "--stop-collection", str(self.next_deadline)]), 0)
        self.assertEqual(seed.main(["cancel-before-install", *args]), 0)
        with mock.patch.object(seed, "SeedClient", side_effect=AssertionError("Unexpected live read")):
            self.assertEqual(seed.main(["report", *local]), 0)
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1]),
                         {"result": "not-started", "cleanup": "no-submission-original-and-health-verified"})
        self.assertEqual(self.provider.sent, [])

    def test_next_window_preflight_expiry_before_or_after_owner_write(self):
        self.next_window()
        ticks = [self.next_deadline - 30]
        release_idle = self.runner.release_idle
        def expire():
            ticks[0] = self.next_deadline
        with mock.patch.object(time, "time", side_effect=lambda: ticks[0]):
            with mock.patch.object(self.runner, "release_idle") as idle:
                def count_calls():
                    if idle.call_count == 2:
                        expire()
                idle.side_effect = count_calls
                with self.assertRaisesRegex(seed.setup.Refused, "future-deadline-required"):
                    self.reopen("reserve")
            self.assertIs(self.runner.release_idle, release_idle)
            self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
            ticks[0] -= 10
            publish = seed.Installation.publish
            def publish_then_expire(op, key, value):
                publish(op, key, value)
                if key == "owner":
                    expire()
            with mock.patch.object(seed.Installation, "publish", publish_then_expire):
                with self.assertRaisesRegex(seed.setup.Refused, "future-deadline-required"):
                    self.reopen("reserve")
            self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
            self.reopen("cancel-before-install")
        self.assertEqual(self.provider.sent, [])

    def test_next_window_rejects_non_contiguous_records(self):
        self.next_window()
        (self.directory / (self.op.prefix + "3-owner.json")).write_bytes(b"{}")
        with self.assertRaisesRegex(seed.setup.Refused, "window-record-gap"):
            self.reopen("reserve")
        self.assertEqual(self.provider.sent, [])

    def test_next_window_successor_history_survives_two_unused_reservations(self):
        self.runner.release_idle = mock.Mock()
        self.runner.git = mock.Mock(return_value="a" * 40)
        self.private = self.directory / "canonical.json"
        self.private.write_bytes(seed.encoded(setup_state()))
        self.new_id = self.window["id"]
        self.next_deadline = self.window["stop_collection"]
        for i in (1, 2):
            self.new_id = f"11111111-0000-4000-8000-{i:012d}"
            self.reopen("reserve")
            self.reopen("cancel-before-install")
        self.world.deployments[REMOVE] = {}
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            self.reopen("reserve", identity="11111111-0000-4000-8000-000000000003")
        self.assertEqual(self.provider.sent, [])

    def test_next_window_ambiguous_reply_can_never_start_a_new_installation(self):
        self.next_window()
        second = self.reopen("reserve")
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.reopen("install")
        self.world.active = OLD_ID
        self.world.spec = self.base
        self.world.deployments.pop(INSTALL)
        for command in ("recover-install", "cancel-before-install"):
            with self.assertRaises(seed.setup.Refused):
                self.reopen(command)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve", identity=self.third_id)
        self.assertTrue(second.path("install-incident").is_file())
        self.assertFalse(second.path("cleanup").exists())
        self.assertFalse(second.path("install-unsent").exists())
        self.assertEqual(len(self.provider.sent), 1)

    def test_next_window_saved_baseline_must_match_registration_on_restart(self):
        self.next_window()
        current = self.reopen("reserve")
        altered = dict(current.baseline(), updated="2029-01-05T00:00:00Z")
        current.path("baseline").write_bytes(seed.encoded(dict(current.saved("baseline"), original=altered)))
        with mock.patch.object(self.surface, "read", return_value=altered):
            with self.assertRaisesRegex(seed.setup.Refused, "baseline"):
                self.reopen("install")
        self.assertFalse(current.path("install-intent").exists())
        self.assertEqual(self.provider.sent, [])

    def test_next_window_check_cancellation_history_before_and_after_health(self):
        self.next_window()
        current = self.reopen("reserve")
        self.world.deployments[REMOVE] = {}
        self.runner.health.reset_mock()
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            self.reopen("cancel-before-install")
        self.runner.health.assert_not_called()
        self.world.deployments.pop(REMOVE)
        self.runner.health.side_effect = lambda _: self.world.deployments.update({REMOVE: {}})
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            self.reopen("cancel-before-install")
        self.assertFalse(current.path("cleanup").exists())
        self.assertEqual(json.loads(self.private.read_bytes())["pending_operation"], "seed:" + self.new_id)
        self.assertEqual(self.provider.sent, [])

    def test_next_window_installation_history_must_match_registered_history(self):
        self.next_window()
        current = self.reopen("reserve")
        self.reopen("install")
        intent = current.saved("install-intent")
        intent["history"] = sorted(intent["history"] + [REMOVE])
        current.path("install-intent").write_bytes(seed.encoded(intent))
        with self.assertRaisesRegex(seed.setup.Refused, "history"):
            seed.owner_report(self.runner, self.private, self.new_id)
        self.assertEqual(len(self.provider.sent), 1)

    def test_next_window_lost_installation_reply_recovers_on_fresh_instance(self):
        self.next_window()
        self.reopen("reserve")
        self.provider.fail_response = True
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.reopen("install")
        self.provider.fail_response = False
        instant = dt.datetime.fromtimestamp(time.time(), dt.timezone.utc)
        self.world.deployments[INSTALL]["created_at"] = instant.isoformat(timespec="seconds").replace("+00:00", "Z")
        self.reopen("recover-install")
        self.assertEqual(len(self.provider.sent), 1)
        self.reopen("close-observation")
        self.reopen("remove")
        self.reopen("finish")
        self.assertEqual(len(self.provider.sent), 2)
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(seed.owner_report(self.runner, self.private, self.new_id),
                         {"result": "indeterminate", "cleanup": "original-spec-and-health-verified"})

    def test_union_seed_cancellation_preserves_pending_restore_marker(self):
        self.next_window(close=False)
        state = json.loads(self.private.read_bytes())
        self.assertEqual(state["pending_operation"], "seed:" + self.first_id)
        state["pending_operation"] = "restore-switch:" + "a" * 64
        self.private.write_bytes(seed.encoded(state))
        snapshot = {p: p.read_bytes() for p in self.directory.iterdir()}
        with self.assertRaisesRegex(seed.setup.Refused, "owner-marker-lost"):
            self.reopen("cancel-before-install", identity=self.first_id)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve")
        self.assertEqual({p: p.read_bytes() for p in self.directory.iterdir()}, snapshot)
        self.assertFalse(self.op.path("cleanup").exists())
        self.assertEqual(self.provider.sent, [])

    def check_held_submission(self, status, *, successor):
        from urllib.error import HTTPError

        if successor:
            self.next_window()
            current = self.reopen("reserve")
            saved = self.saved_first
        else:
            self.private = self.directory / "canonical.json"
            self.private.write_bytes(seed.encoded(setup_state()))
            self.runner.release_idle = mock.Mock()
            self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0] == "status" else "a" * 40)
            self.next_deadline = self.window["stop_collection"]
            self.new_id = self.window["id"]
            self.third_id = "11111111-0000-4000-8000-000000000002"
            current = self.reopen("reserve")
            saved = {}
        state = self.private.read_bytes()
        self.assertEqual(json.loads(state)["pending_operation"], "seed:" + self.new_id)
        before = copy.deepcopy(self.world.deployments)
        attempted = []
        send = self.provider.open

        def answer(request, timeout):
            if request.get_method() == "PUT":
                attempted.append(True)
                if status is None:
                    raise TimeoutError()
                raise HTTPError("https://example.invalid/", status, "omitted",
                                {"x-request-id": INSTALL}, io.BytesIO(b"omitted"))
            return send(request, timeout)

        with mock.patch.object(self.provider, "open", side_effect=answer):
            with self.assertRaises(seed.common.ReleaseError) as caught:
                self.reopen("install")
            intent = current.path("install-intent").read_bytes()
            if status == 422:
                self.assertEqual(caught.exception.reason, "provider-rejected")
                self.assertEqual(current.saved("install-http"), {
                    "status": 422, "request_id": INSTALL,
                    "intent_sha256": seed.common.sha256_value(current.saved("install-intent")),
                })
            else:
                self.assertIsInstance(caught.exception, seed.common.AmbiguousMutation)
                self.assertFalse(current.path("install-http").exists())
            # Reopen on disk each time. An unchanged deployment list and original app
            # cannot prove the update was never submitted, even when the window ends.
            for action in ("cancel-before-install", "install", "recover-install", "cancel-before-install"):
                with self.assertRaises((seed.setup.Refused, FileExistsError)):
                    self.reopen(action)
            self.assertTrue(current.path("install-incident").is_file())
            with mock.patch.object(time, "time", return_value=self.next_deadline + 1):
                with self.assertRaises(seed.setup.Refused):
                    self.reopen("cancel-before-install")
                with self.assertRaises(seed.setup.Refused):
                    self.reopen("reserve", identity=self.third_id, deadline=self.next_deadline + 7200)
        self.assertEqual(attempted, [True])
        self.assertEqual(self.world.active, OLD_ID)
        self.assertEqual(self.world.deployments, before)
        self.assertEqual(self.private.read_bytes(), state)
        self.assertEqual(current.path("install-intent").read_bytes(), intent)
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})
        for record in ("install-ack", "install-unsent", "install-readback", "remove-intent", "cleanup"):
            self.assertFalse(current.path(record).exists(), record)

    def test_union_first_window_timeout_without_new_deployment_stays_held(self):
        self.check_held_submission(None, successor=False)

    def test_union_successor_422(self):
        self.check_held_submission(422, successor=True)

    def test_union_successor_503(self):
        self.check_held_submission(503, successor=True)

    # These are synthetic reader fixtures. The separate owner resolver is never
    # imported or invoked. An attempted installation has no provider side effect.
    def rejected_first_attempt(self):
        self.private = self.directory / "canonical.json"
        self.original_state = setup_state()
        self.private.write_bytes(seed.encoded(self.original_state))
        self.first_id = self.window["id"]
        self.new_id = "11111111-0000-4000-8000-000000000002"
        self.third_id = "11111111-0000-4000-8000-000000000003"
        self.original_operator = "02a7894d97f52d722910a017cd646e5d3a67fcf6"
        self.head = self.original_operator
        self.ancestry = True
        self.runner.release_idle = mock.Mock()

        def git(*args):
            if args[0] == "merge-base":
                self.assertEqual(args, ("merge-base", "--is-ancestor", self.original_operator, self.head))
                if not self.ancestry:
                    raise seed.setup.Refused("unrelated-operator")
                return ""
            return "" if args[0] == "status" else self.head

        self.runner.git = mock.Mock(side_effect=git)
        self.clock = self.enterContext(mock.patch.object(time, "time", return_value=self.window["opens"] - 100000))
        self.held_until = self.clock.return_value + 4000
        self.next_deadline = self.held_until + 100000
        self.ids = ["22222222-2222-4222-8222-%012d" % i for i in range(1, 84)]
        self.world.deployments.update({key: {} for key in self.ids})
        self.requests = []
        original = self.provider.open

        def transport(request, timeout):
            url = request.full_url
            parts = urlsplit(url)
            if request.get_method() == "PUT":
                self.requests.append("PUT")
                if len(self.requests) == 1:
                    # The original operator saved no usable response.
                    raise TimeoutError()
            if parts.path == "/v2/apps/" + APP + "/deployments":
                page = int(parts.query.split("&")[0].split("=")[1])
                self.assertEqual(parts.query, "page=%d&per_page=45" % page)
                end = page * 45
                ids = list(self.world.deployments)
                data = {"deployments": [{"id": k} for k in ids[end-45:end]], "meta": {"total": len(ids)}}
                if end < len(ids):
                    data["links"] = {"pages": {"next": url.split("?")[0] + "?page=%d&per_page=45" % (page+1)}}
                return Response(url, data)
            return original(request, timeout)

        self.enterContext(mock.patch.object(self.provider, "open", side_effect=transport))
        self.reopen("reserve", identity=self.first_id, deadline=self.held_until)
        self.clock.return_value += 1200
        with self.assertRaises(seed.common.AmbiguousMutation):
            self.reopen("install", identity=self.first_id)
        with self.assertRaisesRegex(seed.setup.Refused, "no-unique-new-deployment"):
            self.reopen("recover-install", identity=self.first_id)
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])
        self.leaves = ("owner", "baseline", "install-intent", "install-incident")
        self.original_bytes = {self.op.path(k): self.op.path(k).read_bytes() for k in self.leaves}
        self.assertEqual(set(self.directory.iterdir()), set(self.original_bytes) | {self.private})
        self.assertEqual(self.op.saved("install-intent")["history"], sorted([OLD_ID] + self.ids))
        self.clock.return_value = self.held_until + 96000
        self.head = "b" * 40
        decode = seed.setup.object_json
        pins = (self.runner.root / "release/deployment/ship-target-staging.json").read_bytes()
        self.enterContext(mock.patch.object(seed.setup, "object_json",
                          side_effect=lambda raw: self.world.pins if raw == pins else decode(raw)))

    def rejection_digests(self, names):
        return {key+".json": hashlib.sha256(self.op.path(key).read_bytes()).hexdigest() for key in names}

    def synthetic_rejection(self):
        """In-memory producer of disposable, case-free paired records and a sealed review."""
        self.rejected_first_attempt()
        record = self.op.saved("owner")
        baseline = self.op.saved("baseline")["original"]
        intent = self.op.saved("install-intent")
        originals = self.rejection_digests(self.leaves)
        dig = seed.common.sha256_value
        history = dig(intent["history"])
        subject = dict(operator=record["operator_sha"], window_sha256=dig(record["window"]),
                       intent_sha256=dig(intent), issued=intent["issued"], history_sha256=history,
                       history_count=len(intent["history"]), original_sha256=originals,
                       state_sha256=record["state_sha256"], baseline_sha256=record["baseline_sha256"],
                       target_sha256=dig(self.surface.target), **self.op.key)
        board = dig("synthetic control")
        self.world.updated = "2026-10-07T12:00:05Z"
        projected = dict(baseline, updated=self.world.updated)
        event = dict(case="test-only", case_sha256=dig("test-only"), decision_sha256=dig("fixture"),
                     original_board_sha256=dig("original"), incident_sha256=dig("incident"),
                     subject_sha256=dig(subject), app_sha256=self.op.key["app_sha256"],
                     superseded_deployment_sha256=seed.common.sha256_text(self.ids[0]),
                     prior_reader_sha256=dig("old reader"), cleanup_utc="2026-10-07T12:00:00Z",
                     updated_utc=self.world.updated, original_utc=baseline["updated"], issued=intent["issued"],
                     support_attribution="synthetic", support_excludes_later_queue=False)
        coverage = dict(from_utc="2026-10-07T11:00:01Z", through="independent-readback-under-continuing-exclusion",
                        reviewed=["original-rejection", "later-event", "direct-clients-and-console", "access-changes",
                                  "setup-and-canaries", "exported-inputs", "automation", "dispatch-approval-rerun",
                                  "provider-rollouts-and-queues", "database-bindings"],
                        unresolved=[], conflicting_write=False, outstanding_operation=False,
                        event_assessment="accept-only-the-observed-timestamp-difference",
                        scope="exclusive-local-recovery-only")
        reports = {k: dig(["fixture", k]) for k in
                   ("subject_check", "deployment_check", "signed_observation", "portal_summary")}
        note = dict(event=event, coverage=coverage, reports=reports, board_sha256=board,
                    active_sha256=self.prior_id, original_literal=baseline["updated"],
                    observed_literal=self.world.updated, observed_surface_sha256=dig(projected))
        cleanup = dict(note, review_evidence_sha256=seed.common.sha256_bytes(seed.common.canonical_file_bytes(note)))
        del cleanup["board_sha256"]
        review = dict(case_sha256=event["case_sha256"], decision_sha256=event["decision_sha256"],
                      subject=subject, authority="exclusive-local-recovery", board_sha256=board, cleanup=cleanup)
        first = dict(schema=1, result="provider-rejected", review_sha256=dig(review),
                     resolver_sha256=dig("fixture resolver"), original_sha256=originals,
                     history_sha256=history, state_sha256=record["state_sha256"], baseline_sha256=record["baseline_sha256"])
        self.op.publish("install-rejection", first)
        self.private.write_bytes(seed.encoded(self.original_state))
        last = dict(schema=1, result="provider-rejection-verified", rejection_sha256=dig(first),
                    state_sha256=record["state_sha256"], deployment_sha256=self.prior_id)
        self.op.publish("rejection-closed", last)
        self.six = self.leaves + ("install-rejection", "rejection-closed")
        self.assertEqual(self.original_bytes, {p: p.read_bytes() for p in self.original_bytes})
        self.before = {self.op.path(k): self.op.path(k).read_bytes() for k in self.six}
        self.digest = dig(self.rejection_digests(self.six))
        readback = dict(commitment=self.digest, review_sha256=dig(review), resolver_sha256=first["resolver_sha256"],
                        subject_sha256=dig(subject), history_sha256=history, state_sha256=record["state_sha256"],
                        baseline_sha256=record["baseline_sha256"],
                        next_baseline_sha256=dig(dict(self.op.key, original=projected)))
        self.document = dict(schema=1, nonce=dig("disposable nonce"), commitment=self.digest, event=event,
                             transfer=dict(board_sha256=board, observed_literal=self.world.updated,
                                           readback_sha256=dig(readback)),
                             reports=reports, coverage=coverage, history_count=len(intent["history"]),
                             disabled_resolver_sha256=dig("disabled fixture resolver"))
        self.review_path = self.directory / "reviewed-closure.json"
        self.pin = self.enterContext(mock.patch.object(seed, "reviewed_rejection_pin"))
        self.seal_fixture()

    def seal_fixture(self, *, raw=None):
        self.document["commitment"] = seed.common.sha256_value(self.rejection_digests(self.six))
        if raw is None:
            raw = seed.common.canonical_file_bytes(self.document)
        self.review_path.write_bytes(raw)
        self.pin.return_value = hashlib.sha256(b"ReReply/staging/seed/first-rejection/v1\x00" + raw).hexdigest()

    def confirm_private_review_snapshot(self, target):
        self.synthetic_rejection()
        successor = self.reopen("reserve")
        send = seed.SeedClient.send_once
        touched = []

        def at_transport(client, spec, deadline, **kwargs):
            # Exercise the final boundary using a replacement of the same bytes
            # after the authenticated reads have completed.
            original = seed.Installation.check_install_slot

            def check(op, source, registration, before, intent):
                result = original(op, source, registration, before, intent)
                path = {
                    "review": self.review_path,
                    "initial": self.op.path("baseline"),
                    "successor": successor.path("baseline"),
                    "intent": successor.path("install-intent"),
                    "state": self.private,
                }[target]
                copy_path = path.with_name("next-review.json")
                copy_path.write_bytes(path.read_bytes())
                copy_path.replace(path)
                touched.append(target)
                return result

            with mock.patch.object(seed.Installation, "check_install_slot", check):
                return send(client, spec, deadline, **kwargs)

        with mock.patch.object(seed.SeedClient, "send_once", at_transport):
            with self.assertRaisesRegex(seed.setup.Refused, "^installation-file-drift$"):
                self.reopen("install")
        self.assertEqual(touched, [target])
        self.assertTrue(successor.path("install-intent").exists())
        self.assertEqual(self.provider.sent, [])
        self.assertFalse(successor.path("install-ack").exists())

    def test_private_review_final_install_snapshot_review(self):
        self.confirm_private_review_snapshot("review")

    def test_private_review_final_install_snapshot_initial(self):
        self.confirm_private_review_snapshot("initial")

    def test_private_review_final_install_snapshot_successor(self):
        self.confirm_private_review_snapshot("successor")

    def test_private_review_final_install_snapshot_intent(self):
        self.confirm_private_review_snapshot("intent")

    def test_private_review_final_install_snapshot_state(self):
        self.confirm_private_review_snapshot("state")

    def test_private_review_all_first_files_lost(self):
        self.synthetic_rejection()
        for path in self.before:
            path.unlink()
        self.rejection_refused()
        with self.assertRaisesRegex(seed.setup.Refused, "reviewed-prepare-predecessor"):
            self.op.prepare(self.client(False))
        self.assertFalse(any(p.exists() for p in self.before))

    def test_private_review_sealed_document_contract(self):
        self.synthetic_rejection()
        document = copy.deepcopy(self.document)
        for section, key, value in (
            ("transfer", "readback_sha256", "f"*64), ("transfer", "board_sha256", "e"*64),
            ("transfer", "observed_literal", "mismatch"), ("reports", "subject_check", "a"*64),
            ("coverage", "conflicting_write", True), ("coverage", "outstanding_operation", True),
            ("event", "subject_sha256", "c"*64), ("event", "updated_utc", "bad"),
            (None, "history_count", 1), (None, "nonce", "0"*64), (None, "extra", True),
            (None, "disabled_resolver_sha256", self.op.saved("install-rejection")["resolver_sha256"]),
        ):
            with self.subTest(key=key):
                self.document = copy.deepcopy(document)
                (self.document[section] if section else self.document)[key] = value
                self.seal_fixture()
                self.rejection_refused()
        raw = seed.common.canonical_file_bytes(document)
        for damaged in (b"", raw[:-1], raw+b" ", b'{"schema":1,'+raw[1:], b"x"*16385):
            self.seal_fixture(raw=damaged)
            self.rejection_refused()
        self.assertFalse((self.directory / (self.op.prefix+"2-owner.json")).exists())

    def test_private_review_path_and_permissions(self):
        self.synthetic_rejection()
        copy_path = self.directory / "fixture-copy.json"
        copy_path.hardlink_to(self.review_path)
        self.rejection_refused()
        copy_path.unlink()
        checked = []

        def fail_second(path, runner):
            if path == self.review_path:
                checked.append(path)
                if len(checked) == 2:
                    raise PermissionError("mock-private-filename")
        with mock.patch.object(seed.setup, "check_private_state", side_effect=fail_second):
            with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
                self.reopen("reserve")
        self.assertEqual(len(checked), 2)
        self.assertEqual(self.provider.sent, [])

    def test_private_review_same_bytes_replaced_at_acl(self):
        self.synthetic_rejection()
        other = self.directory / "substitute.json"
        other.write_bytes(self.review_path.read_bytes())

        def switch(path, runner):
            if path == self.review_path and other.exists():
                other.replace(path)
        with mock.patch.object(seed.setup, "check_private_state", side_effect=switch):
            self.rejection_refused()
        self.assertFalse(other.exists())

    def test_private_review_changed_during_health(self):
        self.synthetic_rejection()
        self.runner.health.side_effect = lambda *_: self.review_path.write_bytes(b"{}\n")
        self.rejection_refused()
        self.assertFalse((self.directory / (self.op.prefix+"2-owner.json")).exists())

    def changed_review(self, *, late, lost):
        self.synthetic_rejection()
        successor = self.reopen("reserve")
        before = self.private.read_bytes()
        history, send = seed.SeedClient.history, seed.SeedClient.send_once

        def change():
            if lost:
                self.review_path.unlink()
            else:
                self.review_path.write_bytes(seed.common.canonical_file_bytes(dict(self.document, nonce="f"*64)))

        def after_history(client):
            result = history(client)
            if not late:
                change()
            return result

        def at_transport(client, spec, deadline, **kwargs):
            self.assertTrue(late)
            self.assertTrue(successor.path("install-intent").exists())
            change()
            return send(client, spec, deadline, **kwargs)

        with mock.patch.object(seed.SeedClient, "history", after_history), \
             mock.patch.object(seed.SeedClient, "send_once", at_transport):
            with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
                self.reopen("install")
        self.assertEqual(successor.path("install-intent").exists(), late)
        for name in ("install-unsent", "install-ack", "install-readback", "install-http", "cleanup"):
            self.assertFalse(successor.path(name).exists())
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])
        self.assertEqual(before, self.private.read_bytes())
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})

    def test_private_review_missing_after_history(self):
        self.changed_review(late=False, lost=True)

    def test_private_review_changed_after_history(self):
        self.changed_review(late=False, lost=False)

    def test_private_review_missing_before_open(self):
        self.changed_review(late=True, lost=True)

    def test_private_review_changed_before_open(self):
        self.changed_review(late=True, lost=False)

    def rejection_refused(self, command="reserve", **kwargs):
        state = self.private.read_bytes()
        with self.assertRaises(seed.setup.Refused):
            self.reopen(command, **kwargs)
        self.assertEqual(self.private.read_bytes(), state)
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])

    def test_rejection_successor_second_and_third_windows(self):
        self.synthetic_rejection()
        second = self.reopen("reserve")
        self.assertEqual(second.prefix, self.op.prefix + "2-")
        self.assertEqual(second.saved("owner")["previous_sha256"], self.digest)
        history = seed.common.sha256_value(self.op.saved("install-intent")["history"])
        self.assertEqual(second.saved("owner")["history_sha256"], history)
        self.assertEqual(self.reopen("reserve").saved("owner"), second.saved("owner"))
        self.assertEqual(seed.owner_report(self.runner, self.private, self.new_id),
                         {"result": "not-started", "cleanup": "no-update-issued"})
        self.rejection_refused(identity=self.third_id)
        self.reopen("cancel-before-install")
        third = self.reopen("reserve", identity=self.third_id, deadline=self.next_deadline+100)
        self.assertEqual(third.prefix, self.op.prefix + "3-")
        self.assertEqual(third.saved("owner")["history_sha256"], history)
        self.reopen("cancel-before-install", identity=self.third_id)
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])

    def test_rejection_successor_distinct_install_cycle(self):
        self.synthetic_rejection()
        second = self.reopen("reserve")
        self.reopen("install")
        self.assertEqual(second.saved("install-intent")["window"]["id"], self.new_id)
        self.assertEqual(self.provider.sent[0]["jobs"][-1]["envs"][-1]["value"], self.new_id)
        self.reopen("close-observation")
        self.reopen("remove")
        self.reopen("finish")
        self.assertEqual(seed.owner_report(self.runner, self.private, self.new_id),
                         {"result": "indeterminate", "cleanup": "original-spec-and-health-verified"})
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(self.provider.sent), 2)
        with self.assertRaises(seed.setup.Refused):
            self.reopen("reserve", identity=self.third_id)

    def test_rejection_successor_unknown_submission_stays_held(self):
        self.rejected_first_attempt()
        self.rejection_refused()
        self.assertEqual(self.original_bytes, {p: p.read_bytes() for p in self.original_bytes})
        self.assertEqual(json.loads(self.private.read_bytes())["pending_operation"], "seed:"+self.first_id)

    def test_rejection_successor_no_companion_pin_authority(self):
        self.synthetic_rejection()
        (self.directory / "reviewed-rejection-pin.json").write_bytes(seed.encoded(self.digest))
        for candidate in (None, True, "f"*64, self.digest, self.pin.return_value.upper(), self.pin.return_value[:-1]):
            with self.subTest(candidate=type(candidate).__name__):
                self.pin.return_value = candidate
                self.rejection_refused()

    def test_review_loss_never_returns_to_first_window(self):
        self.synthetic_rejection()
        saved = self.private.read_bytes()
        for path in self.before:
            path.unlink()
        self.review_path.unlink()
        with self.assertRaisesRegex(seed.setup.Refused, "^reviewed-predecessor-required$"):
            self.reopen("reserve")
        with self.assertRaisesRegex(seed.setup.Refused, "^reviewed-prepare-predecessor$"):
            self.op.prepare(self.client(False))
        self.assertEqual(self.private.read_bytes(), saved)
        self.assertEqual(set(self.directory.iterdir()), {self.private})
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])

    def test_restore_review_after_install_and_after_cleanup(self):
        self.synthetic_rejection()
        retained = self.review_path.read_bytes()
        second = self.reopen("reserve")
        self.reopen("install")
        self.reopen("close-observation")
        marked = self.private.read_bytes()
        self.review_path.unlink()
        with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
            self.reopen("remove")
        self.assertFalse(second.path("remove-intent").exists())
        self.assertEqual(self.private.read_bytes(), marked)
        self.assertEqual(len(self.provider.sent), 1)
        self.review_path.write_bytes(retained + b" ")
        with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
            self.reopen("remove")
        self.assertFalse(second.path("remove-intent").exists())
        self.assertEqual(self.private.read_bytes(), marked)
        self.assertEqual(len(self.provider.sent), 1)
        self.review_path.write_bytes(retained)
        self.reopen("remove")
        self.reopen("finish")
        done = seed.owner_report(self.runner, self.private, self.new_id)
        self.assertEqual(done["cleanup"], "original-spec-and-health-verified")
        records = {p: p.read_bytes() for p in self.directory.iterdir() if p != self.review_path}
        self.review_path.unlink()
        with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
            seed.owner_report(self.runner, self.private, self.new_id)
        with self.assertRaisesRegex(seed.setup.Refused, "^private-review-unavailable$"):
            self.reopen("reserve", identity=self.third_id)
        self.review_path.write_bytes(retained)
        self.assertEqual(seed.owner_report(self.runner, self.private, self.new_id), done)
        with self.assertRaisesRegex(seed.setup.Refused, "^window-not-unused$"):
            self.reopen("reserve", identity=self.third_id)
        self.assertEqual(records, {p: p.read_bytes() for p in self.directory.iterdir() if p != self.review_path})
        self.assertEqual(self.before, {p: p.read_bytes() for p in self.before})
        self.assertEqual(json.loads(self.private.read_bytes()), self.original_state)
        self.assertEqual(self.requests, ["PUT"]*3)
        self.assertEqual(len(self.provider.sent), 2)

    def test_rejection_successor_explicit_unbound_refusal(self):
        self.assertIsNone(seed.reviewed_rejection_pin())
        self.synthetic_rejection()
        self.pin.return_value = None
        self.rejection_refused()

    def test_rejection_successor_missing_or_partial_custody(self):
        self.synthetic_rejection()
        for name in self.six:
            with self.subTest(name=name):
                path = self.op.path(name)
                path.unlink()
                try:
                    self.rejection_refused()
                finally:
                    path.write_bytes(self.before[path])

    def test_rejection_successor_no_spurious_evidence(self):
        self.synthetic_rejection()
        for name in ("install-http.json", "install-unsent.json", "install-ack.json", "install-readback.json",
                     "remove-intent.json", "cleanup.json", "result.sqlite", "result.sqlite-wal", "orphan.json"):
            with self.subTest(name=name):
                path = self.directory / (self.op.prefix + name)
                path.write_bytes(b"")
                try:
                    self.rejection_refused()
                finally:
                    path.unlink()

    def test_rejection_successor_exact_bytes_not_reencoded(self):
        self.synthetic_rejection()
        for path, data in self.before.items():
            with self.subTest(name=path.name.removeprefix(self.op.prefix)):
                path.write_bytes(data + b" ")
                try:
                    self.rejection_refused()
                finally:
                    path.write_bytes(data)

    def test_rejection_successor_receipt_semantics_even_with_matching_pin(self):
        self.synthetic_rejection()
        for field, value in (("schema", True), ("result", "pending"), ("review_sha256", "not-reviewed"),
                             ("resolver_sha256", 123), ("history_sha256", "e"*64),
                             ("baseline_sha256", "e"*64), ("state_sha256", "e"*64),
                             ("original_sha256", {}), ("count", 0)):
            with self.subTest(first=field):
                first = {**json.loads(self.before[self.op.path("install-rejection")]), field: value}
                last = {**json.loads(self.before[self.op.path("rejection-closed")]),
                        "rejection_sha256": seed.common.sha256_value(first)}
                self.op.path("install-rejection").write_bytes(seed.common.canonical_file_bytes(first))
                self.op.path("rejection-closed").write_bytes(seed.common.canonical_file_bytes(last))
                self.seal_fixture()
                self.rejection_refused()
        self.op.path("install-rejection").write_bytes(self.before[self.op.path("install-rejection")])
        for field, value in (("schema", True), ("result", "pending"), ("rejection_sha256", "e"*64),
                             ("deployment_sha256", "e"*64), ("state_sha256", "e"*64), ("count", 0)):
            with self.subTest(last=field):
                last = {**json.loads(self.before[self.op.path("rejection-closed")]), field: value}
                self.op.path("rejection-closed").write_bytes(seed.common.canonical_file_bytes(last))
                self.seal_fixture()
                self.rejection_refused()

    def test_rejection_successor_prior_eligibility_and_ancestry(self):
        self.synthetic_rejection()
        self.ancestry = False
        self.rejection_refused()
        self.ancestry = True
        self.clock.return_value = self.held_until-1
        self.rejection_refused()
        self.clock.return_value = self.held_until+96000
        self.rejection_refused(identity=self.first_id)
        for marker in ("seed:" + self.first_id, "restore-switch:" + "a"*64):
            self.private.write_bytes(seed.encoded({**self.original_state, "pending_operation": marker}))
            self.rejection_refused()

    def test_rejection_successor_history_substitution(self):
        self.synthetic_rejection()
        del self.world.deployments[self.ids[-1]]
        self.world.deployments[INSTALL] = {}
        self.assertEqual(len(self.world.deployments), 84)
        self.rejection_refused()
        self.assertFalse((self.directory / (self.op.prefix + "2-owner.json")).exists())

    def test_rejection_successor_archive_change_during_health(self):
        self.synthetic_rejection()
        path = self.op.path("install-rejection")
        self.runner.health.side_effect = lambda *_: path.write_bytes(self.before[path] + b" ")
        self.rejection_refused()
        self.runner.health.assert_called()
        self.assertNotEqual(path.read_bytes(), self.before[path])
        self.assertFalse((self.directory / (self.op.prefix + "2-owner.json")).exists())

    def reserve_install_slot(self, kind):
        if kind == "first":
            self.private = self.directory / "canonical.json"
            self.private.write_bytes(seed.encoded(setup_state()))
            self.runner.release_idle = mock.Mock()
            self.runner.git = mock.Mock(side_effect=lambda *args: "" if args[0] == "status" else "a" * 40)
            self.new_id = self.window["id"]
            self.next_deadline = self.window["stop_collection"]
        elif kind == "second":
            self.next_window()
        else:
            self.assertEqual(kind, "rejected")
            self.synthetic_rejection()
        return self.reopen("reserve")

    def check_orphan_install(self, kind, name, *, late=False):
        current = self.reserve_install_slot(kind)
        if name == "later":
            number = "2" if kind == "first" else "3"
            path = self.directory / (self.op.prefix + number + "-baseline.json")
        else:
            path = self.directory / (current.prefix + name)
        self.assertFalse(path.exists())
        before = {p: p.read_bytes() for p in self.directory.iterdir()}
        stages = []

        def appear(stage):
            stages.append(stage)
            if late == (stage == "transport"):
                with path.open("xb") as f:
                    f.write(b"{}")

        history, send = seed.SeedClient.history, seed.SeedClient.send_once

        def read_then_change(client):
            result = history(client)
            self.assertTrue(client.allow_put)
            appear("history")
            return result

        def send_then_change(client, spec, deadline, **kwargs):
            self.assertTrue(current.path("install-intent").exists())
            appear("transport")
            return send(client, spec, deadline, **kwargs)

        error = None
        with mock.patch.object(seed.SeedClient, "history", read_then_change),              mock.patch.object(seed.SeedClient, "send_once", send_then_change):
            try:
                self.reopen("install")
            except (seed.setup.Refused, FileExistsError) as exc:
                error = exc
        self.assertEqual(path.read_bytes(), b"{}")
        self.assertEqual(self.provider.sent, [], "orphan-reached-provider")
        self.assertEqual(stages, ["history", "transport"] if late else ["history"])
        self.assertIsInstance(error, seed.setup.Refused)
        self.assertEqual(str(error), "unexpected-installation-evidence")
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        written = set(self.directory.iterdir()) - set(before)
        expected = {path}
        if late:
            expected.add(current.path("install-intent"))
            self.assertEqual(current.saved("install-intent")["window"]["id"], self.new_id)
        self.assertEqual(written, expected)
        if kind == "rejected":
            self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.world.active, OLD_ID)

    def test_install_refuses_fresh_orphan_ack_after_history(self):
        self.check_orphan_install("first", "install-ack.json")

    def test_install_refuses_fresh_result_after_history(self):
        self.check_orphan_install("first", "result.sqlite")

    def test_install_refuses_fresh_later_window_after_history(self):
        self.check_orphan_install("first", "later")

    def test_install_refuses_successor_orphan_ack_after_history(self):
        self.check_orphan_install("second", "install-ack.json")

    def test_install_refuses_successor_remove_intent_after_history(self):
        self.check_orphan_install("second", "remove-intent.json")

    def test_install_refuses_successor_later_window_after_history(self):
        self.check_orphan_install("second", "later")

    def test_install_refuses_rejection_successor_orphan_ack_after_history(self):
        self.check_orphan_install("rejected", "install-ack.json")

    def test_install_refuses_rejection_successor_later_window_after_history(self):
        self.check_orphan_install("rejected", "later")

    def test_install_refuses_fresh_orphan_at_transport(self):
        self.check_orphan_install("first", "install-ack.json", late=True)

    def test_install_refuses_successor_orphan_at_transport(self):
        self.check_orphan_install("second", "result.sqlite-wal", late=True)

    def test_install_refuses_rejection_successor_later_window_at_transport(self):
        self.check_orphan_install("rejected", "later", late=True)

    def test_install_guard_fresh_window_normal_cycle(self):
        current = self.reserve_install_slot("first")
        self.reopen("install")
        self.assertEqual(current.saved("install-ack")["to"], INSTALL)
        self.reopen("close-observation")
        self.reopen("remove")
        self.reopen("finish")
        self.assertEqual(self.provider.sent[-1], self.base)
        self.assertEqual(len(self.provider.sent), 2)
        self.assertFalse(json.loads(self.private.read_bytes()).get("pending_operation"))

    def changed_during_successor_history(self, *, marker):
        self.synthetic_rejection()
        successor = self.reopen("reserve")
        path = self.private if marker else self.op.path("rejection-closed")
        changed = (seed.encoded(dict(self.original_state, pending_operation="seed:" + self.third_id))
                   if marker else self.before[path] + b" ")
        state = changed if marker else self.private.read_bytes()
        history = seed.SeedClient.history

        def read_then_change(client):
            result = history(client)
            self.assertEqual(result, self.op.saved("install-intent")["history"])
            self.assertTrue(client.allow_put)
            path.write_bytes(changed)
            return result

        error = "owner-marker-lost" if marker else "rejection-file-drift"
        with mock.patch.object(seed.SeedClient, "history", read_then_change):
            with self.assertRaisesRegex(seed.setup.Refused, error):
                self.reopen("install")
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(self.private.read_bytes(), state)
        self.assertFalse(successor.path("install-intent").exists())
        self.assertFalse(successor.path("cleanup").exists())
        self.assertEqual(self.requests, ["PUT"])
        self.assertEqual(self.provider.sent, [])

    def test_rejection_successor_archive_drift_during_install_history(self):
        self.changed_during_successor_history(marker=False)

    def test_rejection_successor_marker_drift_during_install_history(self):
        self.changed_during_successor_history(marker=True)

    def test_rejection_successor_archive_and_history_rechecked_after_restart(self):
        self.synthetic_rejection()
        successor = self.reopen("reserve")
        self.pin.return_value = None
        self.rejection_refused("install")
        self.seal_fixture()
        path = self.op.path("rejection-closed")
        path.write_bytes(self.before[path] + b" ")
        self.rejection_refused("install")
        with self.assertRaises(seed.setup.Refused):
            seed.owner_report(self.runner, self.private, self.new_id)
        path.write_bytes(self.before[path])
        del self.world.deployments[self.ids[-1]]
        self.world.deployments[INSTALL] = {}
        self.rejection_refused("install")
        self.assertFalse(successor.path("install-intent").exists())

    def test_rejection_successor_no_later_exception(self):
        self.synthetic_rejection()
        successor = self.reopen("reserve")
        self.private.write_bytes(seed.encoded(self.original_state))
        # Give the second reservation seemingly identical evidence and no marker.
        # The exception is exclusive to the original, unnumbered slot.
        for key in self.six:
            if key not in {"owner", "baseline"}:
                successor.path(key).write_bytes(self.before[self.op.path(key)])
        self.rejection_refused(identity=self.third_id)

    def test_rejection_successor_originals_cross_checked_independently(self):
        self.synthetic_rejection()
        scenarios = (
            ("owner", "operator_sha", self.head),
            ("owner", "pending_present", 1),
            ("owner", "previous_sha256", None),
            ("install-incident", "phase", "remove"),
            ("install-incident", "status", "resolved"),
            ("install-incident", "foreign", True),
            ("install-intent", "issued", self.held_until),
            ("install-intent", "target_sha256", "0"*64),
            ("install-intent", "from", self.ids[0]),
            ("install-intent", "window", {**self.op.saved("owner")["window"], "id": self.new_id}),
        )
        for name, key, value in scenarios:
            with self.subTest(record=name, key=key):
                for path, data in self.before.items():
                    path.write_bytes(data)
                item = {**self.op.saved(name), key: value}
                self.op.path(name).write_bytes(seed.common.canonical_file_bytes(item))
                first = {**self.op.saved("install-rejection"), "original_sha256": self.rejection_digests(self.leaves)}
                last = {**self.op.saved("rejection-closed"), "rejection_sha256": seed.common.sha256_value(first)}
                self.op.path("install-rejection").write_bytes(seed.common.canonical_file_bytes(first))
                self.op.path("rejection-closed").write_bytes(seed.common.canonical_file_bytes(last))
                self.seal_fixture()
                self.rejection_refused()
