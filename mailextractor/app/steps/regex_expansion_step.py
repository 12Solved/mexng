import re

import mailextractor.app.steputils as stp
from mailextractor.app.app_logging import event_types

from .base_step import Step


class RegexExpansionStep(Step):

  """
  Stores each named regex group matched in 'source' as a ${name} variable.
  On no match every group is set to "". See docs/workflow.md.
  """

  type = "regex_expansion_step"
  category = "extraction"
  node_type = "default"
  args_in = {}
  args_out = {}
  config_schema = {
      "source": {
          "type": "string",
          "required": True,
          "label": "Source text",
          "placeholder": "e.g. ${attachment_name}, ${email_subject}",
          "description": "Text to match against, usually a ${variable} reference.",
      },
      "pattern": {
          "type": "string",
          "required": True,
          "label": "Pattern",
          "placeholder": "e.g. (?P<year>\\d{4})-(?P<month>\\d{2})-(?P<day>\\d{2})",
          "description": "Python regex with named groups (?P<name>...), each becoming ${name}. Matches anywhere; use ^/$ to anchor.",
      },
      "ignore_case": {
          "type": "string",
          "required": False,
          "label": "Ignore case",
          "default": "false",
          "options": ["false", "true"],
      },
  }

  def execute(self, context):
    email = context.get("email")
    source = self.config.get("source")
    # "" is allowed: it may be a resolved, legitimately empty ${variable}.
    if source is None:
      raise ValueError("RegexExpansionStep: 'source' is required.")
    raw_pattern = self.config.get("pattern")
    if not raw_pattern:
      raise ValueError("RegexExpansionStep: 'pattern' is required.")

    ignore_case = self.config.get("ignore_case") or "false"
    ignore_case = stp.to_bool(ignore_case, f"RegexExpansionStep: ignore_case {ignore_case!r}")
    flags = re.IGNORECASE if ignore_case else 0

    try:
      pattern = re.compile(raw_pattern, flags)
    except re.error as exc:
      raise ValueError(f"RegexExpansionStep: invalid pattern {raw_pattern!r}: {exc}") from exc

    if not pattern.groupindex:
      raise ValueError(f"RegexExpansionStep: pattern {raw_pattern!r} has no named groups (?P<name>...).")

    found = pattern.search(source)

    if found is None:
      values = dict.fromkeys(pattern.groupindex, "")
      message = f"Source {source!r} does not match pattern {raw_pattern!r}, groups set to empty"
      event_type = event_types.STEP_REGEX_NO_MATCH
    else:
      values = found.groupdict("")
      message = f"Expanded {source!r} -> {values!r}"
      event_type = event_types.STEP_REGEX_EXPANDED

    self.logger.info(
      message,
      extra={
          "event_type": event_type,
          "step": self.step_name,
          "email_id": getattr(email, "id", None),
          "workflow_id": context.get("workflow_id"),
          "run_id": context.get("run_id"),
      }
    )

    for name, value in values.items():
      context.set(name, value)
