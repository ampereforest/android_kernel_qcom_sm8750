#!/usr/bin/env python3
"""
Artifact-Gated CI Resolver for all 6 Tarostream 6.12 Kernel Root Variants.

For each upstream root repository, queries GitHub Actions API for the latest
successful CI run that actually contains a non-expired Manager APK artifact
(matching the tiann/KernelSU Build Manager pattern), pins the kernel source
checkout to that exact matched run's head_sha, and optionally downloads and
verifies all 6 matching Manager APKs into the unified `managers/` artifact.
"""

import argparse
import gzip
import hashlib
import http.client
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile

VARIANTS = [
    {
        "flavor": "bakasu",
        "display_name": "BakaSU",
        "repo": "Baka-SU/BakaSU",
        "branch": "main",
        "dir_name": "BakaSU",
        "artifact_candidates": ["Manager-release", "manager"],
        "apk_prefix": "BakaSU",
        "use_susfs": True,
        "apply_susfs_patch": False,
        "susfs_fork_repo": None,
        "susfs_fork_branch": None,
    },
    {
        "flavor": "kernelsu",
        "display_name": "KernelSU",
        "repo": "tiann/KernelSU",
        "branch": "main",
        "dir_name": "KernelSU",
        "artifact_candidates": ["manager"],
        "apk_prefix": "KernelSU",
        "use_susfs": True,
        "apply_susfs_patch": True,
        "susfs_fork_repo": None,
        "susfs_fork_branch": None,
    },
    {
        "flavor": "ksun",
        "display_name": "KernelSU-Next",
        "repo": "KernelSU-Next/KernelSU-Next",
        "branch": "dev",
        "dir_name": "KernelSU-Next",
        "artifact_candidates": ["manager"],
        "apk_prefix": "KernelSU_Next",
        "use_susfs": True,
        "apply_susfs_patch": False,
        "susfs_fork_repo": "pershoot/KernelSU-Next",
        "susfs_fork_branch": "dev-susfs",
    },
    {
        "flavor": "sukisu",
        "display_name": "SukiSU-Ultra",
        "repo": "SukiSU-Ultra/SukiSU-Ultra",
        "branch": "main",
        "dir_name": "SukiSU-Ultra",
        "artifact_candidates": ["Manager", "manager"],
        "apk_prefix": "SukiSU",
        "use_susfs": False,
        "apply_susfs_patch": False,
        "susfs_fork_repo": None,
        "susfs_fork_branch": None,
    },
    {
        "flavor": "kowsu",
        "display_name": "KowSU",
        "repo": "KOWX712/KernelSU",
        "branch": "master",
        "dir_name": "KowSU",
        "artifact_candidates": ["manager"],
        "apk_prefix": "KowSU",
        "use_susfs": False,
        "apply_susfs_patch": False,
        "susfs_fork_repo": None,
        "susfs_fork_branch": None,
    },
    {
        "flavor": "finasu",
        "display_name": "FinaSU",
        "repo": "LyraVoid/FinaSU",
        "branch": "master",
        "dir_name": "FinaSU",
        "artifact_candidates": ["manager"],
        "apk_prefix": "FinaSU",
        "use_susfs": True,
        "apply_susfs_patch": False,
        "susfs_fork_repo": None,
        "susfs_fork_branch": None,
    },
]


