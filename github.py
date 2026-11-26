import json
import subprocess


def fetch_repos(username):
    out = subprocess.run(
        ["gh", "api", f"users/{username}/repos", "--paginate"],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh api failed: {out.stderr.strip()}")
    repos = json.loads(out.stdout)
    result = []
    for r in repos:
        if r.get("fork"):
            continue
        if r.get("owner", {}).get("login") != username:
            continue
        readme = ""
        try:
            ro = subprocess.run(
                ["gh", "api", f"repos/{username}/{r['name']}/readme",
                 "-H", "Accept: application/vnd.github.raw"],
                capture_output=True, text=True, timeout=30,
            )
            if ro.returncode == 0:
                readme = ro.stdout[:500].strip()
        except Exception:
            pass
        result.append({
            "name": r["name"],
            "description": r.get("description") or "",
            "topics": r.get("topics") or [],
            "language": r.get("language") or "",
            "url": r["html_url"],
            "readme_excerpt": readme,
        })
    return result
