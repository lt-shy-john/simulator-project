import pytest
from simpleeval import EvalWithCompoundTypes, InvalidExpression

from behaviour.population_view import PopulationView


class FakeAgent:
	"""Minimal stand-in for AgentState."""

	def __init__(self, agent_type_name: str, **state):
		self.agent_type_name = agent_type_name
		self.state = state

	def get(self, key):
		return self.state[key]  # KeyError when undefined, like AgentState


def make_view(agents, frozen=False, calls=None):
	def matches(expr, agent):
		if calls is not None:
			calls.append(expr)
		return agent.state['status'] == expr  # expr is just the status letter here

	return PopulationView(agents, frozenset({'person', 'doctor'}), matches, frozen=frozen)


@pytest.fixture
def agents():
	return [
		FakeAgent('person', status='I', age=10),
		FakeAgent('person', status='S', age=30),
		FakeAgent('doctor', status='S', age=50),
	]


def test_unfiltered_and_filtered_counts(agents):
	view = make_view(agents)
	assert view.count() == 3
	assert view.count('I') == 1
	assert view.count(agent_type='person') == 2
	assert view.count('S', agent_type='doctor') == 1


def test_empty_population_mean_is_zero_and_sum_is_zero():
	view = make_view([])
	assert view.mean('age') == 0.0
	assert view.sum('age') == 0
	assert view.count() == 0


def test_configured_type_with_no_agents_counts_zero(agents):
	view = make_view([a for a in agents if a.agent_type_name == 'person'])
	assert view.count(agent_type='doctor') == 0


def test_unknown_agent_type_raises(agents):
	with pytest.raises(ValueError, match='Unknown agent_type'):
		make_view(agents).count(agent_type='persn')


def test_undefined_attribute_raises_value_error(agents):
	with pytest.raises(ValueError, match='nope'):
		make_view(agents).mean('nope')


def test_frozen_memoises_but_live_does_not(agents):
	frozen_calls, live_calls = [], []
	frozen = make_view(agents, frozen=True, calls=frozen_calls)
	live = make_view(agents, frozen=False, calls=live_calls)
	for _ in range(3):
		frozen.count('I')
		live.count('I')
	assert len(frozen_calls) == 3   # evaluated once for 3 agents
	assert len(live_calls) == 9     # re-evaluated on every call


def test_unfiltered_count_is_stable_even_in_live_mode(agents):
	view = make_view(agents, frozen=False)
	assert view.count() == 3
	agents.append(FakeAgent('person', status='S', age=1))  # mid-step change
	assert view.count() == 3  # cached: lifecycle events only apply at end of step


@pytest.mark.parametrize('expr', ['model._agents', 'model.__class__', 'model.count.__self__'])
def test_nothing_else_is_reachable_from_an_expression(agents, expr):
	evaluator = EvalWithCompoundTypes(names={'model': make_view(agents)})
	with pytest.raises(InvalidExpression):
		evaluator.eval(expr)