"""AWS adapters: the DynamoDB table, Bedrock (model and embeddings), settings from SSM, and the event bus."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

_settings: dict[str, dict[str, Any]] = {}

DEFAULTS = {
    "features/capture/enabled": "true",
    "features/ask/enabled": "true",
    "features/voice/engine": "browser",
    "agent/model": "us.amazon.nova-lite-v1:0",
    "agent/embed-model": "amazon.titan-embed-text-v2:0",
    "retention/deleted-days": "30",
    "features/import/enabled": "true",
    "features/reminders/enabled": "true",
    "features/autolabel/enabled": "true",
    "features/send/enabled": "true",
    "phone/reminders": "true",
    "phone/messages": "true",
    "phone/warnings": "true",
    "phone/briefings": "true",
}


def settings(ssm=None, prefix: str = "/daily/dailynotes/", ttl: float = 60.0) -> dict[str, str]:
    """SSM parameters under the prefix, cached for a minute, over the defaults (Docs/007 settings)."""
    cached = _settings.get(prefix)
    if cached and time.monotonic() - cached["at"] < ttl:
        return cached["values"]
    values = dict(DEFAULTS) if prefix == "/daily/dailynotes/" else {}
    try:
        import boto3

        ssm = ssm or boto3.client("ssm")
        token = None
        while True:
            r = ssm.get_parameters_by_path(Path=prefix, Recursive=True, **({"NextToken": token} if token else {}))
            for p in r["Parameters"]:
                values[p["Name"][len(prefix):]] = p["Value"]
            token = r.get("NextToken")
            if not token:
                break
    except Exception:  # noqa: BLE001, S110 - settings unreachable: run on the defaults rather than fail
        pass
    _settings[prefix] = {"at": time.monotonic(), "values": values}
    return values


def on(s: dict, key: str) -> bool:
    return str(s.get(key, "")).lower() == "true"


class DynamoTable:
    def __init__(self, name: str, client=None):
        import boto3

        self.t = (client or boto3.resource("dynamodb")).Table(name)

    def put(self, item: dict, if_absent: bool = False) -> bool:
        from botocore.exceptions import ClientError

        kw = {"ConditionExpression": "attribute_not_exists(PK)"} if if_absent else {}
        try:
            self.t.put_item(Item={k: v for k, v in item.items() if v is not None}, **kw)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get(self, pk: str, sk: str) -> dict | None:
        item = self.t.get_item(Key={"PK": pk, "SK": sk}).get("Item")
        return _plain(item) if item else None

    def delete(self, pk: str, sk: str) -> None:
        self.t.delete_item(Key={"PK": pk, "SK": sk})

    def query(self, pk: str, sk_prefix: str = "") -> list[dict]:
        from boto3.dynamodb.conditions import Key

        cond = Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix) if sk_prefix else Key("PK").eq(pk)
        out, start = [], None
        while True:
            r = self.t.query(KeyConditionExpression=cond, **({"ExclusiveStartKey": start} if start else {}))
            out += [_plain(i) for i in r["Items"]]
            start = r.get("LastEvaluatedKey")
            if not start:
                return out


def _plain(item: dict) -> dict:
    """DynamoDB returns Decimal for numbers and Binary for bytes; the app uses int and bytes."""
    from decimal import Decimal

    def conv(v):
        if isinstance(v, Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
        if isinstance(v, list):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if hasattr(v, "value") and isinstance(v.value, bytes):
            return v.value
        return v

    return {k: conv(v) for k, v in item.items()}


def bedrock_model(model_id: str, client=None, max_tokens: int = 700):
    import boto3

    c = client or boto3.client("bedrock-runtime")

    def call(prompt: str) -> str:
        r = c.converse(modelId=model_id, messages=[{"role": "user", "content": [{"text": prompt}]}],
                       inferenceConfig={"maxTokens": max_tokens, "temperature": 0.2})
        return r["output"]["message"]["content"][0]["text"]

    return call


def bedrock_embed(model_id: str, client=None):
    import boto3

    from dailynotes.agent import pack

    c = client or boto3.client("bedrock-runtime")

    def embed(text: str) -> bytes:
        r = c.invoke_model(modelId=model_id, body=json.dumps({"inputText": (text or " ")[:8000], "dimensions": 512, "normalize": True}))
        return pack(json.loads(r["body"].read())["embedding"])

    return embed


def latest_run(client=None) -> dict | None:
    """This morning's Daily Tasks run (the file the DailyTask runner writes in the private area)."""
    import boto3

    try:
        c = client or boto3.client("s3")
        return json.loads(c.get_object(Bucket=os.environ["RESULTS_BUCKET"], Key="docs2/dailytasks/data/latest.json")["Body"].read())
    except Exception:  # noqa: BLE001 - no run yet, or not readable: the summary shows no AWS line
        return None


def put_events(entries: list[dict], bus: str | None = None, client=None) -> None:
    import boto3

    bus = bus or os.environ["BUS_NAME"]
    c = client or boto3.client("events")
    for i in range(0, len(entries), 10):
        r = c.put_events(Entries=[{"EventBusName": bus, "Source": "dailynotes", "DetailType": e["type"], "Detail": json.dumps(e)} for e in entries[i:i + 10]])
        if r.get("FailedEntryCount"):
            raise RuntimeError(f"the bus refused {r['FailedEntryCount']} event(s); the stream batch will be retried")
def put_setting(key: str, value: str, ssm=None) -> None:
    """Only the phone switches can be written from the page (IAM allows /daily/dailynotes/phone/* only)."""
    import boto3
    if not re.fullmatch(r"phone/[a-z]+", key) or value not in ("true", "false"):
        raise ValueError("only phone switches can be changed here")
    (ssm or boto3.client("ssm")).put_parameter(Name=f"/daily/dailynotes/{key}", Value=value, Type="String", Overwrite=True)
    _settings.pop("/daily/dailynotes/", None)  # this container sees the change at once
