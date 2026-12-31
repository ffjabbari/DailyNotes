# DailyNotes version 1a (work2): the notes table, the API Lambda (reached only through CloudFront behind the website sign-in), the
# outbox (table changes to suite events), the inbox (suite events to to-dos), the morning digest (a dailytask/1 task), and settings.
# Design: Docs/007-requirements.html and Docs/008-data-model.html. Nothing here bills while idle.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 5.0" }
    archive = { source = "hashicorp/archive", version = "~> 2.4" }
    random  = { source = "hashicorp/random", version = "~> 3.6" }
  }
  backend "s3" {}
}

provider "aws" {
  region  = "us-east-1"
  profile = var.aws_profile
  default_tags {
    tags = {
      "costaware:system" = "dailynotes"
      "managed-by"       = "terraform"
      "repo"             = "DailyNotes"
    }
  }
}

data "aws_caller_identity" "me" {}
data "aws_cloudwatch_event_bus" "suite" { name = var.suite_bus_name }

locals {
  account = data.aws_caller_identity.me.account_id
  models = [
    "arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0",
    "arn:aws:bedrock:us-east-1:${local.account}:inference-profile/us.amazon.nova-lite-v1:0",
    "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2:0",
  ]
  lambdas = {
    api      = { handler = "dailynotes.handlers.api_handler", timeout = 30, memory = 512 }
    outbox   = { handler = "dailynotes.handlers.outbox_handler", timeout = 30, memory = 256 }
    inbox    = { handler = "dailynotes.handlers.inbox_handler", timeout = 30, memory = 256 }
    digest   = { handler = "dailynotes.handlers.digest_handler", timeout = 30, memory = 256 }
    reminder = { handler = "dailynotes.handlers.reminder_handler", timeout = 30, memory = 256 }
  }
  reminder_arn = "arn:aws:lambda:us-east-1:${local.account}:function:dailynotes-reminder"
}

# ---------- Data ----------

resource "aws_dynamodb_table" "notes" {
  name             = "dailynotes"
  billing_mode     = "PAY_PER_REQUEST"
  hash_key         = "PK"
  range_key        = "SK"
  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"
  attribute {
    name = "PK"
    type = "S"
  }
  attribute {
    name = "SK"
    type = "S"
  }
  attribute {
    name = "gsi1pk"
    type = "S"
  }
  attribute {
    name = "gsi1sk"
    type = "S"
  }
  global_secondary_index {
    name            = "GSI1"
    hash_key        = "gsi1pk"
    range_key       = "gsi1sk"
    projection_type = "KEYS_ONLY"
  }
  ttl {
    attribute_name = "ttl"
    enabled        = true
  }
  point_in_time_recovery { enabled = true }
  deletion_protection_enabled = true
  tags                        = { "costaware:component" = "data" }
}

# ---------- Settings (Fred changes values in SSM; Terraform only creates them) ----------

resource "aws_ssm_parameter" "setting" {
  for_each = {
    "features/capture/enabled"   = "true"
    "features/ask/enabled"       = "true"
    "features/voice/engine"      = "browser"
    "agent/model"                = "us.amazon.nova-lite-v1:0"
    "agent/embed-model"          = "amazon.titan-embed-text-v2:0"
    "retention/deleted-days"     = "30"
    "features/import/enabled"    = "true"
    "features/reminders/enabled" = "true"
    "features/autolabel/enabled" = "true"
    "features/send/enabled"      = "true"
    "phone/reminders"            = "true"
    "phone/messages"             = "true"
    "phone/warnings"             = "true"
    "phone/briefings"            = "true"
  }
  name  = "/daily/dailynotes/${each.key}"
  type  = "String"
  value = each.value
  lifecycle { ignore_changes = [value] }
  tags = { "costaware:component" = "settings" }
}

resource "aws_ssm_parameter" "iu60" {
  name  = "/daily/suite/integrations/IU-60/enabled"
  type  = "String"
  value = "true"
  lifecycle { ignore_changes = [value] }
  tags = { "costaware:component" = "settings" }
}

resource "aws_ssm_parameter" "iu40" {
  name  = "/daily/suite/integrations/IU-40/enabled"
  type  = "String"
  value = "true"
  lifecycle { ignore_changes = [value] }
  tags = { "costaware:component" = "settings" }
}

# ---------- Code ----------

