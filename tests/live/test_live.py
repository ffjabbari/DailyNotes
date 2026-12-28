"""Live tests against real AWS (work2): the real API Lambda, DynamoDB, Bedrock, the suite bus and the inbox.
Run: ORIGIN_SECRET=$(terraform -chdir=terraform/dailynotes output -raw origin_secret) .venv/bin/python -m pytest tests/live -m live -o addopts=""
Made-up notes only; everything they create is deleted afterwards (hard delete). Costs a fraction of a cent in Bedrock.
"""

from __future__ import annotations

import json
import os
import time
import uuid

import pytest

boto3 = pytest.importorskip("boto3")
pytestmark = pytest.mark.live
for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
    os.environ.pop(k, None)

TAG = f"livetest-{uuid.uuid4().hex[:6]}"


@pytest.fixture(scope="module")
def aws():
    s = boto3.Session(profile_name=os.environ.get("AWS_PROFILE", "website-deploy"), region_name="us-east-1")
    return s.client("lambda"), s.resource("dynamodb").Table("dailynotes"), s.client("events")


def api(lam, method, path, body=None, query=None, secret=None):
    ev = {"rawPath": f"/docs2/dailynotes/api{path}", "requestContext": {"http": {"method": method}},
          "headers": {"x-origin-secret": os.environ["ORIGIN_SECRET"] if secret is None else secret},
          "queryStringParameters": query or {}, "body": json.dumps(body) if body is not None else None, "isBase64Encoded": False}
    r = lam.invoke(FunctionName="dailynotes-api", Payload=json.dumps(ev).encode())
    out = json.loads(r["Payload"].read())
    return out["statusCode"], json.loads(out["body"])


@pytest.fixture(scope="module", autouse=True)
def cleanup(aws):
    yield
    _, table, _ = aws
    for item in table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq("USER#fred"))["Items"]:
        if TAG in json.dumps(item.get("labels", []), default=str) or TAG in str(item.get("title", "")) or TAG in str(item.get("body", "")):
            table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})


def test_wrong_or_missing_secret_is_refused(aws):
    lam, _, _ = aws
    assert api(lam, "GET", "/notes", secret="wrong")[0] == 403


def test_note_crud_on_the_real_table(aws):
    lam, _, _ = aws
    s, n = api(lam, "POST", "/notes", {"title": f"Moodle {TAG}", "body": "decided: 40 GB disk for the Moodle server", "labels": [TAG]})
    assert s == 201 and n["version"] == 1 and "emb" not in n
    s, n2 = api(lam, "PUT", f"/notes/{n['id']}", {"pinned": True})
    assert s == 200 and n2["pinned"] and n2["version"] == 2
    s, listed = api(lam, "GET", "/notes", query={"label": TAG})
    assert [x["id"] for x in listed] == [n["id"]]


def test_capture_with_the_real_model_files_a_todo(aws):
    lam, _, _ = aws
    s, out = api(lam, "POST", "/capture", {"text": f"call the bank about the {TAG} form by Friday", "voice": True})
    assert s == 201, out
    note = out["note"]
    assert note["items"] and note["items"][0]["due"] and note["items"][0]["source"] == "voice", note
    assert out["reply"]
    api(lam, "PUT", f"/notes/{note['id']}", {"labels": [*note["labels"], TAG]})


def test_search_and_ask_with_real_embeddings_and_model(aws):
    lam, _, _ = aws
    time.sleep(1)
    s, found = api(lam, "GET", "/search", query={"q": "Moodle disk size"})
    assert s == 200 and any(TAG in x.get("title", "") for x in found[:5])
    s, a = api(lam, "POST", "/ask", {"question": "How big a disk did I decide on for the Moodle server?"})
    assert s == 200 and "40" in a["answer"] and a["sources"], a


def test_a_warning_on_the_suite_bus_becomes_one_todo(aws):
    lam, table, events = aws
    eid = f"evt-{TAG}"
    detail = {"spec": "daily-event/1", "id": eid, "type": "dailytask.task.warn", "source": "dailytasks",
              "data": {"app": "costaware", "task": "aws-costs", "title": f"AWS costs {TAG}", "summary": "work2 at 85% of budget (test)"}}
    for _ in range(2):  # delivered twice on purpose
        events.put_events(Entries=[{"EventBusName": "daily-suite", "Source": "dailytasks", "DetailType": "dailytask.task.warn", "Detail": json.dumps(detail)}])
    hits = []
    for _ in range(20):
        time.sleep(3)
        hits = [i for i in table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq("USER#fred"))["Items"] if TAG in str(i.get("title", ""))
                and str(i.get("source")) == "task"]
        if hits:
            break
    time.sleep(6)
    hits = [i for i in table.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("PK").eq("USER#fred"))["Items"] if TAG in str(i.get("title", ""))
            and str(i.get("source")) == "task"]
    assert len(hits) == 1, hits
    table.delete_item(Key={"PK": f"INBOX#{eid}", "SK": "META"})


def test_digest_answers_dailytask_events(aws):
    lam, _, _ = aws
    r = lam.invoke(FunctionName="dailynotes-digest", Payload=json.dumps({"standard": "dailytask/1", "run_id": "live", "app": "dailynotes", "task": "digest",
                                                                         "trigger": "on-demand", "deadline": "2099-01-01T00:00:00Z", "input": {}}).encode())
    out = json.loads(r["Payload"].read())
    assert out["standard"] == "dailytask/1" and out["status"] in ("ok", "warn") and out["widget"] == "table", out
