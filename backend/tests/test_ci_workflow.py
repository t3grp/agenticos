"""Properties of `ci.yml` itself whose failure mode is a build that looks fine.

`test_ci_parity.py` next door asks whether `make check` runs what CI runs. This
file asks a different question about the same file: whether CI *runs at all*, and
whether it is bounded when it does.

  - Pull requests run the real required checks, scoped by the `changes`
    job to the suites their paths can affect; the merge queue runs the
    full gate on merge_group, and authorized manual dispatches remain
    available for pre-checks. Push and schedule triggers are deliberately
    absent. A skipped required check counts as a pass, so no job may skip
    by accident: an unset `changes` output means run, matrix shards fail
    fast, and the aggregators refuse a failed shard before installing
    anything (#572).
  - `changes` was the only job declaring `timeout-minutes`, so every other job
    inherited GitHub's default of 360 minutes, and a stalled required check would
    have been held for six hours with nothing in this repository ending it sooner
    (#364). That bound was written against a stall nobody had seen yet; fourteen
    e2e runs then hit it in four days (#879).
  - Which is how the third property arrived. A job ended by its own bound reports
    `cancelled`, indistinguishable at a glance from a run somebody superseded - so
    a step reaching a third-party apt mirror on every run is a step that can put a
    green diff behind a conclusion that reads as somebody else's doing.

None is testable by running CI, which is the whole difficulty: a workflow that does
not trigger produces no evidence at all, and a bound is only exercised by the
incident it exists to shorten.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
MAKEFILE = REPO_ROOT / "Makefile"

# Leave room for cold runs while retaining a bound on every CI job.
MAX_TIMEOUT_MINUTES = 90


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    with WORKFLOW.open() as handle:
        loaded: dict[str, Any] = yaml.safe_load(handle)
    return loaded


@pytest.fixture(scope="module")
def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """The `on:` block.

    Keyed by `True`, not by `"on"`. YAML 1.1 resolves a bare `on` to a boolean and
    PyYAML implements 1.1, so the obvious spelling of this lookup raises `KeyError`
    against a workflow that is perfectly valid to GitHub.
    """
    block: dict[str, Any] = workflow[True]
    return block


class TestWorkflowEvents:
    """Real scoped PR checks, merge-queue full gate, manual dispatch."""

    def test_trigger_set_and_pr_actions_are_exact(self, triggers: dict[str, Any]) -> None:
        # The trigger set is the whole policy: pull_request runs the real
        # required checks scoped by `changes`, merge_group runs the full
        # gate, and workflow_dispatch is the authorized pre-check. Nothing
        # else starts a run.
        assert set(triggers) == {"pull_request", "merge_group", "workflow_dispatch"}
        assert triggers["pull_request"]["types"] == [
            "opened",
            "synchronize",
            "reopened",
            "ready_for_review",
        ]

    def test_no_required_job_skips_pull_request_events(self, workflow: dict[str, Any]) -> None:
        """Required checks run on PRs; only scope may skip a suite (#572).

        A placeholder gate (`github.event_name != 'pull_request'`) on a
        required job posts a skipped check, which GitHub counts as a pass
        with no suite run. The one job allowed an event condition is
        `parsing-eval`, which is not required and only defers to
        ready-for-review on pull requests.
        """
        jobs = workflow["jobs"]
        required = (
            "changes",
            "test",
            "test-frontend",
            "e2e",
            "lint",
            "lint-frontend",
            "docs",
            "security",
        )
        for name in required:
            assert "github.event_name" not in jobs[name].get("if", ""), name
        event_gated = {
            name for name, job in jobs.items() if "github.event_name" in job.get("if", "")
        }
        assert event_gated == {"parsing-eval"}

    def test_matrix_shards_fail_fast(self, workflow: dict[str, Any]) -> None:
        """A failed shard cancels its siblings instead of holding the queue."""
        matrices = {
            name: job["strategy"]
            for name, job in workflow["jobs"].items()
            if "matrix" in job.get("strategy", {})
        }
        assert set(matrices) == {"test-shard", "frontend-shards", "e2e-shards"}
        for name, strategy in matrices.items():
            assert strategy.get("fail-fast") is True, name

    def test_required_contexts_remain_named_jobs(self, workflow: dict[str, Any]) -> None:
        jobs = workflow["jobs"]
        assert {"test", "test-frontend", "e2e", "lint", "lint-frontend", "docs"} <= set(jobs)
        assert jobs["security"]["name"] == "Security Scan"

    def test_no_trigger_is_filtered_by_path(self, triggers: dict[str, Any]) -> None:
        """No event may hide required checks behind a path filter."""
        filtered = {
            event: config
            for event, config in triggers.items()
            if {"paths", "paths-ignore"} & set(config or {})
        }
        assert not filtered, f"path filters appear on {sorted(filtered)}."

    def test_unset_scope_outputs_mean_run_never_skip(self, workflow: dict[str, Any]) -> None:
        """Queue/dispatch leave scope unset; unset means run, never skip."""
        assert workflow["jobs"]["changes"]["outputs"]["full"] == "true"
        # The same rule for `full` itself: if `changes` fails before its
        # outputs are set, `full` is unset, and a gated job comparing it
        # with `== 'true'` would skip - a skipped required check counts
        # as a pass with no suite run (#572).
        for name, job in workflow["jobs"].items():
            condition = job.get("if", "")
            assert "needs.changes.outputs.full == 'true'" not in condition, name
            if "needs.changes.outputs.full" in condition:
                assert "needs.changes.outputs.full != 'false'" in condition, name
        for job, output in {
            "test-shard": "backend",
            "test": "backend",
            "lint-frontend": "frontend",
            "frontend-shards": "frontend",
            "build-frontend": "frontend",
            "test-frontend": "frontend",
            "e2e-shards": "e2e",
            "e2e": "e2e",
        }.items():
            assert f"needs.changes.outputs.{output} != 'false'" in workflow["jobs"][job]["if"]

    def test_aggregators_refuse_failed_shards_before_installing(
        self, workflow: dict[str, Any]
    ) -> None:
        """A failed shard is refused before install time can mask it (#572).

        Refusal must also end the aggregator: a later step carrying
        `!cancelled()` would still install and run diagnostics after the
        refusal, delaying the failed required check the queue ejects on.
        """
        for job_name in ("test", "test-frontend"):
            steps = workflow["jobs"][job_name]["steps"]
            names = [step.get("name", "") for step in steps]
            refuse = min(i for i, name in enumerate(names) if name.startswith("Require every"))
            install = min(
                i
                for i, name in enumerate(names)
                if name.startswith(("Install", "Setup Bun", "Set up"))
            )
            assert refuse < install, f"{job_name} installs before refusing a failed shard"
            guarded = [
                step.get("name", "")
                for step in steps[refuse:]
                if "!cancelled()" in step.get("if", "")
            ]
            assert not guarded, f"{job_name} keeps running after refusal: {guarded}"
        e2e_steps = workflow["jobs"]["e2e"]["steps"]
        assert len(e2e_steps) == 1
        assert e2e_steps[0]["name"].startswith("Require every")

    def test_no_step_classifies_a_push_to_t3(self, workflow: dict[str, Any]) -> None:
        """The workflow has no push trigger and never classifies a push to `t3`."""
        steps = workflow["jobs"]["changes"]["steps"]
        assert "pushed" not in {step.get("id") for step in steps}
        outputs = workflow["jobs"]["changes"]["outputs"]
        assert not any("steps.pushed" in str(value) for value in outputs.values())


class TestWorkerBackedJourneys:
    """A started worker must enable the journeys' durable-completion assertions."""

    def test_the_started_worker_enables_completion_assertions(
        self, workflow: dict[str, Any]
    ) -> None:
        job = workflow["jobs"]["e2e-shards"]
        steps = job["steps"]
        worker = next(i for i, step in enumerate(steps) if "-m app.worker" in step.get("run", ""))
        run = next(i for i, step in enumerate(steps) if "test:e2e" in step.get("run", ""))
        assert worker < run
        environment = {**workflow.get("env", {}), **job.get("env", {}), **steps[run].get("env", {})}
        assert environment.get("E2E_WORKER") == "1", (
            "The CI worker is running, but E2E_WORKER=1 is absent: workflow journeys skip "
            "their completion assertions and teardown can cancel work still being settled."
        )


class TestNativeBrowserAcceptance:
    """Full backend CI must execute the native credential and teaching cases."""

    def test_backend_cases_receive_a_verified_browser(self, workflow: dict[str, Any]) -> None:
        job = workflow["jobs"]["test-shard"]
        steps = job["steps"]
        run = next(i for i, step in enumerate(steps) if step.get("run", "").strip() == "make test")
        assert steps[run]["env"]["BACKEND_SHARD"] == "${{ matrix.shard }}/3"
        environment = {**workflow.get("env", {}), **job.get("env", {}), **steps[run].get("env", {})}
        assert environment.get("T3OS_TEST_CHROMIUM_EXECUTABLE") == "/usr/bin/google-chrome"
        # CI steps call Makefile targets (`test_ci_parity.py`), so the check is the
        # `ci-browser-runtime-check` target, and its recipe must hold the probe.
        target = "ci-browser-runtime-check"
        verified = [
            i for i, step in enumerate(steps) if step.get("run", "").strip() == f"make {target}"
        ]
        assert len(verified) == 1 and verified[0] < run
        assert not steps[verified[0]].get("continue-on-error", False)
        lines = MAKEFILE.read_text().splitlines()
        start = lines.index(f"{target}:") + 1
        recipe = []
        for line in lines[start:]:
            if not line.startswith("\t"):
                break
            recipe.append(line.strip())
        assert recipe == [
            'test -x "$(T3OS_TEST_CHROMIUM_EXECUTABLE)"',
            '"$(T3OS_TEST_CHROMIUM_EXECUTABLE)" --version',
        ]


class TestEveryJobBoundsItsOwnRuntime:
    """Six hours of a hung job is a required check nothing in this repository ends."""

    def test_every_job_declares_a_timeout(self, workflow: dict[str, Any]) -> None:
        missing = sorted(
            name for name, job in workflow["jobs"].items() if "timeout-minutes" not in job
        )
        assert not missing, (
            f"{missing} declare no `timeout-minutes`, so each inherits GitHub's default of "
            "360 minutes - #364. Give the job a bound several times its observed worst case."
        )

    def test_no_timeout_is_so_generous_it_bounds_nothing(self, workflow: dict[str, Any]) -> None:
        excessive = sorted(
            name
            for name, job in workflow["jobs"].items()
            if job.get("timeout-minutes", 0) > MAX_TIMEOUT_MINUTES
        )
        assert not excessive, (
            f"{excessive} allow more than {MAX_TIMEOUT_MINUTES} minutes, which is several "
            "times the slowest job this workflow has ever run."
        )


class TestNoStepInstallsSystemPackages:
    """The one stall this workflow has actually had, and the shape of it.

    `playwright install --with-deps` runs `apt-get` against the runner's Azure
    mirror. When that mirror is unreachable apt falls back to the public archive
    and stalls with no bound of its own - fourteen `e2e` runs between 14 and 18
    August, every one in that step, every one ended at 25 minutes by the job's
    `timeout-minutes` and reported as `cancelled` (#879).

    It is worth a test rather than a comment because re-adding the flag is the
    obvious thing to do: it is what Playwright's own documentation recommends, it
    is what the step said for months, and on a runner whose mirror answers it
    costs seconds and looks harmless.
    """

    def test_no_step_shells_out_to_apt(self, workflow: dict[str, Any]) -> None:
        offenders = [
            f"{job_name}/{step.get('name', step['run'].splitlines()[0])}"
            for job_name, job in workflow["jobs"].items()
            for step in job.get("steps", [])
            if "run" in step and ("--with-deps" in step["run"] or "apt-get" in step["run"])
        ]
        assert not offenders, (
            f"{offenders} install system packages during the run. apt reaches a mirror this "
            "repository does not control and stalls unbounded when it is unavailable, which "
            "ends the job at its `timeout-minutes` and reports `cancelled` rather than a "
            "failure naming the step - #879. The runner image already carries every library "
            "Chromium links against."
        )


class TestTyDiagnosticsAreVisibleOnGitHub:
    """A `ty` diagnostic's default output is plain text on stdout, so a run
    carrying 61 of them looked identical to one with zero: green check, no
    annotation, nothing pointing a reader at the log - true whether or not the
    diagnostic failed the run.

    `ty` switches to GitHub's own `::warning file=…,line=…::` annotation syntax
    when `TY_OUTPUT_FORMAT=github` is set in its environment - the `lint` job sets
    it, so the exact same `make lint-backend` call surfaces every diagnostic as an
    inline annotation on the run and the diff. This is what stops that setting
    silently reverting; `test_coverage_gate.py::TestTypeGateMatchesCoverageGate`
    is the matching guard for `error-on-warning`, which now decides whether that
    same diagnostic also fails the run.
    """

    def test_the_lint_job_asks_ty_for_github_annotations(self, workflow: dict[str, Any]) -> None:
        env = workflow["jobs"]["lint"].get("env", {})
        assert env.get("TY_OUTPUT_FORMAT") == "github", (
            "the `lint` job no longer sets TY_OUTPUT_FORMAT=github, so a ty diagnostic "
            "goes back to being plain text on stdout - a green check with nothing on the "
            "run or the diff pointing anyone at it."
        )