data "archive_file" "code" {
  type        = "zip"
  source_dir  = "${path.module}/../../src"
  output_path = "${path.module}/build/dailynotes.zip"
  excludes = ["dailynotes.egg-info/PKG-INFO", "dailynotes.egg-info/SOURCES.txt", "dailynotes.egg-info/dependency_links.txt",
    "dailynotes.egg-info/requires.txt", "dailynotes.egg-info/top_level.txt", "dailynotes/__pycache__/__init__.cpython-312.pyc",
    "dailynotes/__pycache__/agent.cpython-312.pyc", "dailynotes/__pycache__/aws.cpython-312.pyc", "dailynotes/__pycache__/handlers.cpython-312.pyc",
    "dailynotes/__pycache__/store.cpython-312.pyc", "dailynotes/__pycache__/keep.cpython-312.pyc",
  "dailynotes/__pycache__/reminders.cpython-312.pyc"]
}

resource "random_password" "origin" {
  length  = 40
  special = false
}

resource "aws_iam_role" "fn" {
  for_each = local.lambdas
  name     = "dailynotes-${each.key}"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "lambda.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
  tags = { "costaware:component" = each.key }
}

resource "aws_cloudwatch_log_group" "fn" {
  for_each          = local.lambdas
  name              = "/aws/lambda/dailynotes-${each.key}"
  retention_in_days = 14
  tags              = { "costaware:component" = each.key }
}

