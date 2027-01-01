from simpleeval import EvalWithCompoundTypes, InvalidExpression


class _ConditionModelProxy:
	"""Restricted view of SimulationModel exposed to stopping-condition
	expressions. Only count/mean/sum are public, so a condition string cannot
	reach model.log_event(...), model.agents, model.remove(...), etc."""

	def __init__(self, model):
		self._model = model

	def count(self, filter_expr: str | None = None, agent_type: str | None = None) -> int:
		"""Count agents, optionally filtered by expression and/or agent type."""
		return self._model.count(filter_expr, agent_type)

	def mean(self, attr: str, filter_expr: str | None = None, agent_type: str | None = None) -> float:
		"""Mean of attr over the selected agents; 0.0 if none match."""
		return self._model.mean(attr, filter_expr, agent_type)

	def sum(self, attr: str, filter_expr: str | None = None, agent_type: str | None = None) -> float:
		"""Sum of attr over the selected agents; 0 if none match."""
		return self._model.sum(attr, filter_expr, agent_type)


def evaluate_condition(expr: str, model) -> bool:
	"""Evaluate one S-10 condition expression against model-level
	aggregates, e.g. 'model.count("status==I") == 0'.

	Raises:
	    ValueError: unsafe/malformed expression, or result isn't bool —
	    same contract as behaviour.condition._evaluate_condition.
	"""
	context = {'model': _ConditionModelProxy(model)}
	try:
		evaluator = EvalWithCompoundTypes(names=context)
		result = evaluator.eval(expr)
	except InvalidExpression as e:
		raise ValueError(f"Condition '{expr}' failed to evaluate safely: {e}") from e
	except (SyntaxError, TypeError, NameError) as e:
		raise ValueError(f"Condition '{expr}' failed to evaluate: {e}") from e

	if not isinstance(result, bool):
		raise ValueError(f"Condition '{expr}' did not evaluate to a boolean (got {type(result).__name__}: {result!r}).")
	return result
