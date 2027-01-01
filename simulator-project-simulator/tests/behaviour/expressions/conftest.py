from types import SimpleNamespace

import pytest

from behaviour.expressions import build_views_from_states


@pytest.fixture
def graph() -> SimpleNamespace:
	"""Focal 'a' with neighbours b, c; b's neighbours are a, d, e.

	Returns:
		A namespace with ``focal`` (the focal agent), ``neighbours_of``
		(agent id -> neighbour agents) and ``views`` (hop-0 AgentViews with
		lazy deeper hops).
	"""
	statuses = {'a': 'S', 'b': 'I', 'c': 'S', 'd': 'I', 'e': 'S'}
	agents = {
		k: SimpleNamespace(agent_id=k, state={'status': v}) for k, v in statuses.items()
	}
	adjacency = {'a': ['b', 'c'], 'b': ['a', 'd', 'e'], 'c': ['a']}

	def neighbours_of(aid):
		return [agents[i] for i in adjacency.get(aid, [])]

	return SimpleNamespace(
		focal=agents['a'],
		neighbours_of=neighbours_of,
		views=build_views_from_states(neighbours_of('a'), neighbours_of),
	)