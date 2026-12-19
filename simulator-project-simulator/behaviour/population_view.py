from collections.abc import Callable, Iterable
from typing import Any


def matches_filter(filter_expr: str, agent: Any) -> bool:
	"""Evaluate a filter expression against one agent's state.

	Called without model_view or rng on purpose, so a filter cannot recurse
	into model.count(...) or draw random numbers.

	Raises:
		ValueError: undefined attribute, unsafe expression, or non-boolean result.
	"""
	from behaviour.condition import _evaluate_condition  # lazy: avoids a circular import

	return _evaluate_condition(filter_expr, agent)


class PopulationView:
	__slots__ = ('_agents', '_known_types', '_matches', '_frozen', '_memo')

	def __init__(
		self,
		agents: Iterable[Any],
		known_types: frozenset[str] | None,
		matches: Callable[[str, Any], bool] = matches_filter,
		frozen: bool = False,
	) -> None:
		"""Create a view.

		Args:
			agents: Re-iterable collection of agents (a list, or dict.values()).
			known_types: Valid agent type names, or None to skip validation.
			matches: (filter_expr, agent) -> bool.
			frozen: True when the agents are a frozen snapshot, which enables
				per-step memoisation of every query.
		"""
		self._agents = agents
		self._known_types = known_types
		self._matches = matches
		self._frozen = frozen
		self._memo: dict[tuple, Any] = {}

	def _select(self, agent_type: str | None, filter_expr: str | None = None) -> list[Any]:
		if agent_type is not None and self._known_types is not None and agent_type not in self._known_types:
			raise ValueError(f'Unknown agent_type {agent_type!r}.')
		agents = [a for a in self._agents if agent_type is None or a.agent_type_name == agent_type]
		if filter_expr is None:
			return agents
		return [a for a in agents if self._matches(filter_expr, a)]

	def _cached(self, key: tuple, compute: Callable[[], Any], *, stable: bool = False) -> Any:
		"""Memoise for the step when frozen, or when the result cannot change within a step."""
		if not (self._frozen or stable):
			return compute()
		if key not in self._memo:
			self._memo[key] = compute()
		return self._memo[key]

	def count(self, filter_expr: str | None = None, agent_type: str | None = None) -> int:
		"""Count agents, optionally restricted by a filter expression and/or agent type."""
		return self._cached(
			('count', filter_expr, agent_type),
			lambda: len(self._select(agent_type, filter_expr)),
			stable=filter_expr is None,  # unfiltered counts can't change within a step
		)

	def _values(self, attr: str, filter_expr: str | None, agent_type: str | None) -> list[float]:
		"""Read one attribute from the selected agents, raising ValueError if undefined."""
		try:
			return [a.get(attr) for a in self._select(agent_type, filter_expr)]
		except KeyError as e:
			raise ValueError(
				f'Attribute {attr!r} is not defined on every selected agent; '
				f'pass agent_type= to restrict the query.'
			) from e

	def sum(self, attr: str, filter_expr: str | None = None, agent_type: str | None = None) -> float:
		"""Sum an attribute over the selected agents (0 for an empty selection)."""
		return self._cached(
			('sum', attr, filter_expr, agent_type),
			lambda: sum(self._values(attr, filter_expr, agent_type)),
		)

	def mean(self, attr: str, filter_expr: str | None = None, agent_type: str | None = None) -> float:
		"""Mean of an attribute over the selected agents; 0.0 if there are none."""
		def compute() -> float:
			values = self._values(attr, filter_expr, agent_type)
			return sum(values) / len(values) if values else 0.0

		return self._cached(('mean', attr, filter_expr, agent_type), compute)