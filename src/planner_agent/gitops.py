"""GitOps release-tag inspector for redhat-cop/gitops-standards-repo-template repositories."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

MCP_TRIGGER_KINDS = {
    "MachineConfig",
    "MachineConfigPool",
    "KubeletConfig",
    "ContainerRuntimeConfig",
    "ClusterVersion",
}

_KIND_RE = re.compile(r"^\s*kind:\s*([A-Za-z0-9_.-]+)", re.MULTILINE)


def _run_git(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        timeout=10,
    )


def inspect_release_tag(
    release_tag: str,
    repo_path: str | Path | None = None,
    base_tag: str | None = None,
) -> dict[str, Any]:
    """Inspect a GitOps release tag diff to identify changed components, clusters, and MCP-triggering kinds."""
    raw_path = repo_path or os.getenv("GITOPS_REPO_PATH")
    if not raw_path:
        return {"available": False, "reason": "GITOPS_REPO_PATH is not configured."}

    repo_dir = Path(raw_path).expanduser()
    if not repo_dir.exists() or not (repo_dir / ".git").exists():
        return {"available": False, "reason": f"Git repository not found at {repo_dir}."}

    verify = _run_git(repo_dir, ["rev-parse", "--verify", f"{release_tag}^{{commit}}"])
    if verify.returncode != 0:
        return {
            "available": False,
            "repo_path": str(repo_dir),
            "release_tag": release_tag,
            "reason": f"Release tag/ref '{release_tag}' not found in {repo_dir}.",
        }

    base_ref = base_tag
    if not base_ref:
        prev = _run_git(repo_dir, ["describe", "--tags", "--abbrev=0", f"{release_tag}^"])
        if prev.returncode == 0 and prev.stdout.strip():
            base_ref = prev.stdout.strip()
        else:
            parent = _run_git(repo_dir, ["rev-parse", "--verify", f"{release_tag}^"])
            base_ref = f"{release_tag}^" if parent.returncode == 0 else None

    if base_ref:
        diff_res = _run_git(repo_dir, ["diff", "--name-only", f"{base_ref}..{release_tag}"])
    else:
        diff_res = _run_git(repo_dir, ["ls-tree", "-r", "--name-only", release_tag])

    if diff_res.returncode != 0:
        return {
            "available": False,
            "repo_path": str(repo_dir),
            "release_tag": release_tag,
            "reason": diff_res.stderr.strip() or "Failed to inspect git diff.",
        }

    changed_files = [line.strip() for line in diff_res.stdout.splitlines() if line.strip()]
    components_changed: set[str] = set()
    groups_changed: set[str] = set()
    clusters_changed: set[str] = set()
    detected_kinds: set[str] = set()

    for rel_path in changed_files:
        parts = Path(rel_path).parts
        if len(parts) >= 2:
            if parts[0] == "components":
                components_changed.add(parts[1])
            elif parts[0] == "groups":
                groups_changed.add(parts[1])
            elif parts[0] == "clusters":
                clusters_changed.add(parts[1])

        if rel_path.endswith((".yaml", ".yml")):
            show_res = _run_git(repo_dir, ["show", f"{release_tag}:{rel_path}"])
            if show_res.returncode == 0:
                for match in _KIND_RE.findall(show_res.stdout):
                    detected_kinds.add(match.strip())

    mcp_triggers = sorted(detected_kinds & MCP_TRIGGER_KINDS)
    mcp_expected = bool(mcp_triggers)

    if mcp_expected:
        summary = (
            f"Tag {release_tag} (vs {base_ref or 'root'}) modifies {len(changed_files)} file(s) "
            f"and includes MCP-triggering kind(s): {', '.join(mcp_triggers)}."
        )
    else:
        summary = (
            f"Tag {release_tag} (vs {base_ref or 'root'}) modifies {len(changed_files)} file(s) "
            f"with no MachineConfigPool-triggering manifests (kinds: {', '.join(sorted(detected_kinds)) or 'none'})."
        )

    return {
        "available": True,
        "repo_path": str(repo_dir),
        "release_tag": release_tag,
        "base_ref": base_ref,
        "changed_files": changed_files,
        "components_changed": sorted(components_changed),
        "groups_changed": sorted(groups_changed),
        "clusters_changed": sorted(clusters_changed),
        "detected_kinds": sorted(detected_kinds),
        "mcp_trigger_kinds": mcp_triggers,
        "mcp_rollout_expected": mcp_expected,
        "summary": summary,
    }
