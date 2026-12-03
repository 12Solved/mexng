"""Dry-run a single step or a whole workflow against an .eml file and show
how the context changes after each step, for checking behaviour by hand.

Always runs with @dry_run on and never touches the database.

Step config is given as key=value pairs after --step. Every config value is a
string (lists like 'passwords' are JSON strings), so no JSON is needed.

  python scripts/trace_run.py --eml example-data/emails/invoice_report.eml \
      --step match_subject_step pattern=invoice

  python scripts/trace_run.py --eml example-data/emails/nested_encrypted_zip.eml \
      --step extract_archive_step --attachment some/archive.zip \
      passwords='["outer2026", "inner2026"]' max_depth=2

  python scripts/trace_run.py --eml example-data/emails/priority_ticket.eml \
      --wfl example-data/workflows/set_variable_examples.json --ctx region=us
"""
import argparse
import functools
import hashlib
import json
import logging
import os
import shutil
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mailextractor.app.poller.mail_parser import parse_message  
from mailextractor.app.steps.base_step import Step  
from mailextractor.app.steps.STEP_REGISTRY import STEP_REGISTRY  
from mailextractor.app.steputils import ExtractedAttachment  
from mailextractor.app.workflow import Workflow  


class FakeEmail(SimpleNamespace):
  """Stands in for models.Email: every parsed .eml field as an attribute."""


def load_email(path):
  with open(path, "rb") as f:
    parsed = parse_message(f.read())
  attachments = [ExtractedAttachment(att["filename"], att["content"]) for att in parsed["attachments"]]
  return FakeEmail(**{**parsed, "id": None, "attachments": attachments})


def attachment_context(path):
  """Context keys foreach would set for this attachment as 'current'."""
  with open(path, "rb") as f:
    attachment = ExtractedAttachment(os.path.basename(path), f.read())
  name, ext = os.path.splitext(attachment.filename)
  return {
    "current": attachment,
    "attachment_name": name,
    "ext": ext,
    "content_type": attachment.content_type,
    "attachment_size": attachment.size,
  }


@functools.cache
def content_digest(content):
  # Cached: every snapshot re-describes all attachments in context
  return hashlib.sha1(content).hexdigest()[:8]


def describe(value):
  """Readable stand-in for values that would otherwise dump raw bytes."""
  if isinstance(value, FakeEmail):
    return f"<Email subject={value.subject!r} attachments={[a.filename for a in value.attachments]}>"
  if isinstance(value, ExtractedAttachment):
    # Hash so a same-name, same-size swap still shows as a change
    return f"<Attachment {value.filename!r} {value.size} bytes sha1:{content_digest(value.content)}>"
  if isinstance(value, list):
    return f"[{', '.join(describe(v) for v in value)}]"
  return repr(value)


def snapshot(data):
  # Descriptions, not objects: a shallow copy would hide in-place list changes
  return {key: describe(value) for key, value in data.items()}


def print_context(title, data):
  print(f"\n=== {title} ===")
  for key, text in sorted(snapshot(data).items()):
    print(f"  {key}: {text}")


class StepTracer:
  """Prints each step as it runs and what it changed in the context.

  Patches Step.run (every step, including ones inside a foreach, goes
  through it) and Workflow.run_with_context (foreach calls it once per
  item), so it sees nested steps without changes to the app code.
  """

  def __init__(self):
    self.path = []        # numbers of the steps currently running, outermost first
    self.counters = [0]   # step counter for each workflow level
    self.context = None   # the top-level context, kept for printing after a crash

  @property
  def indent(self):
    # One level per running step and one per foreach item being processed
    return len(self.path) + len(self.counters) - 1

  def print(self, text):
    print("    " * self.indent + text)

  def print_diff(self, before, after):
    lines = []
    for key in sorted(after.keys() - before.keys()):
      lines.append(f"+ {key}: {after[key]}")
    for key in sorted(after.keys() & before.keys()):
      if before[key] != after[key]:
        lines.append(f"~ {key}: {before[key]} -> {after[key]}")
    for line in lines or ["(no change)"]:
      self.print(line)

  def install(self):
    original_step_run = Step.run
    original_run_with_context = Workflow.run_with_context

    def traced_step_run(step, context):
      self.counters[-1] += 1
      self.print(f"[{'.'.join(map(str, self.path + [self.counters[-1]]))}] {step.type}")
      self.path.append(self.counters[-1])
      before = snapshot(context.data)
      try:
        original_step_run(step, context)
      except Exception as exc:
        self.print_diff(before, snapshot(context.data))
        # The step's own "crashed" log line above carries the message
        self.print(f"! crashed: {type(exc).__name__}")
        raise
      else:
        self.print_diff(before, snapshot(context.data))
      finally:
        self.path.pop()

    def traced_run_with_context(workflow, context):
      if not self.path:
        # Top level, called by Workflow.run after it filled in the defaults
        self.context = context
        print_context("Context before", context.data)
        print("\n=== Steps ===")
        return original_run_with_context(workflow, context)

      # Called from inside a step: one foreach iteration
      self.print(f"item {describe(context.get('current'))}")
      self.counters.append(0)
      try:
        return original_run_with_context(workflow, context)
      finally:
        self.counters.pop()

    Step.run = traced_step_run
    Workflow.run_with_context = traced_run_with_context


