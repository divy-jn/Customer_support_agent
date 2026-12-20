"""Offline checks for the EC2 timer changes and the manual hosted smoke test."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import install_release_guards as guards
import verify_release as release


SHA = "b" * 40
BASE = "a" * 40



class Sites(unittest.TestCase):
    def setUp(self):
        self.health = {"status": "healthy", "supabase_connected": True, "git_sha": SHA}
        self.pages = {path: f"<h1>{heading}</h1>" for path, heading in release.PORTALS.items()}
        self.pages["/"] = "".join(f'<a href="{p}">Login</a>' for p in release.PORTALS)
        fetch = patch.object(release, "get", side_effect=self.fetch)
        fetch.start()
        self.addCleanup(fetch.stop)

    def fetch(self, path):
        return json.dumps(self.health) if path == "/health" else self.pages[path]

    def test_all_required(self):
        release.verify(SHA, 0)
        for field, value in [("status", "down"), ("git_sha", BASE), ("supabase_connected", "false")]:
            with self.subTest(field=field), patch.dict(self.health, {field: value}):
                with self.assertRaises(ValueError):
                    release.verify(SHA, 0)
        for path in self.pages:
            with self.subTest(path=path), patch.dict(self.pages, {path: "<script>Staff sign-in</script>"}):
                with self.assertRaises(ValueError):
                    release.verify(SHA, 0)

    def test_transient_failure_rechecks_the_site(self):
        self.health["git_sha"] = BASE
        with patch.object(release.time, "sleep", side_effect=lambda _: self.health.update(git_sha=SHA)) as wait:
            release.verify(SHA)
        wait.assert_called_once()

    def test_bad_revision(self):
        with self.assertRaises(ValueError):
            release.verify("", 0)

    def test_workflow_cannot_start_on_push_or_ci_completion(self):
        workflow = Path(__file__).parents[1] / ".github/workflows/verify-release.yml"
        trigger = workflow.read_text().split("\non:\n")[1].split("\npermissions:")[0]
        self.assertEqual(trigger.strip(), "workflow_dispatch:")


class Guards(unittest.TestCase):
    def test_only_expected_timer_is_patched(self):
        source = f'''set -euo pipefail
flock -n 9 || exit 0
verify_main() {{
    /usr/local/bin/intellisupport-ci "$next" || return 1
}}
if ! verify_main; then
    exit 1
fi
{guards.GUARD}
    echo 'Infrastructure or schema changed. Apply the reviewed migration and configuration first.' >&2
    exit 1
fi
trap failed EXIT
git checkout -q --detach "$next"
verify_main
start "$next"
health "$next"
mv "$state/pending" "$state/previous"
trap - EXIT INT TERM
'''
        installed = guards.patch(source)
        if os.name == "posix":
            subprocess.run(["bash", "-n"], input=installed, text=True, check=True)
        self.assertIn('verify_main\ncheck_release_files\nstart "$next"\n' + guards.SMOKE, installed)
        self.assertIn(guards.SMOKE + '\nhealth "$next"', installed)
        self.assertLess(installed.index(guards.SMOKE), installed.index('mv "$state/pending"'))
        for bad in (installed, source * 2, source.replace("intellisupport-ci", "other"),
                    source.replace("exit 1", "exit 0")):
            with self.assertRaises(ValueError):
                guards.patch(bad)

    @unittest.skipUnless(os.name == "posix", "Requires the Linux deployment shell")
    def test_schema_approval_cannot_override_infrastructure_or_diff_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            approval = Path(folder) / "approval"
            # Substitute only the root ownership test, so this also runs unprivileged.
            body = guards.REVIEW.replace("/etc/intellisupport-schema-approval", "./approval")
            body = body.replace("-user root", "-user $(id -un)")
            script = r'''set -euo pipefail
git() {
    case "$*" in
        *schema.sql) return "$schema" ;;
        *Caddyfile) return "$infra" ;;
        *) return 99 ;;
    esac
}
''' + body
            for schema, infra, pair, expected in [
                (0, 0, None, True), (1, 0, None, False), (1, 0, f"{BASE} {SHA}", True),
                (1, 0, f"{SHA} {BASE}", False), (1, 1, f"{BASE} {SHA}", False),
                (0, 1, None, False), (128, 0, f"{BASE} {SHA}", False),
                (0, 128, None, False), (1, 0, "expired", False),
            ]:
                with self.subTest(schema=schema, infra=infra, pair=pair):
                    approval.unlink(missing_ok=True)
                    if pair:
                        approval.write_text(f"{BASE} {SHA}" if pair == "expired" else pair)
                        approval.chmod(0o644)
                        if pair == "expired":
                            os.utime(approval, (1_700_000_000, 1_700_000_000))
                    proc = subprocess.run(["bash"], input=script, text=True, cwd=folder,
                                          env=dict(os.environ, old=BASE, next=SHA,
                                                   schema=str(schema), infra=str(infra)),
                                          capture_output=True)
                    self.assertEqual(proc.returncode == 0, expected, proc.stderr)
