"""Update only the two reviewed sections of the existing IntelliSupport EC2 timer script."""

from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile


SCRIPT = Path("/usr/local/bin/intellisupport-main")
STATE = Path("/home/ubuntu/.local/state/intellisupport")
INFRA = "docker-compose.prod.yml docker-compose.dinov3.yml Caddyfile"
SCHEMA = "backend/scripts/schema.sql"
GUARD = f'if ! git diff --quiet "$old" "$next" -- {INFRA} {SCHEMA}; then'
REVIEW = r'''# Schema approval is external to Git and cannot approve Compose or Caddy.
check_release_files() {
    git diff --quiet "$old" "$next" -- docker-compose.prod.yml docker-compose.dinov3.yml Caddyfile || {
        echo 'Infrastructure changed. Review and apply configuration separately.' >&2
        return 1
    }
    local rc approval=/etc/intellisupport-schema-approval
    if git diff --quiet "$old" "$next" -- backend/scripts/schema.sql; then
        return 0
    else
        rc=$?
        [[ "$rc" == 1 ]] || return "$rc"
    fi
    if [[ ! -f "$approval" || -L "$approval" ]] ||
       [[ "$(find "$approval" -type f -user root ! -perm /022 -mmin -1440 -print)" != "$approval" ]] ||
       [[ "$(cat "$approval")" != "$old $next" ]]; then
        echo "Schema migration requires approval for $old -> $next" >&2
        return 1
    fi
}
check_release_files'''
SMOKE = 'timeout 180 python3 -I deploy/verify_release.py "$next"'


def patch(source):
    """Refuse unexpected versions instead of weakening existing protections."""
    lines = source.splitlines()
    anchors = [
        'flock -n 9 || exit 0',
        '/usr/local/bin/intellisupport-ci "$next" || return 1',
        'if ! verify_main; then',
        GUARD,
        'trap failed EXIT',
        'git checkout -q --detach "$next"',
        'verify_main',
        'start "$next"',
        'health "$next"',
        'mv "$state/pending" "$state/previous"',
    ]
    stripped = [line.strip() for line in lines]
    if any(stripped.count(anchor) != 1 for anchor in anchors):
        raise ValueError("Unrecognized deployment script or guards already installed")
    indices = [stripped.index(anchor) for anchor in anchors]
    if indices != sorted(indices):
        raise ValueError("Unexpected deployment sequence")
    guard = indices[3]
    if stripped[guard + 1:guard + 4] != [
        "echo 'Infrastructure or schema changed. Apply the reviewed migration and configuration first.' >&2",
        "exit 1", "fi",
    ]:
        raise ValueError("Unexpected infrastructure guard")
    # Recheck authorization after the build and before replacing any container.
    lines[indices[8]] = SMOKE + '\nhealth "$next"'
    lines[indices[7]] = 'check_release_files\nstart "$next"'
    lines[guard:guard + 4] = [REVIEW]
    return "\n".join(lines) + "\n"


def install():
    import fcntl

    # Use the timer's own lock. Neither stop the timer nor interrupt a deployment.
    with (STATE / "lock").open("a") as lock, tempfile.TemporaryDirectory() as temp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (STATE / "pending").exists() or SCRIPT.is_symlink():
            raise SystemExit("Check the pending rollback and installed script first")
        original = SCRIPT.read_text()
        candidate = Path(temp) / "intellisupport-main"
        candidate.write_text(patch(original))
        subprocess.run(["bash", "-n", candidate], check=True)
        if subprocess.run(["diff", "-u", SCRIPT, candidate]).returncode != 1:
            raise SystemExit("Could not display the installation diff")
        if input("Type INSTALL to apply these changes: ") != "INSTALL":
            raise SystemExit("Cancelled")
        if SCRIPT.read_text() != original:
            raise SystemExit("Host script changed during review")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = SCRIPT.with_suffix(".bak-" + stamp)
        staged = SCRIPT.with_suffix(".new-" + stamp)
        subprocess.run(["sudo", "cp", "-a", SCRIPT, backup], check=True)
        print(f"Saved original as {backup}", flush=True)
        subprocess.run(["sudo", "install", "-m", "0755", candidate, staged], check=True)
        subprocess.run(["sudo", "mv", "-T", staged, SCRIPT], check=True)
        print("Installed. The timer will use the new script on its next run.")


if __name__ == "__main__":
    install()
