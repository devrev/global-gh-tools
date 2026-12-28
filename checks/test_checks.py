import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import checks.check_codeowners
import checks.check_commit_emails
import checks.check_patching_sla
import checks.check_pr_description
import checks.check_repo_yml
import checks.check_trufflehog


@contextmanager
def change_dir(destination):
    prev_dir = Path.cwd()  # Store the current directory
    os.chdir(destination)  # Change to the new directory
    try:
        yield  # Allow code execution inside the "with" block
    finally:
        os.chdir(prev_dir)  # Revert to the original directory


class TestCodeOwners(unittest.TestCase):
    def test_without_codeowners(self):
        with change_dir("checks/fixtures/codeowners/without"):
            self.assertFalse(checks.check_codeowners.check_codeowners())

    def test_with_codeowners(self):
        with change_dir("checks/fixtures/codeowners/with"):
            self.assertTrue(checks.check_codeowners.check_codeowners())


class TestPatchingSLA(unittest.TestCase):
    def test_generated_go_files_are_allowed(self):
        for filename in (
            "api/sync-service.pb.go",
            "api/sync-service.pb.validator.go",
            "mocks/sync-service.gen.go",
        ):
            with self.subTest(filename=filename):
                self.assertTrue(
                    checks.check_patching_sla.is_file_allowed(
                        filename, checks.check_patching_sla.ALLOWED_FILES
                    )
                )

    def test_regular_go_source_is_not_allowed(self):
        self.assertFalse(
            checks.check_patching_sla.is_file_allowed(
                "client/client.go", checks.check_patching_sla.ALLOWED_FILES
            )
        )


class TestRepoYaml(unittest.TestCase):
    def test_good1_file(self):
        with change_dir("checks/fixtures/repo_yml/good1"):
            self.assertTrue(checks.check_repo_yml.check_repo_yml())

    def test_bad1_file(self):
        with change_dir("checks/fixtures/repo_yml/bad1"):
            self.assertFalse(checks.check_repo_yml.check_repo_yml())