def get_auth_headers():
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        try:
            r = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip():
                token = r.stdout.strip()
        except Exception:
            pass
    headers = {
        "Accept": "application/vnd.github+json",
        "Accept-Encoding": "gzip",
        "User-Agent": "tarostream-612-root-resolver",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def api_get(url, headers, retries=4):
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except (http.client.IncompleteRead, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(attempt * 1.5)
    raise RuntimeError(f"GitHub API GET failed after {retries} tries: {url} -> {last_err}")


SKIP_WF_SUBSTRS = (
    "auto label",
    "shellcheck",
    "rustfmt",
    "clippy",
    "clangformat",
    "clang-format",
    "copilot",
    "codeql",
    "stale",
    "labeler",
)


def find_matching_run(canonical, branch, art_candidates, headers):
    """
    Two-pass artifact-gated resolver:
      Pass 1 (strict):   queries ?status=success for latest successful CI run that
                         actually contains a non-expired matching Manager APK artifact.
      Pass 2 (fallback): only if zero full-success runs have a non-expired Manager APK
                         in the last 60 completed runs, picks the newest completed run
                         that still uploaded a non-expired matching Manager APK artifact.
    """
    art_cache = {}

    def get_manager_art(run_id):
        if run_id not in art_cache:
            aurl = f"https://api.github.com/repos/{canonical}/actions/runs/{run_id}/artifacts?per_page=100"
            arts = api_get(aurl, headers).get("artifacts", [])
            art_cache[run_id] = arts
        arts = art_cache[run_id]
        for want in art_candidates:
            m = next((a for a in arts if a["name"] == want and not a.get("expired")), None)
            if m:
                return m
        return None

    def scan_status(status_filter, mode_label):
        for page in (1, 2):
            url = (
                f"https://api.github.com/repos/{canonical}/actions/runs"
                f"?branch={branch}&status={status_filter}&per_page=30&page={page}"
            )
            batch = api_get(url, headers).get("workflow_runs", [])
            for run in batch:
                wf_name = (run.get("name") or "").lower()
                if any(sk in wf_name for sk in SKIP_WF_SUBSTRS):
                    continue
                m = get_manager_art(run["id"])
                if m:
                    return run, m, mode_label or f"fallback_{run.get('conclusion', 'completed')}"
            if len(batch) < 30:
                break
        return None

    # Pass 1: strictly status=success (GitHub API filters conclusion=success directly)
    hit = scan_status("success", "strict_success")
    if hit:
        return hit

    # Pass 2: fallback to completed run with valid non-expired Manager artifact
    hit = scan_status("completed", None)
    if hit:
        return hit

    raise RuntimeError(
        f"No non-expired CI Manager artifact {art_candidates} found on {canonical} ({branch})"
    )


def pick_apk(apks):
    def score(p):
        n = p.name.lower()
        s = 0
        if "spoofed" in n or "debug" in n or "unsigned" in n:
            s -= 100
        if any(bad in n for bad in ("armeabi", "x86", "riscv")):
            s -= 50
        if "arm64-v8a" in n or "arm64" in n:
            s += 30
        elif "universal" in n:
            s += 25
        if "release" in n:
            s += 15
        return (s, p.stat().st_size)

    return sorted(apks, key=score, reverse=True)[0]


def download_and_verify_apk(canonical, run_id, art_name, prefix, out_dir, work_dir):
    dl_url = f"https://nightly.link/{canonical}/actions/runs/{run_id}/{art_name}.zip"
    vdir = work_dir / prefix.lower()
    if vdir.exists():
        shutil.rmtree(vdir)
    ext_dir = vdir / "ext"
    ext_dir.mkdir(parents=True, exist_ok=True)
    zpath = vdir / "artifact.zip"

    print(f"  downloading manager APK: {dl_url}", flush=True)
    subprocess.run(
        ["curl", "-fL", "--retry", "4", "--retry-delay", "3", "--connect-timeout", "30", dl_url, "-o", str(zpath)],
        check=True,
    )
    subprocess.run(["unzip", "-oq", str(zpath), "-d", str(ext_dir)], check=True)

    apks = list(ext_dir.rglob("*.apk"))
    if not apks:
        for nz in list(ext_dir.rglob("*.zip")):
            sub = nz.with_suffix("")
            sub.mkdir(parents=True, exist_ok=True)
            subprocess.run(["unzip", "-oq", str(nz), "-d", str(sub)], check=True)
        apks = list(ext_dir.rglob("*.apk"))
    if not apks:
        raise RuntimeError(f"[{prefix}] No .apk inside {art_name}.zip from run {run_id}")

    apk = pick_apk(apks)
    fname = apk.name
    if not fname.lower().startswith(prefix.lower().replace("_", "-")) and not fname.lower().startswith(prefix.lower()):
        fname = f"{prefix}_{fname}"
    dst = out_dir / fname
    shutil.copy2(apk, dst)

    with zipfile.ZipFile(dst, "r") as zf:
        names = set(zf.namelist())
        assert "AndroidManifest.xml" in names, f"{dst.name}: missing AndroidManifest.xml"
        assert any(n.endswith(".dex") for n in names), f"{dst.name}: missing classes.dex"

    sha = hashlib.sha256(dst.read_bytes()).hexdigest()
    sz = dst.stat().st_size
    print(f"  [OK] {dst.name} ({sz:,} B, sha256={sha[:16]}...)", flush=True)
    return fname, sz, sha


def resolve_susfs_fork_if_aligned(canonical, matched_sha, fork_repo, fork_branch, headers):
    """
    For variants whose inline SUSFS hooks live on a tracked companion fork
    (e.g. pershoot/KernelSU-Next dev-susfs), use that fork HEAD ONLY when its
    merge-base with upstream equals the exact matched Manager CI head_sha.
    Otherwise build directly from upstream at matched_sha with use_susfs=False
    so kernel & manager never desync.
    """
    if not fork_repo or not fork_branch:
        return None
    try:
        fork_owner = fork_repo.split("/", 1)[0]
        cmp_url = (
            f"https://api.github.com/repos/{canonical}/compare/"
            f"{matched_sha}...{fork_owner}:{fork_repo.split('/', 1)[1]}:{fork_branch}"
        )
        cmp_data = api_get(cmp_url, headers)
        mb = (cmp_data.get("merge_base_commit") or {}).get("sha", "")
        behind = cmp_data.get("behind_by", -1)
        if mb == matched_sha and behind == 0:
            head_info = api_get(f"https://api.github.com/repos/{fork_repo}/commits/{fork_branch}", headers)
            fork_sha = head_info["sha"]
            print(
                f"  [SUSFS-FORK-ALIGNED] {fork_repo}@{fork_branch} ({fork_sha[:12]}) "
                f"sits cleanly on matched manager base {matched_sha[:12]}",
                flush=True,
            )
            return {
                "repo_url": f"https://github.com/{fork_repo}.git",
                "branch": fork_branch,
                "commit": fork_sha,
                "use_susfs": True,
            }
        print(
            f"  [SUSFS-FORK-DRIFT] {fork_repo}@{fork_branch} merge_base={mb[:12]} behind={behind} "
            f"!= {matched_sha[:12]}; pinning upstream directly (use_susfs=False)",
            flush=True,
        )
    except Exception as exc:
        print(f"  [SUSFS-FORK-WARN] Could not verify {fork_repo}: {exc}; pinning upstream directly", flush=True)
    return None


def main():
    ap = argparse.ArgumentParser(description="Artifact-gated CI resolver for all 6 Tarostream root variants")
    ap.add_argument("--dry-run", action="store_true", help="Resolve & print all 6 variants without downloading APKs")
    ap.add_argument("--download-dir", type=pathlib.Path, default=None, help="Directory to save matched Manager APKs")
    ap.add_argument("--out-json", type=pathlib.Path, default=None, help="Path to write root_lock.json")
    ap.add_argument("--github-output", type=pathlib.Path, default=None, help="Path to GITHUB_OUTPUT file")
    ap.add_argument("--step-summary", type=pathlib.Path, default=None, help="Path to GITHUB_STEP_SUMMARY file")
    args = ap.parse_args()

    headers = get_auth_headers()
    work_dir = pathlib.Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "root_resolver_work"
    if args.download_dir:
        args.download_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

    resolved = {}
    matrix_include = []
    manifest = []

    for v in VARIANTS:
        flv = v["flavor"]
        print(f"\n=== [{flv}] Resolving {v['repo']} ({v['branch']}) ===", flush=True)
        repo_info = api_get(f"https://api.github.com/repos/{v['repo']}", headers)
        canonical = repo_info["full_name"]

        run, art, mode = find_matching_run(canonical, v["branch"], v["artifact_candidates"], headers)
        matched_sha = run["head_sha"]
        run_id = run["id"]
        run_url = run["html_url"]
        dl_url = f"https://nightly.link/{canonical}/actions/runs/{run_id}/{art['name']}.zip"

        print(
            f"  canonical={canonical} mode={mode} run={run_id} conclusion={run.get('conclusion')} "
            f"sha={matched_sha[:12]} artifact={art['name']} ({art.get('size_in_bytes', 0):,} B)",
            flush=True,
        )

        checkout_repo_url = f"https://github.com/{canonical}.git"
        checkout_branch = v["branch"]
        checkout_commit = matched_sha
        use_susfs = v["use_susfs"]

        if v.get("susfs_fork_repo"):
            fork_res = resolve_susfs_fork_if_aligned(
                canonical, matched_sha, v["susfs_fork_repo"], v["susfs_fork_branch"], headers
            )
            if fork_res:
                checkout_repo_url = fork_res["repo_url"]
                checkout_branch = fork_res["branch"]
                checkout_commit = fork_res["commit"]
                use_susfs = fork_res["use_susfs"]
            else:
                use_susfs = False

        apk_fname = None
        apk_bytes = 0
        apk_sha256 = None
        if args.download_dir and not args.dry_run:
            apk_fname, apk_bytes, apk_sha256 = download_and_verify_apk(
                canonical, run_id, art["name"], v["apk_prefix"], args.download_dir, work_dir
            )

        entry = {
            "flavor": flv,
            "display_name": v["display_name"],
            "upstream_repo": canonical,
            "upstream_branch": v["branch"],
            "resolution_mode": mode,
            "ci_run_id": run_id,
            "ci_run_url": run_url,
            "ci_conclusion": run.get("conclusion"),
            "ci_created_at": run.get("created_at"),
            "manager_head_sha": matched_sha,
            "manager_artifact": art["name"],
            "manager_artifact_bytes": art.get("size_in_bytes", 0),
            "manager_nightly_url": dl_url,
            "manager_apk": apk_fname,
            "manager_apk_bytes": apk_bytes,
            "manager_apk_sha256": apk_sha256,
            "kernel_repo": checkout_repo_url,
            "kernel_branch": checkout_branch,
            "kernel_commit": checkout_commit,
            "dir_name": v["dir_name"],
            "use_susfs": use_susfs,
            "apply_susfs_patch": v["apply_susfs_patch"],
        }
        resolved[flv] = entry
        manifest.append(entry)

        if flv != "bakasu":
            matrix_include.append({
                "flavor": flv,
                "display_name": v["display_name"],
                "repo": checkout_repo_url,
                "branch": checkout_branch,
                "commit": checkout_commit,
                "dir_name": v["dir_name"],
                "use_susfs": use_susfs,
                "apply_susfs_patch": v["apply_susfs_patch"],
                "manager_run_id": str(run_id),
                "manager_head_sha": matched_sha,
                "manager_apk": apk_fname or "",
                "manager_apk_sha256": apk_sha256 or "",
            })

    assert len(resolved) == 6, f"Expected 6 resolved root variants, got {len(resolved)}"

    if args.download_dir and not args.dry_run:
        (args.download_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
        (args.download_dir / "SHA256SUMS.txt").write_text(
            "".join(f"{m['manager_apk_sha256']}  {m['manager_apk']}\n" for m in manifest)
        )

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps({"variants": resolved}, indent=2) + "\n")

    if args.github_output:
        bak = resolved["bakasu"]
        with open(args.github_output, "a", encoding="utf-8") as gf:
            gf.write(f"bakasu_repo={bak['kernel_repo']}\n")
            gf.write(f"bakasu_branch={bak['kernel_branch']}\n")
            gf.write(f"bakasu_sha={bak['kernel_commit']}\n")
            gf.write(f"bakasu_run_id={bak['ci_run_id']}\n")
            gf.write(f"bakasu_manager_apk={bak['manager_apk'] or ''}\n")
            gf.write(f"bakasu_manager_sha256={bak['manager_apk_sha256'] or ''}\n")
            gf.write(f"matrix_json={json.dumps({'include': matrix_include}, separators=(',', ':'))}\n")

    if args.step_summary:
        lines = [
            "## Artifact-Gated Root Resolution (All 6 Kernel Variants <-> Matching Manager APKs)\n",
            "| Flavor | Upstream Repo | Mode | CI Run | Kernel Commit | Manager APK | Size | SHA-256 |",
            "|---|---|---|---|---|---|---:|---|",
        ]
        for m in manifest:
            sz_str = f"{m['manager_apk_bytes']/1048576:.2f} MiB" if m["manager_apk_bytes"] else "-"
            sha_str = f"`{m['manager_apk_sha256'][:16]}`" if m["manager_apk_sha256"] else "-"
            apk_str = f"`{m['manager_apk']}`" if m["manager_apk"] else f"`{m['manager_artifact']}`"
            lines.append(
                f"| **{m['display_name']}** (`{m['flavor']}`) | `{m['upstream_repo']}` (`{m['upstream_branch']}`) | "
                f"`{m['resolution_mode']}` | [{m['ci_run_id']}]({m['ci_run_url']}) | "
                f"`{m['kernel_commit'][:12]}` | {apk_str} | {sz_str} | {sha_str} |"
            )
        with open(args.step_summary, "a", encoding="utf-8") as sf:
            sf.write("\n".join(lines) + "\n")

    print("\n=== ALL 6/6 ROOT VARIANTS ARTIFACT-GATED RESOLVED ===", flush=True)


if __name__ == "__main__":
    main()
