#!/usr/bin/env python3
"""Give the API's function URL the second permission AWS now requires (lambda:InvokeFunction, only when invoked through the URL).

AWS requires both lambda:InvokeFunctionUrl and lambda:InvokeFunction for a public function URL. Terraform's AWS provider 5.x can add
only the first, so Terraform runs this after creating or replacing the function. Safe to run again.
  python3 scripts/grant-url-invoke.py dailynotes-api
The URL stays usable only through CloudFront: the function refuses requests without the origin secret header.
"""

from __future__ import annotations

import os
import sys

for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
    os.environ.pop(k, None)

import boto3  # noqa: E402

SID = "FunctionURLInvokeAllowPublicAccess"


def main(argv: list[str]) -> int:
    fn = argv[0] if argv else "dailynotes-api"
    lam = boto3.Session(profile_name=os.environ.get("AWS_PROFILE", "website-deploy"), region_name="us-east-1").client("lambda")
    try:
        lam.remove_permission(FunctionName=fn, StatementId=SID)
    except lam.exceptions.ResourceNotFoundException:
        pass
    lam.add_permission(FunctionName=fn, StatementId=SID, Action="lambda:InvokeFunction", Principal="*", InvokedViaFunctionUrl=True)
    print(f"{fn}: lambda:InvokeFunction allowed only through its function URL")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
