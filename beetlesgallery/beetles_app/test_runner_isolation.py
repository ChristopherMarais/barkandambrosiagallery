"""Tests for the fast parallel-safe test runner, sharding, and golden table partitioning."""
import unittest

from django.conf import settings
from django.test import SimpleTestCase

from beetlesgallery.beetles_app import test_access_golden
from beetlesgallery.test_runner import select_shard_subsuites


class _DummyA(SimpleTestCase):
    def test_a1(self):
        pass

    def test_a2(self):
        pass


class _DummyB(SimpleTestCase):
    def test_b1(self):
        pass


class _DummyC(SimpleTestCase):
    def test_c1(self):
        pass


class _DummyD(SimpleTestCase):
    def test_d1(self):
        pass


class _DummyE(SimpleTestCase):
    def test_e1(self):
        pass


class TestRunnerConfigTests(SimpleTestCase):
    def test_fast_isolated_settings_active_under_manage_py_test(self):
        self.assertEqual(settings.PASSWORD_HASHERS, ["django.contrib.auth.hashers.MD5PasswordHasher"])
        self.assertEqual(
            settings.CACHES["default"]["BACKEND"],
            "django.core.cache.backends.locmem.LocMemCache",
        )
        self.assertEqual(settings.TEST_RUNNER, "beetlesgallery.test_runner.GalleryTestRunner")

    def test_golden_table_shards_cover_every_route_exactly_once(self):
        all_pairs = test_access_golden.all_address_methods()
        seen = []
        for shard in range(test_access_golden.GOLDEN_SHARDS):
            seen.extend(all_pairs[shard::test_access_golden.GOLDEN_SHARDS])
        self.assertEqual(len(seen), len(all_pairs))
        self.assertEqual(set(seen), set(all_pairs))

    def test_runner_sharding_partitions_all_subsuites_disjointly(self):
        subsuites = [
            unittest.TestSuite([_DummyE("test_e1")]),
            unittest.TestSuite([_DummyB("test_b1")]),
            unittest.TestSuite([_DummyA("test_a1"), _DummyA("test_a2")]),
            unittest.TestSuite([_DummyD("test_d1")]),
            unittest.TestSuite([_DummyC("test_c1")]),
        ]
        seen = []
        for shard in range(1, 5):
            picked = select_shard_subsuites(subsuites, shard, 4)
            seen.extend(t.id() for sub in picked for t in sub)
        expected = [t.id() for sub in subsuites for t in sub]
        self.assertEqual(len(seen), len(expected))
        self.assertEqual(set(seen), set(expected))

        with self.assertRaises(ValueError):
            select_shard_subsuites(subsuites, 0, 4)
        with self.assertRaises(ValueError):
            select_shard_subsuites(subsuites, 5, 4)
