"""Concrete source reader wiring with synthetic command captures only."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ship_flow as flow
import ship_records as reader
import test_record_resolver as fixture


class ReaderTests(unittest.TestCase):
    setUpClass = fixture.ResolverTests.__dict__['setUpClass']
    setUp = fixture.ResolverTests.setUp
    add = fixture.ResolverTests.add

    def read(self, *, mode='chain', selected_tag=None, scratch=None, deadline=700):
        return reader._read(self.repo, gh_binary=self.gh, git_binary=self.git,
            token=fixture.support.GH_TOKEN, scratch_dir=scratch or self.root / 'read',
            deadline=deadline, selected_tag=selected_tag, mode=mode,
            capture=self.world, clock=self.clock, base_env={'SHIP_DO_TOKEN': 'PRIVATE'})

    def test_full_mixed_chain_is_concretely_verified_without_current_main_requirement(self):
        self.add(version=1)
        latest = self.add()
        self.world.main = 'f' * 40
        value = self.read()
        self.assertEqual(value.latest.record_sha, latest['sha'])
        self.assertEqual(value.inventory.main_sha, 'f' * 40)
        self.assertEqual(value.latest.live.origin_release, latest['release'])
        self.assertGreater(len(self.world.trace), 20)
        self.assertIsNone(fixture.records._GIT_OUTPUT_TRANSPORT.get())
        self.assertTrue(all('SHIP_DO_TOKEN' not in options['env'] for _, options in self.world.trace))

    def test_exact_rollback_invokes_chain_policy(self):
        old = self.add(version=1)
        self.add()
        value = self.read(mode='rollback', selected_tag=old['release'])
        self.assertEqual(value.resolved.selected.release, old['release'])
        self.assertEqual(value.decision.target.release, old['release'])

    def test_plain_historical_selection_does_not_grant_rollback(self):
        old = self.add(version=1)
        self.add(reversible=False)
        value = self.read(selected_tag=old['release'])
        self.assertIs(type(value), fixture.resolver.ResolvedChain)
        self.assertFalse(hasattr(value, 'decision'))

    def test_rollback_refusal_remains_fixed_and_pre_effect(self):
        old = self.add(version=1)
        self.add(reversible=False)
        with self.assertRaisesRegex(fixture.policy.PolicyRefusal, '^rollback-irreversible-span$'):
            self.read(mode='rollback', selected_tag=old['release'])

    def test_create_only_scratch_refuses_replay(self):
        self.add()
        self.read()
        count = len(self.world.trace)
        with self.assertRaises(fixture.rt.TransportRefusal):
            self.read()
        self.assertEqual(len(self.world.trace), count)

    def test_repository_scratch_and_missing_binary_refuse_before_capture(self):
        with self.assertRaises(fixture.rt.TransportRefusal):
            self.read(scratch=self.repo / 'scratch')
        self.gh.unlink()
        with self.assertRaises(fixture.rt.TransportRefusal):
            self.read()
        self.assertEqual(self.world.trace, [])

    def test_constructor_version_consumes_original_deadline(self):
        def advance(argv):
            if '--version' in argv:
                self.clock.now += 601
        self.world.after = advance
        with self.assertRaises(fixture.rt.TransportRefusal):
            self.read()
        self.assertEqual(len(self.world.trace), 1)

    def test_unknown_mode_or_missing_rollback_target_never_construct_client(self):
        for mode in ('future', 'rollback'):
            with self.subTest(mode=mode), self.assertRaises(fixture.rt.TransportRefusal):
                self.read(mode=mode)
        self.assertEqual(self.world.trace, [])

    def test_public_entry_uses_concrete_adapters_without_supplied_facts(self):
        self.add()
        with mock.patch.object(reader.runtime, 'bounded_command', self.world), \
                mock.patch.object(reader.time, 'monotonic', self.clock):
            value = reader.read(self.repo, gh_binary=self.gh, git_binary=self.git,
                token=fixture.support.GH_TOKEN, scratch_dir=self.root / 'public', deadline=700)
        self.assertIs(type(value), fixture.resolver.ResolvedChain)
        with self.assertRaises(TypeError):
            reader.read(self.repo, facts=value)

    def test_staging_budget_respects_earlier_deadline_and_exact_ceiling(self):
        old = self.add(version=1)
        self.add()
        for tag in (None, old['release']):
            for available, elapsed in ((1800, 1500), (720, 720)):
                with self.subTest(tag=tag, available=available):
                    start = self.clock.now
                    budget = fixture.rt.OperationBudget(start + available, clock=self.clock, profile='staging-history')
                    self.assertEqual(budget.remaining(), min(available, 1500))
                    self.world.after = lambda argv: setattr(self.clock, 'now', start + elapsed)
                    scratch = self.root / f"deadline-{start}"
                    with self.assertRaises(fixture.rt.TransportRefusal):
                        self.read(mode='staging-history', selected_tag=tag, deadline=start + available, scratch=scratch)
                    with self.assertRaisesRegex(fixture.rt.TransportRefusal, 'deadline'):
                        budget.check()

    def test_staging_still_reserves_cleanup_time_for_each_command(self):
        start = self.clock.now
        budget = fixture.rt.OperationBudget(start + 1500, capture=self.world, clock=self.clock, profile='staging-history')
        self.clock.now = start + 1499
        with self.assertRaisesRegex(fixture.rt.TransportRefusal, 'deadline'):
            budget.capture(['gh', '--version'], env={}, timeout=15, stdout_limit=4096, stderr_limit=4096)
        self.assertEqual(self.world.trace, [])

    def test_staging_budget_cannot_select_forward_or_rollback_operations(self):
        old = self.add()
        cases = (dict(candidate_sha=old['sha']), dict(forward=True, candidate_sha=old['sha']),
                 dict(rollback=True), dict(admission=True), dict(rollback_proof=True),
                 dict(nullable_profile=True), dict(rollback_admission=True), dict(outage=True))
        for index, flags in enumerate(cases):
            with self.subTest(flags=flags):
                budget = fixture.rt.OperationBudget(self.clock.now + 1500, capture=self.world, clock=self.clock,
                                                    profile='staging-history')
                config, work = self.root / f'cfg{index}', self.root / f'wrk{index}'
                config.mkdir()
                work.mkdir()
                client = fixture.rt.ReleaseGh(self.gh, fixture.support.GH_TOKEN, config, work, budget=budget, base_env={})
                options = {'candidate_sha': None, 'forward': False, **flags}
                tag = old['release'] if any(key.startswith('rollback') for key in flags) else None
                with mock.patch.object(client, 'capture_snapshot') as snapshot, \
                        mock.patch.object(budget, 'fail', wraps=budget.fail) as refusal, \
                        self.assertRaises(fixture.rt.TransportRefusal):
                    fixture.resolver._resolve(client, self.repo, self.git, tag, **options)
                refusal.assert_any_call('resolver-profile')
                snapshot.assert_not_called()

    def test_staging_rejects_invalid_tag_before_snapshot(self):
        with mock.patch.object(fixture.rt.ReleaseGh, 'capture_snapshot') as snapshot, \
                self.assertRaisesRegex(fixture.rt.TransportRefusal, 'transport-resolver'):
            self.read(mode='staging-history', selected_tag='bad-tag', deadline=self.clock.now + 1500)
        snapshot.assert_not_called()

    def test_ordinary_latest_and_named_keep_the_ten_minute_ceiling(self):
        old = self.add()
        self.add()
        for tag in (None, old['release']):
            start = self.clock.now
            self.world.after = lambda argv: setattr(self.clock, 'now', start + 600)
            with self.subTest(tag=tag), self.assertRaises(fixture.rt.TransportRefusal):
                self.read(selected_tag=tag, deadline=start + 1500, scratch=self.root / f'ordinary-{start}')

    def timed_record(self, mode, elapsed, *, available=900):
        start = self.clock.now
        def advance(argv):
            if argv[0] == str(self.git):
                self.clock.now = start + elapsed
        self.world.after = advance
        ctx = SimpleNamespace(repo_dir=self.repo, work_dir=lambda _: self.root,
            env={'SHIP_MODE': mode, 'GH_TOKEN': fixture.support.GH_TOKEN, 'SHIP_GH_BIN': str(self.gh)})
        with mock.patch.object(reader.runtime, 'bounded_command', self.world), \
             mock.patch.object(reader.time, 'monotonic', self.clock), \
             mock.patch.object(flow.shutil, 'which', return_value=str(self.git)):
            return flow.read(ctx, deadline=start + available)

    def test_normal_record_finishes_the_full_history_after_ten_minutes(self):
        self.add(version=1)
        latest = self.add()
        reference = self.read()
        def commands():
            # Each read has its own scratch folder. Compare every command, flag and subject.
            return [[str(Path(*Path(arg).parts[-3:])) if Path(arg).name == 'release-manifest.json' else arg
                     for arg in argv] for argv, _ in self.world.trace]
        trace = commands()
        self.world.trace.clear()
        actual = self.timed_record('promote', 610)
        self.assertEqual(actual.chain, reference.chain)
        self.assertEqual(actual.image_bindings, reference.image_bindings)
        self.assertEqual(actual.latest.record_sha, latest['sha'])
        self.assertEqual(commands(), trace)

    def test_normal_record_respects_fifteen_minutes_and_shorter_original_deadline(self):
        self.add()
        for available, elapsed in ((1200, 900), (620, 620)):
            with self.subTest(available=available), self.assertRaises(fixture.common.ReleaseError):
                self.timed_record('promote', elapsed, available=available)

    def test_only_ordinary_promote_record_gets_the_additional_time(self):
        self.add()
        for mode in ('rollback', 'promote-without-staging'):
            with self.subTest(mode=mode):
                self.assertEqual(flow.record_source_seconds(mode), 600)
                with self.assertRaises(fixture.common.ReleaseError):
                    self.timed_record(mode, 610)
        self.assertEqual(flow.record_source_seconds('promote'), 900)

    def test_record_profile_cannot_select_a_forward_candidate_or_rollback_target(self):
        old = self.add()
        for target, candidate, forward, rollback in ((old['release'],None,False,True),(None,old['sha'],True,False)):
            with self.subTest(forward=forward):
                budget = fixture.rt.OperationBudget(self.clock.now + 900, capture=self.world, clock=self.clock,
                                                     profile='promotion-record')
                config, work = self.root / ('cfg' + str(forward)), self.root / ('wrk' + str(forward))
                config.mkdir()
                work.mkdir()
                client = fixture.rt.ReleaseGh(self.gh, fixture.support.GH_TOKEN, config, work, budget=budget, base_env={})
                with mock.patch.object(client, 'capture_snapshot') as snapshot, self.assertRaises(fixture.rt.TransportRefusal):
                    fixture.resolver._resolve(client, self.repo, self.git, target, candidate, forward=forward, rollback=rollback)
                snapshot.assert_not_called()


if __name__ == '__main__':
    unittest.main()
