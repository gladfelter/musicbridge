"""Validate the pi package surface (manifest, skills, docs) without loading pi.

Pi only warns on most skill problems, so a malformed SKILL.md silently disappears from
routing. These checks are cheap and catch that.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def parse_frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}
    _, _, rest = text.partition("---")
    block, _, _ = rest.partition("\n---")
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line.startswith((" ", "\t", "#")):
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip('"')
    return fields


@pytest.fixture(scope="module")
def manifest() -> dict:
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))


def test_manifest_declares_package_resources(manifest):
    assert "pi-package" in manifest["keywords"]
    assert manifest["pi"]["extensions"] == ["./extensions/musicbridge.ts"]
    assert manifest["pi"]["skills"] == ["./skills"]
    assert manifest["license"] == "MIT"
    assert (ROOT / "LICENSE").exists()


def test_manifest_does_not_bundle_host_packages(manifest):
    # Host-provided packages must be peers, never dependencies (duplicate-module bugs).
    dependencies = manifest.get("dependencies", {})
    for host_package in ("@earendil-works/pi-coding-agent", "@earendil-works/pi-ai", "typebox"):
        assert host_package not in dependencies
        assert host_package in manifest.get("peerDependencies", {})


def test_extension_entrypoint_exists_and_registers():
    path = ROOT / "extensions" / "musicbridge.ts"
    assert path.exists()
    source = path.read_text(encoding="utf-8")
    assert "export default function (pi: ExtensionAPI)" in source
    assert "pi.registerTool(" in source
    assert "pi.registerCommand(" in source


def test_skills_are_well_formed():
    skill_files = sorted((ROOT / "skills").glob("*/SKILL.md"))
    assert len(skill_files) == 4, [p.parent.name for p in skill_files]
    for path in skill_files:
        fields = parse_frontmatter(path)
        assert fields, f"{path} has no frontmatter"
        name = fields.get("name", "")
        assert NAME_RE.match(name), f"{path}: invalid skill name {name!r}"
        assert name == path.parent.name, f"{path}: name must match directory"
        assert len(name) <= 64
        description = fields.get("description", "")
        assert len(description) >= 40, f"{path}: description too short for routing"
        assert len(description) <= 1024, f"{path}: description over the 1024-char limit"
        assert fields.get("license") == "MIT"
        body = path.read_text(encoding="utf-8")
        assert "musicbridge " in body, f"{path}: never mentions a CLI command"


def test_skill_descriptions_are_distinct_and_routing_oriented():
    descriptions = []
    for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
        descriptions.append(parse_frontmatter(path)["description"].lower())
    assert len(set(descriptions)) == len(descriptions)
    # Each description should say when it applies, not just what the feature is.
    for description in descriptions:
        assert " use when " in f" {description} " or description.startswith("when ")


def test_required_docs_and_specs_exist():
    for relative in (
        "README.md",
        "SETUP.md",
        "CHANGELOG.md",
        "LICENSE",
        "specs/backend-fakes.md",
        "specs/integration-test-plan.md",
        "scripts/smoke_extension.mjs",
    ):
        assert (ROOT / relative).exists(), relative


def test_gitignore_covers_secrets_and_local_state():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for pattern in ("*.token.json", "oauth.json", "*.db", ".venv/", "credentials/"):
        assert pattern in lines, pattern


def test_no_credentials_are_committed():
    """Guard against committing a real token: fixtures/placeholders are fine, secrets are not."""
    secret_patterns = {
        "oauth token literal": re.compile(r'"(?:refresh_token|access_token)"\s*:\s*"[A-Za-z0-9._\-]{16,}"'),
        "ytmusic cookie auth": re.compile(r"\bsp_dc=[A-Za-z0-9%_\-]{16,}"),
        "google sapisidhash": re.compile(r"SAPISIDHASH [0-9a-f]{10,}"),
    }
    suspicious = []
    for path in ROOT.rglob("*"):
        if any(part in {".git", ".venv", "node_modules", "__pycache__", ".pi"} for part in path.parts):
            continue
        # Test fixtures legitimately contain obviously-fake token literals.
        if "tests" in path.parts:
            continue
        if not path.is_file() or path.suffix not in {".json", ".md", ".py", ".ts"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for label, pattern in secret_patterns.items():
            if pattern.search(text):
                suspicious.append(f"{path.relative_to(ROOT)}: {label}")
    assert not suspicious, suspicious


def test_fake_catalog_matches_the_demo_catalog():
    """The fakes pin a copy of the demo catalog; keep the two from drifting."""
    import hashlib

    source = ROOT / "src" / "musicbridge" / "data" / "demo_catalog.json"
    copy = ROOT / "tests" / "fakes" / "data" / "demo_catalog.json"
    assert copy.exists(), "tests/fakes/data/demo_catalog.json is missing"
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()  # noqa: E731
    assert digest(source) == digest(copy), (
        "tests/fakes/data/demo_catalog.json drifted from src/musicbridge/data/demo_catalog.json; "
        "copy it again so fakes and the demo backend stay in sync"
    )
