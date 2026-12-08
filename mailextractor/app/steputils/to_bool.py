TRUE_LITERALS = {"true", "1", "yes", "on", "enable", "enabled"}
FALSE_LITERALS = {"false", "0", "no", "off", "disable", "disabled"}


def to_bool(raw_value, error_prefix):
  """Parses a string config value as a boolean; raises on unrecognised values."""
  if isinstance(raw_value, bool):
    return raw_value

  literal = str(raw_value).strip().lower()
  if literal in TRUE_LITERALS:
    return True
  if literal in FALSE_LITERALS:
    return False

  raise ValueError(
    f"{error_prefix} is not a valid boolean. Use one of "
    f"{sorted(TRUE_LITERALS | FALSE_LITERALS)}."
  )
