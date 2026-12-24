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


def find_matching_runs(canonical, branch, art_candidates, headers, max_hits=6):
    """
    Two-pass artifact-gated resolver returning up to max_hits candidate
    (run, art, mode) tuples in newest-first order so transient/broken artifact
    downloads on a single run can safely fall back to the next matched run
    while preserving 100% kernel<->manager head_sha parity.
      Pass 1 (strict):   queries ?status=success for latest successful CI runs
                         containing a non-expired matching Manager APK artifact.
      Pass 2 (fallback): only if zero full-success runs have a non-expired Manager
                         APK in the last 60 completed runs, picks newest completed
                         runs with a non-expired matching Manager APK artifact.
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
        hits = []
        seen_runs = set()
        for page in (1, 2):
            url = (
                f"https://api.github.com/repos/{canonical}/actions/runs"
                f"?branch={branch}&status={status_filter}&per_page=30&page={page}"
            )
            batch = api_get(url, headers).get("workflow_runs", [])
            for run in batch:
                rid = run["id"]
                if rid in seen_runs:
                    continue
                seen_runs.add(rid)
                wf_name = (run.get("name") or "").lower()
                if any(sk in wf_name for sk in SKIP_WF_SUBSTRS):
                    continue
                m = get_manager_art(rid)
                if m:
                    hits.append((run, m, mode_label or f"fallback_{run.get('conclusion', 'completed')}"))
                    if len(hits) >= max_hits:
                        return hits
            if len(batch) < 30:
                break
        return hits

    hits = scan_status("success", "strict_success")
    if hits:
        return hits

    hits = scan_status("completed", None)
    if hits:
        return hits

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


def _download_artifact_zip(canonical, run_id, art, zpath, headers):
    """
    Download GitHub Actions artifact zip resiliently:
      1. Direct GitHub REST API `archive_download_url` (resolving 302 Location
         with Bearer token first, then streaming presigned Azure Blob URL without
         auth header) — bypasses nightly.link outages completely whenever the
         token is authorized.
      2. Hardened `nightly.link` fallback with exponential backoff & `--retry-all-errors`.
    """
    auth_hdr = headers.get("Authorization")
    api_url = art.get("archive_download_url") or (
        f"https://api.github.com/repos/{canonical}/actions/artifacts/{art['id']}/zip"
    )

    if auth_hdr:
        try:
            r_hdr = subprocess.run(
                [
                    "curl", "-sSI", "--connect-timeout", "20", "--max-time", "30",
                    "-H", auth_hdr,
                    "-H", "Accept: application/vnd.github+json",
                    api_url,
                ],
                capture_output=True, text=True, check=False,
            )
            loc = None
            status_line = (r_hdr.stdout.splitlines() or [""])[0]
            for ln in r_hdr.stdout.splitlines():
                if ln.lower().startswith("location:"):
                    loc = ln.split(":", 1)[1].strip()
                    break
            if loc:
                print(f"  downloading manager APK via GitHub API artifact {art['id']} (redirected blob)", flush=True)
                r_dl = subprocess.run(
                    [
                        "curl", "-fSL", "--retry", "5", "--retry-delay", "3",
                        "--retry-all-errors", "--connect-timeout", "30",
                        loc, "-o", str(zpath),
                    ],
                    capture_output=True, text=True, check=False,
                )
                if r_dl.returncode == 0 and zpath.is_file() and zipfile.is_zipfile(zpath):
                    return api_url
                print(f"  [WARN] GitHub API blob fetch failed rc={r_dl.returncode}: {r_dl.stderr.strip()[-160:]}", flush=True)
            else:
                print(f"  [INFO] GitHub API artifact {art['id']} non-redirect ({status_line.strip()}); trying nightly.link", flush=True)
        except Exception as exc:
            print(f"  [WARN] GitHub API artifact fetch exception: {exc}; trying nightly.link", flush=True)

    dl_url = f"https://nightly.link/{canonical}/actions/runs/{run_id}/{art['name']}.zip"
    for attempt in range(1, 5):
        zpath.unlink(missing_ok=True)
        print(f"  downloading manager APK (nightly.link attempt {attempt}/4): {dl_url}", flush=True)
        r = subprocess.run(
            [
                "curl", "-fSL", "--retry", "3", "--retry-delay", "4",
                "--retry-all-errors", "--connect-timeout", "30", "--max-time", "180",
                dl_url, "-o", str(zpath),
            ],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0 and zpath.is_file() and zipfile.is_zipfile(zpath):
            return dl_url
        print(f"  [WARN] nightly.link attempt {attempt} failed rc={r.returncode}: {r.stderr.strip()[-160:]}", flush=True)
        if attempt < 4:
            time.sleep(attempt * 5)

    raise RuntimeError(f"Both GitHub API and nightly.link failed for {canonical} run={run_id} art={art['name']}")


def download_and_verify_apk(canonical, run_id, art, prefix, out_dir, work_dir, headers):
    art_name = art["name"]
    vdir = work_dir / prefix.lower()
    if vdir.exists():
        shutil.rmtree(vdir)
    ext_dir = vdir / "ext"
    ext_dir.mkdir(parents=True, exist_ok=True)
    zpath = vdir / "artifact.zip"

    _download_artifact_zip(canonical, run_id, art, zpath, headers)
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



SUSFS_PATCH_REV = "d76cbfa9b467183868bccb0dc7e202e6eefb4327"


def susfs_patch(work_dir):
    """Resolve the same pinned patch that the kernel integration step uses."""
    source = work_dir / "susfs-preflight"
    source.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True, timeout=30)
    subprocess.run([
        "git", "-C", str(source), "fetch", "--depth=1",
        "https://gitlab.com/simonpunk/susfs4ksu.git", SUSFS_PATCH_REV,
    ], check=True, timeout=120)
    subprocess.run(["git", "-C", str(source), "checkout", "-q", "--detach", "FETCH_HEAD"],
                   check=True, timeout=30)
    patch = source / "kernel_patches/KernelSU/10_enable_susfs_for_ksu.patch"
    if not patch.is_file():
        raise RuntimeError(f"Pinned SUSFS patch missing: {patch}")
    return patch


def kernel_susfs_compatible(canonical, sha, patch, work_dir):
    """Reject mismatched source/patch pairs before selecting their manager APK."""
    source = work_dir / "kernelsu-preflight"
    if source.exists():
        shutil.rmtree(source)
    source.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(source)], check=True, timeout=30)
    subprocess.run([
        "git", "-C", str(source), "fetch", "--depth=1",
        f"https://github.com/{canonical}.git", sha,
    ], check=True, timeout=120)
    subprocess.run(["git", "-C", str(source), "checkout", "-q", "--detach", "FETCH_HEAD"],
                   check=True, timeout=30)
    result = subprocess.run(["patch", "--dry-run", "--batch", "--forward", "-p1", "-i", str(patch)],
                            cwd=source, text=True, capture_output=True, timeout=60)
    if result.returncode:
        print(f"  [SUSFS-INCOMPATIBLE] {sha[:12]}: {result.stdout[-1200:]}", flush=True)
        return False
    return True


def matrix_entry(entry):
    return {
        "flavor": entry["flavor"],
        "display_name": entry["display_name"],
        "repo": entry["kernel_repo"],
        "branch": entry["kernel_branch"],
        "commit": entry["kernel_commit"],
        "dir_name": entry["dir_name"],
        "use_susfs": entry["use_susfs"],
        "apply_susfs_patch": entry["apply_susfs_patch"],
        "manager_run_id": str(entry["ci_run_id"]),
        "manager_head_sha": entry["manager_head_sha"],
        "manager_apk": entry["manager_apk"] or "",
        "manager_apk_sha256": entry["manager_apk_sha256"] or "",
    }


def load_lock(lock_dir):
    """Resolved variants of an earlier run; every manager APK must still have its recorded SHA-256."""
    resolved = json.loads((lock_dir / "root_lock.json").read_text())["variants"]
    for entry in resolved.values():
        digest = hashlib.sha256((lock_dir / entry["manager_apk"]).read_bytes()).hexdigest()
        if digest != entry["manager_apk_sha256"]:
            raise RuntimeError(f"[{entry['flavor']}] {entry['manager_apk']} does not match the lock")
        entry["resolution_mode"] = "last_good_lock"
    return resolved


def write_outputs(args, resolved):
    manifest = list(resolved.values())
    matrix_include = [matrix_entry(entry) for entry in manifest if entry["flavor"] != "bakasu"]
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


def main():
    ap = argparse.ArgumentParser(description="Artifact-gated CI resolver for all 6 Tarostream root variants")
    ap.add_argument("--dry-run", action="store_true", help="Resolve & print all 6 variants without downloading APKs")
    ap.add_argument("--download-dir", type=pathlib.Path, default=None, help="Directory to save matched Manager APKs")
    ap.add_argument("--out-json", type=pathlib.Path, default=None, help="Path to write root_lock.json")
    ap.add_argument("--github-output", type=pathlib.Path, default=None, help="Path to GITHUB_OUTPUT file")
    ap.add_argument("--step-summary", type=pathlib.Path, default=None, help="Path to GITHUB_STEP_SUMMARY file")
    ap.add_argument("--from-lock", type=pathlib.Path, default=None, help="Reuse the managers artifact of an earlier run (offline)")
    args = ap.parse_args()

    if args.from_lock:
        write_outputs(args, load_lock(args.from_lock))
        print(f"\n=== 6/6 ROOT VARIANTS TAKEN FROM LOCK {args.from_lock} ===", flush=True)
        return

    headers = get_auth_headers()
    work_dir = pathlib.Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "root_resolver_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    if args.download_dir:
        args.download_dir.mkdir(parents=True, exist_ok=True)
    pinned_susfs = None
    compatibility = {}

    resolved = {}

    for v in VARIANTS:
        flv = v["flavor"]
        print(f"\n=== [{flv}] Resolving {v['repo']} ({v['branch']}) ===", flush=True)
        repo_info = api_get(f"https://api.github.com/repos/{v['repo']}", headers)
        canonical = repo_info["full_name"]

        candidates = find_matching_runs(canonical, v["branch"], v["artifact_candidates"], headers)
        chosen = None
        apk_fname = None
        apk_bytes = 0
        apk_sha256 = None
        last_dl_err = None

        for idx, (cand_run, cand_art, cand_mode) in enumerate(candidates, 1):
            cand_sha = cand_run["head_sha"]
            cand_rid = cand_run["id"]
            print(
                f"  [candidate {idx}/{len(candidates)}] canonical={canonical} mode={cand_mode} run={cand_rid} "
                f"conclusion={cand_run.get('conclusion')} sha={cand_sha[:12]} artifact={cand_art['name']} "
                f"({cand_art.get('size_in_bytes', 0):,} B)",
                flush=True,
            )
            if v["apply_susfs_patch"]:
                if pinned_susfs is None:
                    pinned_susfs = susfs_patch(work_dir)
                if cand_sha not in compatibility:
                    compatibility[cand_sha] = kernel_susfs_compatible(
                        canonical, cand_sha, pinned_susfs, work_dir
                    )
                if not compatibility[cand_sha]:
                    last_dl_err = f"SUSFS patch incompatible with {cand_sha}"
                    continue
            if args.download_dir and not args.dry_run:
                try:
                    apk_fname, apk_bytes, apk_sha256 = download_and_verify_apk(
                        canonical, cand_rid, cand_art, v["apk_prefix"], args.download_dir, work_dir, headers
                    )
                    chosen = (cand_run, cand_art, cand_mode)
                    break
                except Exception as exc:
                    last_dl_err = exc
                    print(f"  [FALLBACK-RUN] run={cand_rid} download failed ({exc}); trying older matched run...", flush=True)
            else:
                chosen = (cand_run, cand_art, cand_mode)
                break

        if chosen is None:
            raise RuntimeError(f"[{flv}] All {len(candidates)} matched CI candidates failed compatibility or APK download: {last_dl_err}")

        run, art, mode = chosen
        matched_sha = run["head_sha"]
        run_id = run["id"]
        run_url = run["html_url"]
        dl_url = f"https://nightly.link/{canonical}/actions/runs/{run_id}/{art['name']}.zip"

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

    write_outputs(args, resolved)
    print("\n=== ALL 6/6 ROOT VARIANTS ARTIFACT-GATED RESOLVED ===", flush=True)


if __name__ == "__main__":
    main()