locals {
  logs = { for k, _ in local.lambdas : k => { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.fn[k].arn}:*" } }
  policies = {
    api = [
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"], Resource = aws_dynamodb_table.notes.arn },
      { Effect = "Allow", Action = ["bedrock:InvokeModel"], Resource = local.models },
      { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter/daily/dailynotes*" },
      { Effect = "Allow", Action = ["s3:GetObject"], Resource = "arn:aws:s3:::${var.results_bucket}/docs2/dailytasks/data/latest.json" },
      { Effect = "Allow", Action = ["ssm:PutParameter"], Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter/daily/dailynotes/phone/*" },
      { Effect = "Allow", Action = ["events:PutEvents"], Resource = data.aws_cloudwatch_event_bus.suite.arn },
    ]
    outbox = [
      { Effect = "Allow", Action = ["dynamodb:GetRecords", "dynamodb:GetShardIterator", "dynamodb:DescribeStream", "dynamodb:ListStreams"], Resource = "${aws_dynamodb_table.notes.arn}/stream/*" },
      { Effect = "Allow", Action = ["events:PutEvents"], Resource = data.aws_cloudwatch_event_bus.suite.arn },
      { Effect = "Allow", Action = ["scheduler:CreateSchedule", "scheduler:UpdateSchedule", "scheduler:DeleteSchedule"],
      Resource = "arn:aws:scheduler:us-east-1:${local.account}:schedule/${aws_scheduler_schedule_group.reminders.name}/*" },
      { Effect = "Allow", Action = ["iam:PassRole"], Resource = aws_iam_role.scheduler.arn },
    ]
    inbox = [
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"], Resource = aws_dynamodb_table.notes.arn },
      { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter/daily/suite/integrations*" },
      { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter/daily/dailynotes*" },
      { Effect = "Allow", Action = ["events:PutEvents"], Resource = data.aws_cloudwatch_event_bus.suite.arn },
    ]
    digest = [
      { Effect = "Allow", Action = ["dynamodb:Query"], Resource = aws_dynamodb_table.notes.arn },
    ]
    reminder = [
      { Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:DeleteItem"], Resource = aws_dynamodb_table.notes.arn },
      { Effect = "Allow", Action = ["ssm:GetParametersByPath"], Resource = "arn:aws:ssm:us-east-1:${local.account}:parameter/daily/dailynotes*" },
      { Effect = "Allow", Action = ["sns:Publish"], Resource = aws_sns_topic.reminders.arn },
      { Effect = "Allow", Action = ["events:PutEvents"], Resource = data.aws_cloudwatch_event_bus.suite.arn },
    ]
  }
}

resource "aws_iam_role_policy" "fn" {
  for_each = local.lambdas
  name     = "dailynotes-${each.key}"
  role     = aws_iam_role.fn[each.key].id
  policy   = jsonencode({ Version = "2012-10-17", Statement = concat(local.policies[each.key], [local.logs[each.key]]) })
}

resource "aws_lambda_function" "fn" {
  for_each         = local.lambdas
  function_name    = "dailynotes-${each.key}"
  role             = aws_iam_role.fn[each.key].arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = each.value.handler
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  environment {
    variables = merge(
      { TABLE_NAME = aws_dynamodb_table.notes.name, BUS_NAME = var.suite_bus_name, RESULTS_BUCKET = var.results_bucket },
      each.key == "outbox" ? { SCHEDULE_GROUP = aws_scheduler_schedule_group.reminders.name, REMINDER_ARN = local.reminder_arn,
      SCHEDULER_ROLE_ARN = aws_iam_role.scheduler.arn } : {},
      each.key == "reminder" ? { TOPIC_ARN = aws_sns_topic.reminders.arn } : {},
      each.key == "api" ? { ORIGIN_SECRET = random_password.origin.result } : {}
    )
  }
  depends_on = [aws_cloudwatch_log_group.fn]
  tags       = merge({ "costaware:component" = each.key }, each.key == "digest" ? module.dailytask.lambda_tags["digest"] : {})
}

# ---------- API: a function URL that only answers CloudFront (it checks the origin secret header) ----------

resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.fn["api"].function_name
  authorization_type = "NONE"
}

# AWS also requires lambda:InvokeFunction (only via the URL) for a public function URL; provider 5.x can't express it, so a script adds it.
resource "terraform_data" "url_invoke" {
  triggers_replace = [aws_lambda_function.fn["api"].arn, aws_lambda_function_url.api.url_id]
  provisioner "local-exec" {
    command     = "env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY AWS_PROFILE=${var.aws_profile} ../../.venv/bin/python ../../scripts/grant-url-invoke.py dailynotes-api"
    working_dir = path.module
  }
}

# ---------- Events out: the table's change stream to the outbox ----------

resource "aws_lambda_event_source_mapping" "outbox" {
  event_source_arn                   = aws_dynamodb_table.notes.stream_arn
  function_name                      = aws_lambda_function.fn["outbox"].arn
  starting_position                  = "LATEST"
  batch_size                         = 25
  maximum_batching_window_in_seconds = 1
  maximum_retry_attempts             = 3
  filter_criteria {
    filter { pattern = jsonencode({ dynamodb = { Keys = { SK = { S = [{ prefix = "NOTE#" }] } } } }) }
  }
}

# ---------- Events in: daily-task warnings become to-dos (IU-40) ----------

resource "aws_cloudwatch_event_rule" "inbox" {
  name           = "dailynotes-inbox"
  event_bus_name = var.suite_bus_name
  event_pattern  = jsonencode({ "detail-type" = ["dailytask.task.warn", "contact.message.received", "document.created", "calendar.event.created", "clientrequest.note.requested"] })
  tags           = { "costaware:component" = "inbox" }
}

resource "aws_cloudwatch_event_target" "inbox" {
  rule           = aws_cloudwatch_event_rule.inbox.name
  event_bus_name = var.suite_bus_name
  arn            = aws_lambda_function.fn["inbox"].arn
}

resource "aws_lambda_permission" "inbox" {
  statement_id  = "suite-bus"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fn["inbox"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.inbox.arn
}

# ---------- DailyTaskable: the morning digest on the Daily Tasks dashboard ----------

module "dailytask" {
  source          = "../modules/dailytaskable" # copy of the DailyTasks dailytaskable module, v1.0.1
  app             = "dailynotes"
  repo            = "DailyNotes"
  registry_bucket = var.registry_bucket
  tasks = {
    "digest" = {
      title       = "Today's to-dos"
      lambda_name = "dailynotes-digest"
      when        = { on = ["mac-login", "daily"] }
      timeout     = 30
      keep_days   = 90
    }
  }
}

# ---------- 1b reminders (FR-N14): one Scheduler schedule per note, kept in step by the outbox ----------
resource "aws_scheduler_schedule_group" "reminders" {
  name = "dailynotes"
  tags = { "costaware:component" = "reminder" }
}
resource "aws_iam_role" "scheduler" {
  name = "dailynotes-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "scheduler.amazonaws.com" }, Action = "sts:AssumeRole",
    Condition = { StringEquals = { "aws:SourceAccount" = local.account } } }]
  })
  tags = { "costaware:component" = "reminder" }
}
resource "aws_iam_role_policy" "scheduler" {
  name   = "invoke-reminder"
  role   = aws_iam_role.scheduler.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Action = "lambda:InvokeFunction", Resource = local.reminder_arn }] })
}
resource "aws_sns_topic" "reminders" {
  name = "dailynotes-reminders"
  tags = { "costaware:component" = "reminder" }
}
resource "aws_sns_topic_subscription" "fred" {
  topic_arn = aws_sns_topic.reminders.arn
  protocol  = "email"
  endpoint  = var.notify_email
}
# ---------- 1b sending (FR-N16): drafts for DailyCalendar and DailyDocuments wait in an archive until those apps are built ----------
resource "aws_cloudwatch_event_archive" "drafts" {
  name             = "daily-suite-drafts"
  event_source_arn = data.aws_cloudwatch_event_bus.suite.arn
  retention_days   = 90
  event_pattern    = jsonencode({ "detail-type" = ["note.meeting.detected", "note.promote.requested", "note.agenda.item.added"] })
}
