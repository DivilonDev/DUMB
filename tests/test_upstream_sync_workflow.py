"""The scheduled upstream sync must submit a normal PR, never merge it."""

import re
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class UpstreamSyncWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(
            (ROOT / ".github/workflows/sync-upstream-dev.yml").read_text(
                encoding="utf-8"
            )
        )
        cls.events = cls.workflow.get("on", cls.workflow.get(True, {}))
        cls.job = cls.workflow["jobs"]["merge-upstream"]
        cls.run_script = "\n".join(step.get("run", "") for step in cls.job["steps"])

    def test_schedule_stays_at_minute_23_and_keeps_manual_dispatch(self):
        self.assertEqual(self.events["schedule"][0]["cron"], "23 * * * *")
        self.assertIn("workflow_dispatch", self.events)
        self.assertEqual(self.workflow["permissions"]["contents"], "write")
        self.assertEqual(self.workflow["permissions"]["pull-requests"], "write")

    def test_existing_sync_pr_prevents_duplicate_creation(self):
        self.assertIn("gh pr list", self.run_script)
        self.assertIn("--base dev", self.run_script)
        self.assertIn("--state open", self.run_script)
        self.assertIn('startswith("sync/upstream-dev-")', self.run_script)
        self.assertIn("awaiting checks or review", self.run_script)
        self.assertLess(
            self.run_script.index("gh pr list"),
            self.run_script.index("git push origin"),
        )

    def test_real_divergence_creates_a_normal_pr_without_auto_merge_or_force_push(self):
        self.assertIn('sync_branch="sync/upstream-dev-$GITHUB_RUN_ID"', self.run_script)
        self.assertIn("gh pr create --repo DivilonDev/DUMB --base dev", self.run_script)
        self.assertIn("normal DUMB checks and review", self.run_script)
        self.assertNotRegex(self.run_script, r"\bgh\s+pr\s+merge\b")
        self.assertNotRegex(
            self.run_script, r"\bgit\s+push\s+[^\n]*--force(?:-with-lease)?\b"
        )


if __name__ == "__main__":
    unittest.main()