class TestTrufflehog(unittest.TestCase):
    def test_empty(self):
        with change_dir("checks/fixtures/trufflehog/empty"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_unverified_is_advisory(self):
        with change_dir("checks/fixtures/trufflehog/bad"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_override(self):
        with change_dir("checks/fixtures/trufflehog/override"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_mixed(self):
        with change_dir("checks/fixtures/trufflehog/mixed"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_two_overrides(self):
        with change_dir("checks/fixtures/trufflehog/two_overrides"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_merge_message(self):
        with change_dir("checks/fixtures/trufflehog/merge_message"):
            self.assertTrue(
                checks.check_trufflehog.check_trufflehog("./trufflehog.json")
            )

    def test_findings_deduplicated(self):
        with change_dir("checks/fixtures/trufflehog/mixed"):
            findings = checks.check_trufflehog.get_findings("./trufflehog.json")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["line"], 35)

    def test_comment_with_findings(self):
        with change_dir("checks/fixtures/trufflehog/mixed"):
            findings = checks.check_trufflehog.get_findings("./trufflehog.json")
        comment = checks.check_trufflehog.format_comment(findings, "devrev/devrev-web")
        self.assertIn(checks.check_trufflehog.COMMENT_MARKER, comment)
        self.assertIn("1 potential secret(s) found", comment)
        self.assertIn("advisory", comment)
        self.assertIn(
            "https://github.com/devrev/devrev-web/blob/3db7ee06194072a6f2af4844cab9eecf0b75da36/",
            comment,
        )
        # The raw secret value must never be included in the comment.
        self.assertNotIn("77307a65-2e93-4e47-811b-", comment)

    def test_comment_without_findings(self):
        comment = checks.check_trufflehog.format_comment([])
        self.assertEqual(comment, "")

    @staticmethod
    def make_finding(**overrides):
        finding = {
            "DetectorName": "AWS",
            "Verified": False,
            "Raw": "secret-value-never-to-be-posted",
            "SourceMetadata": {
                "Data": {
                    "Git": {"file": "config.py", "line": 12, "commit": "abcdef1234"}
                }
            },
        }
        finding.update(overrides)
        return finding

    @contextmanager
    def finding_file(self, findings):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trufflehog.json"
            path.write_text("".join(json.dumps(finding) + "\n" for finding in findings))
            yield path

    def test_status_classification_and_gating(self):
        cases = [
            ({"Verified": True}, "verified", False),
            ({"Verified": False, "VerificationError": "API timeout"}, "unknown", False),
            ({"Verified": False}, "unverified", True),
            ({"Verified": False, "VerificationError": None}, "unverified", True),
            ({"Verified": False, "VerificationError": ""}, "unverified", True),
            ({"Verified": True, "VerificationError": "API timeout"}, "verified", False),
        ]
        for fields, status, passes in cases:
            with self.subTest(fields=fields), self.finding_file(
                [self.make_finding(**fields)]
            ) as path:
                findings = checks.check_trufflehog.get_findings(path)
                self.assertEqual(findings[0]["status"], status)
                self.assertEqual(checks.check_trufflehog.check_trufflehog(path), passes)

    def test_go_module_files_are_excluded(self):
        for filename in ("go.sum", "go.mod", "nested/go.sum", "nested/go.mod"):
            for fields in ({}, {"Verified": True}, {"VerificationError": "API timeout"}):
                with self.subTest(filename=filename, fields=fields):
                    finding = self.make_finding(**fields)
                    finding["SourceMetadata"]["Data"]["Git"]["file"] = filename
                    with self.finding_file([finding]) as path:
                        self.assertEqual(checks.check_trufflehog.get_findings(path), [])
        finding = self.make_finding(Verified=True)
        finding["SourceMetadata"]["Data"]["Git"]["file"] = "nested/go.mod.backup"
        with self.finding_file([finding]) as path:
            self.assertFalse(checks.check_trufflehog.check_trufflehog(path))

    def test_deduplication_preserves_blocking_statuses(self):
        unverified = self.make_finding()
        verified = self.make_finding(Verified=True)
        unknown = self.make_finding(VerificationError="API timeout")
        with self.finding_file([unverified, unverified, verified, unknown]) as path:
            findings = checks.check_trufflehog.get_findings(path)
            self.assertEqual(len(findings), 3)
            self.assertFalse(checks.check_trufflehog.check_trufflehog(path))

    def test_overrides_suppress_blocking_findings(self):
        with self.finding_file(
            [
                self.make_finding(Verified=True),
                self.make_finding(VerificationError="API timeout"),
            ]
        ) as path:
            creds_file = path.parent / "creds.yml"
            creds_file.write_text('allow:\n  - path: "config.py"\n    lines: "12"\n')
            with patch.object(checks.check_trufflehog, "CREDS_FILE", str(creds_file)):
                self.assertEqual(checks.check_trufflehog.get_findings(path), [])
                self.assertTrue(checks.check_trufflehog.check_trufflehog(path))

    def test_comment_labels_all_statuses_without_exposing_secrets(self):
        with self.finding_file(
            [
                self.make_finding(),
                self.make_finding(Verified=True),
                self.make_finding(VerificationError="API timeout with sensitive details"),
            ]
        ) as path:
            findings = checks.check_trufflehog.get_findings(path)
        comment = checks.check_trufflehog.format_comment(findings, "devrev/example")
        self.assertIn("| Type |", comment)
        for status in ("verified", "unknown", "unverified"):
            self.assertIn(f"| {status} |", comment)
        self.assertIn("**fails**", comment)
        self.assertNotIn("secret-value-never-to-be-posted", comment)
        self.assertNotIn("sensitive details", comment)

    def test_cli_exit_codes_and_comment_files(self):
        script = Path(checks.check_trufflehog.__file__).resolve()
        cases = [
            ([], 0),
            ([self.make_finding()], 0),
            ([self.make_finding(Verified=True)], 1),
            ([self.make_finding(VerificationError="API timeout")], 1),
            ([self.make_finding(), self.make_finding(Verified=True)], 1),
        ]
        for findings, exit_code in cases:
            with self.subTest(findings=findings), self.finding_file(findings) as path:
                comment_file = path.parent / "comment.md"
                # A clean scan must clear any stale output from a previous run.
                comment_file.write_text("stale findings")
                result = subprocess.run(
                    [sys.executable, str(script), str(path), str(comment_file)],
                    cwd=path.parent,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, exit_code, result.stderr)
                comment = comment_file.read_text()
                if findings:
                    self.assertIn("potential secret(s) found", comment)
                else:
                    self.assertEqual(comment, "")


class TestCommitEmails(unittest.TestCase):
    def test_good(self):
        with change_dir("checks/fixtures/emails/good"):
            self.assertTrue(checks.check_commit_emails.check_commit_emails())

    def test_bad(self):
        with change_dir("checks/fixtures/emails/bad"):
            self.assertFalse(checks.check_commit_emails.check_commit_emails())


class TestPRDescription(unittest.TestCase):
    def test_valid_iss_link(self):
        with open("checks/fixtures/pr_description/valid/iss_link.txt", "r") as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_valid_tkt_link(self):
        with open("checks/fixtures/pr_description/valid/tkt_link.txt", "r") as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_valid_task_link(self):
        with open("checks/fixtures/pr_description/valid/task_link.txt", "r") as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_valid_full_url(self):
        with open("checks/fixtures/pr_description/valid/full_url.txt", "r") as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_valid_generic_display_id(self):
        with open(
            "checks/fixtures/pr_description/valid/generic_display_id.txt", "r"
        ) as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_valid_issue_url_display_id(self):
        with open(
            "checks/fixtures/pr_description/valid/issue_url_display_id.txt", "r"
        ) as f:
            description = f.read()
        self.assertTrue(checks.check_pr_description.check_description(description))

    def test_invalid_no_link(self):
        with open("checks/fixtures/pr_description/invalid/no_link.txt", "r") as f:
            description = f.read()
        self.assertFalse(checks.check_pr_description.check_description(description))

    def test_invalid_wrong_format(self):
        with open("checks/fixtures/pr_description/invalid/wrong_format.txt", "r") as f:
            description = f.read()
        self.assertFalse(checks.check_pr_description.check_description(description))

    def test_invalid_issue_url_lowercase_key(self):
        with open(
            "checks/fixtures/pr_description/invalid/issue_url_lowercase_key.txt", "r"
        ) as f:
            description = f.read()
        self.assertFalse(checks.check_pr_description.check_description(description))


if __name__ == "__main__":
    unittest.main()
