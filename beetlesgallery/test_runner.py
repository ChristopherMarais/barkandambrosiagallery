"""
Parallel-safe, shardable Django test runner for ``manage.py test``.

- Under ``--parallel``, each worker process gets its own throwaway MEDIA_ROOT and FILE_UPLOAD_TEMP_DIR
  (cleaned up on exit) so tests writing thumbnails, crops, or chunked uploads never race across processes.
- When ``TEST_SHARD_INDEX`` (1-based) and ``TEST_SHARD_TOTAL`` are set in the environment (e.g. in GitHub Actions
  matrix jobs), TestCase classes are deterministically partitioned across shards so all shards together cover
  100% of the test suite with zero overlap and zero skipped tests.
"""
import atexit
import os
import shutil
import tempfile
import unittest
import warnings
from pathlib import Path

from django.core.cache.backends.base import CacheKeyWarning
from django.test import override_settings
from django.test.runner import DiscoverRunner, ParallelTestSuite, _init_worker, partition_suite_by_case


def _init_isolated_worker(*args, **kwargs):
    _init_worker(*args, **kwargs)
    warnings.filterwarnings("ignore", category=CacheKeyWarning)
    tmpdir = Path(tempfile.mkdtemp(prefix="bag-test-media-"))
    tmp_uploads = tmpdir / "tmp_uploads"
    tmp_uploads.mkdir(parents=True, exist_ok=True)
    ctx = override_settings(MEDIA_ROOT=tmpdir, FILE_UPLOAD_TEMP_DIR=tmp_uploads)
    ctx.enable()
    atexit.register(shutil.rmtree, tmpdir, True)
    atexit.register(ctx.disable)


def _subsuite_sort_key(subsuite):
    for test in subsuite:
        cls = type(test)
        # Keep load-time _FailedTest errors first (in shard 1) so import errors always surface immediately.
        is_failed = isinstance(test, unittest.loader._FailedTest)
        return (0 if is_failed else 1, cls.__module__, cls.__qualname__)
    return (1, "", "")


def select_shard_subsuites(subsuites, shard_index, shard_total):
    """Deterministically select 1-based ``shard_index`` of ``shard_total`` from TestCase subsuites."""
    if shard_total <= 1:
        return list(subsuites)
    if not (1 <= shard_index <= shard_total):
        raise ValueError(f"TEST_SHARD_INDEX ({shard_index}) must be between 1 and TEST_SHARD_TOTAL ({shard_total}).")
    ordered = sorted(subsuites, key=_subsuite_sort_key)
    return ordered[shard_index - 1 :: shard_total]


class IsolatedParallelTestSuite(ParallelTestSuite):
    init_worker = _init_isolated_worker


class GalleryTestRunner(DiscoverRunner):
    parallel_test_suite = IsolatedParallelTestSuite

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        warnings.filterwarnings("ignore", category=CacheKeyWarning)

    def build_suite(self, test_labels=None, **kwargs):
        shard_total = int(os.environ.get("TEST_SHARD_TOTAL", "1") or "1")
        shard_index = int(os.environ.get("TEST_SHARD_INDEX", "1") or "1")
        if shard_total <= 1:
            return super().build_suite(test_labels=test_labels, **kwargs)

        requested_parallel = self.parallel
        self.parallel = 1
        full_suite = super().build_suite(test_labels=test_labels, **kwargs)
        subsuites = select_shard_subsuites(partition_suite_by_case(full_suite), shard_index, shard_total)
        shard_tests = [test for sub in subsuites for test in sub]
        self.log(f"Shard {shard_index}/{shard_total}: running {len(shard_tests)} test(s).")

        if requested_parallel > 1 and subsuites:
            processes = min(requested_parallel, len(subsuites))
            self.parallel = processes
            if processes > 1:
                return self.parallel_test_suite(
                    subsuites,
                    processes,
                    self.failfast,
                    self.debug_mode,
                    self.buffer,
                )
        self.parallel = 1
        return self.test_suite(shard_tests)
