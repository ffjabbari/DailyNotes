#!/usr/bin/env python3
"""Build the DailyNotes page (web/) and upload it under docs2/dailynotes/ in the website's private area.
  python3 scripts/publish-web.py            build only
  python3 scripts/publish-web.py --push     build, upload (the api/ path is CloudFront's, not files), refresh the CDN cache
Settings from publish.env (git-ignored): AWS_PROFILE, DOCS_BUCKET, CLOUDFRONT_DISTRIBUTION_ID.
The website's sync-docs2.sh must exclude dailynotes/* so its --delete keeps this page.
"""

from __future__ import annotations

import os
import subprocess  # noqa: S404 (fixed argv: npm and the AWS CLI)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PREFIX = "docs2/dailynotes"


def run(cmd, **kw):
    if subprocess.run(cmd, check=False, **kw).returncode:  # noqa: S603
        raise SystemExit(f"failed: {' '.join(cmd[:4])} ...")


def main(argv):
    if not (WEB / "node_modules").exists():
        run(["npm", "install", "--no-audit", "--no-fund"], cwd=WEB)
    run(["npm", "run", "build"], cwd=WEB)
    if "--push" not in argv:
        print("Built web/dist. Nothing uploaded. Publish with: python3 scripts/publish-web.py --push")
        return 0
    env = dict(line.split("=", 1) for line in (ROOT / "publish.env").read_text().splitlines() if "=" in line and not line.startswith("#"))
    child = {k: v for k, v in os.environ.items() if k not in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")}
    p = ["--profile", env["AWS_PROFILE"].strip(), "--region", "us-east-1"]
    run(["aws", *p, "s3", "sync", str(WEB / "dist") + "/", f"s3://{env['DOCS_BUCKET'].strip()}/{PREFIX}/", "--delete", "--exclude", ".DS_Store",
         "--cache-control", "no-cache"], env=child)
    run(["aws", *p, "cloudfront", "create-invalidation", "--distribution-id", env["CLOUDFRONT_DISTRIBUTION_ID"].strip(), "--paths", f"/{PREFIX}/*",
         "--query", "Invalidation.Id", "--output", "text"], env=child)
    print(f"Published DailyNotes to /{PREFIX}/ (allow a few minutes).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
