"""Round 2 — qa-performance-testing / qa-performance-driven-testing (Nacos).

Smoke-level performance only (NOT a load test), following the precedent
in tests/test_round6_perf.py: loose thresholds, 5-10x the measured
baseline, guarding against regressions and 5xx — not millisecond jitter.

Thresholds (seconds), set BEFORE measuring this round:
- login median < 3.0 (round-6 baseline median 0.53s)
- hot list endpoints median < 2.0 (round-6 baseline 0.018-0.044s)
- create project / requirement median < 3.0
- dashboard summary median < 5.0
- keyword search median < 3.0
- 10 concurrent GET /projects: p95 < 5.0, zero 5xx

Every test prints the measured median so the report carries real numbers.
"""

from __future__ import annotations

import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import factories
from client import ApiClient

pytestmark = pytest.mark.perf

LOGIN_LIMIT = 3.0
LIST_LIMIT = 2.0
CREATE_LIMIT = 3.0
DASHBOARD_LIMIT = 5.0
SEARCH_LIMIT = 3.0
CONCURRENT_LIMIT = 5.0
CONCURRENCY = 10


def _median_of(fn, n: int = 3) -> tuple[float, list[float]]:
    durations = []
    for _ in range(n):
        started = time.time()
        fn()
        durations.append(time.time() - started)
    return statistics.median(durations), durations


def test_login_latency(api):
    med, runs = _median_of(lambda: ApiClient(timeout=60).login_as_admin())
    print(f"\nlogin median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < LOGIN_LIMIT, f"login median {med:.2f}s >= {LOGIN_LIMIT}s"


@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/v1/projects", None),
        ("/api/v1/requirements/", {"skip": 0, "limit": 20}),
        ("/api/v1/test-cases/", {"skip": 0, "limit": 20}),
        ("/api/v1/defects/", {"skip": 0, "limit": 20}),
        ("/api/v1/roles", {"page": 1, "size": 20}),
    ],
)
def test_list_latency(api, path, params):
    def _call():
        resp = api.get(path, params=params)
        assert resp.status_code == 200, f"{path}: {resp.status_code}"

    med, runs = _median_of(_call)
    print(f"\n{path} median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < LIST_LIMIT, f"{path} median {med:.2f}s >= {LIST_LIMIT}s"


def test_create_latency(api, make_project):
    def _create_project():
        resp = api.post("/api/v1/projects", json=factories.project_payload())
        assert resp.status_code in (200, 201), resp.text[:200]
        proj = resp.json().get("project") or resp.json()
        api.delete(f"/api/v1/projects/{proj['id']}")

    med, runs = _median_of(_create_project)
    print(f"\nPOST /projects median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < CREATE_LIMIT, f"create project median {med:.2f}s >= {CREATE_LIMIT}s"


def test_create_requirement_latency(api, project):
    def _create_req():
        resp = api.post(
            "/api/v1/requirements/",
            json=factories.requirement_payload(project["id"]),
        )
        assert resp.status_code in (200, 201), resp.text[:200]
        req = resp.json()
        api.delete(f"/api/v1/requirements/{req['id']}")

    med, runs = _median_of(_create_req)
    print(f"\nPOST /requirements median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < CREATE_LIMIT, f"create requirement median {med:.2f}s >= {CREATE_LIMIT}s"


def test_dashboard_summary_latency(api):
    def _call():
        resp = api.get("/api/v1/dashboard/summary")
        assert resp.status_code == 200, f"dashboard: {resp.status_code}"

    med, runs = _median_of(_call)
    print(f"\ndashboard summary median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < DASHBOARD_LIMIT, f"dashboard median {med:.2f}s >= {DASHBOARD_LIMIT}s"


def test_keyword_search_latency(api):
    def _call():
        resp = api.get("/api/v1/projects", params={"search": "QA"})
        assert resp.status_code == 200, f"search: {resp.status_code}"

    med, runs = _median_of(_call)
    print(f"\nkeyword search median {med:.2f}s runs={[f'{r:.2f}' for r in runs]}")
    assert med < SEARCH_LIMIT, f"search median {med:.2f}s >= {SEARCH_LIMIT}s"


def test_concurrent_list_reads(api):
    """10 concurrent readers on the hottest list endpoint: no 5xx, p95 fast."""
    def _one(_):
        started = time.time()
        resp = api.get("/api/v1/projects", params={"page": 1, "size": 20})
        return resp.status_code, time.time() - started

    with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        results = list(pool.map(_one, range(CONCURRENCY)))
    statuses = [s for s, _ in results]
    durations = sorted(d for _, d in results)
    p95 = durations[int(0.95 * len(durations)) - 1]
    print(f"\nconcurrent x{CONCURRENCY}: statuses={statuses} p95={p95:.2f}s")
    assert all(s == 200 for s in statuses), f"non-200 under concurrency: {statuses}"
    assert p95 < CONCURRENT_LIMIT, f"p95 {p95:.2f}s >= {CONCURRENT_LIMIT}s"
