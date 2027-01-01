"""Test workflow cleanup against real stale symlinks. Requires bash and PyYAML."""

import os
from pathlib import Path
import subprocess
import tempfile

import yaml


def main():
    root = Path(__file__).resolve().parents[1]
    checks = 0
    for name in ("build.yml", "build-all.yml", "build-ipa.yml"):
        workflow = yaml.safe_load((root / ".github/workflows" / name).read_text())
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if "run" in step:
                    subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
                if step.get("name") != "Unlink legacy OpenSSL before installing dependencies":
                    continue
                with tempfile.TemporaryDirectory(prefix="chess-homebrew-test-") as directory:
                    prefix = Path(directory)
                    (prefix / "bin").mkdir()
                    brew = prefix / "brew"
                    brew.write_text('''#!/bin/bash
case "$1" in
  --prefix) printf '%s\n' "$MOCK_PREFIX" ;;
  list|unlink) exit 0 ;;
  *) exit 2 ;;
esac
''')
                    brew.chmod(0o755)
                    link = prefix / "bin/openssl"
                    for target, remove in (
                        (str(prefix / "opt/openssl@1.1/bin/openssl"), True),
                        (str(prefix / "Cellar/openssl@1.1/1.1.1w/bin/openssl"), True),
                        ("../opt/openssl@1.1/bin/openssl", True),
                        ("../Cellar/openssl@1.1/1.1.1w/bin/openssl", True),
                        (str(prefix / "opt/openssl@3/bin/openssl"), False),
                        ("/usr/bin/openssl", False),
                        (str(prefix / "opt/openssl@1.10/bin/openssl"), False),
                        (None, False),
                    ):
                        if target is not None:
                            link.symlink_to(target)
                        else:
                            link.write_text("keep this executable")
                        subprocess.run(
                            ["bash", "-e", "-c", step["run"]], check=True,
                            env={**os.environ, "PATH": str(prefix) + ":" + os.environ["PATH"],
                                 "MOCK_PREFIX": str(prefix)},
                        )
                        assert (not os.path.lexists(link)) == remove, (name, target)
                        if os.path.lexists(link):
                            if target is None:
                                assert link.read_text() == "keep this executable"
                            else:
                                assert os.readlink(link) == target
                            link.unlink()
                        checks += 1
    print(f"{checks} Homebrew cleanup regression checks passed; workflow shell syntax passed")


if __name__ == "__main__":
    main()