class IndentFormatter(logging.Formatter):
  """Indents log lines to the depth of the step that wrote them."""

  def __init__(self, tracer):
    super().__init__("[%(levelname)s] %(name)s: %(message)s")
    self.tracer = tracer

  def format(self, record):
    return "    " * self.tracer.indent + super().format(record)


def step_types(steps):
  """Every step type in a workflow's steps, including nested ones."""
  for step in steps:
    yield step.get("type")
    yield from step_types(step.get("steps", []))


def parse_pairs(pairs, parser, what):
  """['a=1', 'b=x=y'] -> {'a': '1', 'b': 'x=y'}; values stay strings."""
  result = {}
  for pair in pairs:
    key, sep, value = pair.partition("=")
    if not sep or not key:
      parser.error(f"{what} must be key=value, got {pair!r}")
    result[key] = value
  return result


def main():
  # Redirected stdout on Windows uses the locale code page; avoid mid-run UnicodeEncodeError
  sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

  parser = argparse.ArgumentParser(description="Dry-run a step or workflow against an .eml file.")
  parser.add_argument("--eml", required=True, help="Path to the .eml file used as the email")
  target = parser.add_mutually_exclusive_group(required=True)
  target.add_argument("--step", help="Step type, e.g. match_subject_step")
  target.add_argument("--wfl", help="Path to a workflow JSON file")
  parser.add_argument("config", nargs="*", metavar="key=value", help="Step config (--step only)")
  parser.add_argument("--ctx", action="append", default=[], metavar="key=value",
                      help="Extra context key, repeatable")
  parser.add_argument("--attachment", help="File to put in context as 'current', like foreach does (--step only)")
  args = parser.parse_args()

  if args.wfl and (args.config or args.attachment):
    parser.error("key=value config and --attachment only apply to --step")

  if args.step:
    workflow_json = {"steps": [{"type": args.step, "config": parse_pairs(args.config, parser, "config")}]}
  else:
    # export_workflows.py writes UTF-8; don't rely on the locale default
    with open(args.wfl, encoding="utf-8") as f:
      workflow_json = json.load(f)

  types = list(step_types(workflow_json.get("steps", [])))
  unknown = sorted({t for t in types if t not in STEP_REGISTRY}, key=str)
  if unknown:
    sys.exit(f"Unknown step type(s): {', '.join(map(str, unknown))}\nKnown: {', '.join(sorted(STEP_REGISTRY))}")

  # Container steps (foreach) need nested 'steps', which key=value can't express
  if args.step and STEP_REGISTRY[args.step].node_type == "container":
    parser.error(f"{args.step} needs nested steps; put it in a workflow JSON and use --wfl")

  run_options = parse_pairs(args.ctx, parser, "--ctx")
  # String values make '@stop=false' truthy; email keys come from --eml
  reserved = [k for k in run_options if k == "email" or k.startswith(("@", "email_"))]
  if reserved:
    parser.error(f"--ctx can't set {', '.join(reserved)} (engine flags and email fields come from the run/--eml)")

  tracer = StepTracer()
  tracer.install()

  # stdout, not stderr, so step logs stay in order with the printed sections
  handler = logging.StreamHandler(sys.stdout)
  handler.setFormatter(IndentFormatter(tracer))
  logging.basicConfig(level=logging.INFO, handlers=[handler])

  # Without 7z the step returns [], easy to mistake for an empty archive
  if "extract_archive_step" in types and shutil.which("7z") is None:
    print("WARNING: '7z' is not on PATH; extract_archive_step will extract nothing.")

  email = load_email(args.eml)

  if args.attachment:
    run_options.update(attachment_context(args.attachment))
  run_options["@dry_run"] = True

  # Via the engine so ${var} resolution and default context match a real run
  workflow = Workflow(workflow_json)

  crashed = False
  try:
    workflow.run(email, run_options)
  except Exception:
    # Workflow.run already logged the traceback; don't print it twice
    if tracer.context is None:
      raise
    crashed = True

  print_context("Context after", tracer.context.data)
  print(f"\nStopped: {bool(tracer.context.get('@stop'))}")
  if crashed:
    print("Crashed: see the traceback above")
    sys.exit(1)


if __name__ == "__main__":
  main()
