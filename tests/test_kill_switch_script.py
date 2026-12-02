"""scripts/kill-switch.sh: `off` also resets today's token usage for every customer.

gcloud and curl are replaced by fakes on PATH, so nothing touches Google Cloud.
"""

import datetime as dt
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "kill-switch.sh"
DOCS = "projects/demo/databases/numbat/documents/guard_counters"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fakes(tmp_path):
    """Fake gcloud + curl. curl logs 'METHOD URL BODY' per call and answers runQuery with two usage docs."""
    log = tmp_path / "curl.log"
    day = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    query_reply = json.dumps([
        {"document": {"name": f"{DOCS}/tok_{day}_alice"}},
        {"document": {"name": f"{DOCS}/tok_{day}_global"}},
        {"readTime": "2026-01-01T00:00:00Z"},
    ])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exec(bin_dir / "gcloud", '#!/usr/bin/env bash\n[[ "$*" == *"print-access-token"* ]] && echo tok || echo demo\n')
    _write_exec(bin_dir / "curl", f"""#!/usr/bin/env bash
method=GET; url=""; body=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -X) method="$2"; shift 2;;
    -d) body="$2"; shift 2;;
    -H) shift 2;;
    -*) shift;;
    *) url="$1"; shift;;
  esac
done
echo "$method $url $body" >> "{log}"
[[ "$url" == *":runQuery" ]] && echo '{query_reply}'
exit 0
""")
    return bin_dir, log, day


def _run(state: str, bin_dir: Path):
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    return subprocess.run([str(SCRIPT), state], env=env, capture_output=True, text=True, timeout=30)


def test_off_resets_todays_usage_for_everyone(fakes):
    bin_dir, log, day = fakes
    result = _run("off", bin_dir)
    calls = log.read_text().splitlines()
    assert result.returncode == 0, result.stderr
    assert any(c.startswith("PATCH") and "guard_config/kill_switch" in c for c in calls)
    deletes = [c for c in calls if c.startswith("DELETE")]
    assert [d.split("/")[-1].strip() for d in deletes] == [f"tok_{day}_alice", f"tok_{day}_global"]
    assert "usage reset" in result.stdout.lower()


def test_off_query_is_limited_to_todays_token_counters(fakes):
    bin_dir, log, day = fakes
    _run("off", bin_dir)
    query = next(c for c in log.read_text().splitlines() if ":runQuery" in c)
    assert f"guard_counters/tok_{day}_" in query


def test_on_does_not_touch_usage(fakes):
    bin_dir, log, _ = fakes
    result = _run("on", bin_dir)
    calls = log.read_text().splitlines()
    assert result.returncode == 0, result.stderr
    assert not any(":runQuery" in c or c.startswith("DELETE") for c in calls)
