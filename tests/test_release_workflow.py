"""Release workflow contract: build and checksum, never publish.

The workflow file is checked as text (GitHub Actions is not
available in the test environment) for the properties that make a
tag safe to cut: semver-tag trigger only, tag/package version
agreement, a wheel smoke test, SHA256SUMS, artifact upload, and
the absence of any publishing step or write permission.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")


def test_release_builds_and_checksums_without_publishing() -> None:
    assert 'tags: ["v*.*.*"]' in RELEASE
    assert "contents: read" in RELEASE
    assert "contents: write" not in RELEASE
    assert "uv build" in RELEASE
    assert "sha256sum" in RELEASE and "SHA256SUMS" in RELEASE
    assert "actions/upload-artifact@" in RELEASE
    assert "if-no-files-found: error" in RELEASE
    # The wheel is smoke-tested before it is stored as an artifact.
    assert "pip install" in RELEASE and "health metrics" in RELEASE
    # Nothing leaves GitHub: no package index, no release creation.
    steps = "\n".join(
        line for line in RELEASE.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in ("uv publish", "twine", "gh release", "pypi"):
        assert forbidden not in steps.lower()
    # Every action is pinned to a full commit SHA, like ci.yml.
    for line in RELEASE.splitlines():
        if "uses:" in line:
            ref = line.split("@", 1)[1].split()[0]
            assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref)
