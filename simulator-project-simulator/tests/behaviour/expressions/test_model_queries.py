import copy

import pytest

from runner.simulation import Simulation
from tests.behaviour.expressions.test_distributions_simulation import  build_sim, final_ages

N_PERSON, N_CHILD = 4, 2
PERSON_AGE, CHILD_AGE = 18, 5

ALL_PAIRS = {'mode': 'all_pairs', 'agent_types': ['person', 'child']}
SPARSE = {'mode': 'random_sample', 'k': 2, 'agent_types': ['person', 'child']}


@pytest.fixture
def base_config() -> dict:
	"""A minimal, fully valid config: one heterogeneous agent type with a
	single distribution-driven attribute, an all_pairs topology, one
	expression behaviour, all_at_once scheduling, and a max_steps stop.

	Returns:
		A fresh config dict (tests deep-copy it before changing anything).
	"""
	return {
		'seed': 42,
		'agent_types': [
			{
				'name': 'person',
				'count': 5,
				'generation_mode': 'heterogeneous',
				'attributes': [
					{
						'name': 'age',
						'type': 'int',
						'population_method': 'distribution',
						'distribution': {'kind': 'uniform', 'low': 0, 'high': 100},
					},
				],
			}
		],
		'topologies': {
			'contact': {'mode': 'all_pairs', 'agent_types': ['person']},
		},
		'behaviours': {
			'person': [
				{'expression': 'state["age"] += 1', 'topology_name': 'contact'},
			],
		},
		'scheduler': {'order': 'all_at_once', 'read_mode': 'frozen'},
		'stopping': {'max_steps': 3, 'conditions': [], 'combinator': 'OR'},
	}


def build_mixed_sim(
	base_config: dict,
	behaviours: list[dict],
	read_mode: str = 'frozen',
	topology: dict | None = None,
	steps: int = 1,
) -> Simulation:
	"""Build a two-type simulation: 4 'person' agents (age 18) and 2 'child' agents (age 5).

	Both types run the same behaviours, so one rule can be asserted per type.

	Args:
		base_config: the conftest fixture (copied, never mutated).
		behaviours: behaviour entries applied to both agent types.
		read_mode: 'frozen' or 'live'.
		topology: the 'contact' topology config; defaults to all_pairs.
		steps: max_steps for the run.

	Returns:
		The constructed (not yet run) Simulation.
	"""
	config = copy.deepcopy(base_config)
	person = config['agent_types'][0]
	person['count'] = N_PERSON
	person['attributes'][0]['distribution'] = {'kind': 'fixed', 'value': PERSON_AGE}

	child = copy.deepcopy(person)
	child['name'] = 'child'
	child['count'] = N_CHILD
	child['attributes'][0]['distribution'] = {'kind': 'fixed', 'value': CHILD_AGE}
	config['agent_types'].append(child)

	config['topologies'] = {'contact': topology or ALL_PAIRS}
	config['behaviours'] = {'person': behaviours, 'child': behaviours}
	config['scheduler']['read_mode'] = read_mode
	config['stopping']['max_steps'] = steps
	return Simulation.from_config(config)


def test_stopping_condition_can_query_by_agent_type(base_config):
	stopping = {
		'max_steps': 5,
		'conditions': ["model.count(agent_type='child') == 2"],
		'combinator': 'OR',
	}
	sim = build_mixed_sim(base_config, add_to_age('0'), steps=5)
	# build_mixed_sim doesn't take a stopping override yet: either add a `stopping=`
	# parameter that replaces config['stopping'], or set it on the config before from_config.
	result = sim()
	# The condition is true after step 1, so the run should stop there instead of
	# running all 5 steps. Check the stop reason / step count on your result object.


def run_mixed(base_config, behaviours, **kwargs) -> list[int]:
	"""Build, run and return the sorted final ages of the mixed population."""
	sim = build_mixed_sim(base_config, behaviours, **kwargs)
	sim()
	return sorted(final_ages(sim))


def expected(person_delta: int, child_delta: int) -> list[int]:
	"""Sorted final ages if persons gain person_delta and children gain child_delta."""
	return sorted(
		[PERSON_AGE + person_delta] * N_PERSON + [CHILD_AGE + child_delta] * N_CHILD
	)


def add_to_age(expr: str) -> list[dict]:
	"""One plain step: age = age + <expr>."""
	return [{'field': 'age', 'expression': f"state['age'] + {expr}"}]


# ---- queries: counts, sums, filters, agent_type ---------------------------------

@pytest.mark.parametrize(
	('expr', 'delta'),
	[
		('model.count()', N_PERSON + N_CHILD),                          # everyone
		("""model.count("state['age'] > 10")""", N_PERSON),             # filter: persons only
		("model.count(agent_type='child')", N_CHILD),                   # type only
		("""model.count("state['age'] > 10", agent_type='child')""", 0),  # filter + type
		("model.sum('age')", N_PERSON * PERSON_AGE + N_CHILD * CHILD_AGE),
		("model.sum('age', agent_type='person')", N_PERSON * PERSON_AGE),
	],
)
def test_population_queries_in_a_rule_step(base_config, expr, delta):
	"""Every agent sees the same whole-population answer, whatever its own type."""
	ages = run_mixed(base_config, add_to_age(expr))
	assert ages == expected(delta, delta)


@pytest.mark.parametrize(
	'condition',
	[
		"model.mean('age', agent_type='person') == 18",
		"""model.mean('age', "state['age'] > 1000") == 0.0""",  # empty selection -> 0.0
		'model.count() == 6',
	],
)
def test_population_queries_in_a_condition(base_config, condition):
	behaviours = [
		{
			'condition': condition,
			'then': [{'field': 'age', 'expression': "state['age'] + 1"}],
			'else': [],
		}
	]
	assert run_mixed(base_config, behaviours) == expected(1, 1)


def test_query_inside_a_comprehension(base_config):
	"""model stays reachable inside a comprehension: 3 * N."""
	expr = 'sum([model.count() for _ in [1, 2, 3]])'
	ages = run_mixed(base_config, add_to_age(expr))
	assert ages == expected(3 * (N_PERSON + N_CHILD), 3 * (N_PERSON + N_CHILD))


# ---- topology independence -----------------------------------------------------

def test_sparse_and_all_pairs_give_the_same_answer(base_config):
	behaviours = add_to_age("""model.count("state['age'] > 10")""")
	dense = run_mixed(base_config, behaviours, topology=ALL_PAIRS)
	sparse = run_mixed(base_config, behaviours, topology=SPARSE)
	assert dense == sparse == expected(N_PERSON, N_PERSON)


# ---- read mode ------------------------------------------------------------------

# Every agent adds 1 to its own age, plus 100 per agent that is already above 18.
STAGGER = [
	{
		'field': 'age',
		'expression': """state['age'] + 1 + 100 * model.count("state['age'] > 18")""",
	}
]


def test_frozen_filtered_count_ignores_earlier_agents(base_config):
	"""Frozen: all agents see the start-of-step snapshot (nobody above 18 yet)."""
	sim = build_sim(base_config, 1, STAGGER, n=5, steps=1)  # base_config is frozen
	sim()
	assert sorted(final_ages(sim)) == [19] * 5


def test_live_filtered_count_reflects_earlier_agents(base_config):
	"""Live: the k-th agent to act sees k already-updated agents above 18."""
	sim = build_sim(
		base_config, 1, STAGGER, n=5, steps=1,
		scheduler={'order': 'all_at_once', 'read_mode': 'live'},
	)
	sim()
	assert sorted(final_ages(sim)) == [19 + 100 * k for k in range(5)]


@pytest.mark.parametrize('read_mode', ['frozen', 'live'])
def test_unfiltered_count_is_identical_in_both_modes(base_config, read_mode):
	ages = run_mixed(base_config, add_to_age('model.count()'), read_mode=read_mode)
	assert ages == expected(N_PERSON + N_CHILD, N_PERSON + N_CHILD)


# ---- errors and restriction -----------------------------------------------------

@pytest.mark.parametrize(
	('expr', 'match'),
	[
		("model.count(agent_type='persn')", 'persn'),   # typo'd type, not silently 0
		("model.sum('nope')", 'nope'),                  # undefined attribute
	],
)
def test_bad_queries_raise_value_error(base_config, expr, match):
	sim = build_mixed_sim(base_config, add_to_age(expr))
	with pytest.raises(ValueError, match=match):
		sim()


def test_non_boolean_filter_raises_value_error(base_config):
	sim = build_mixed_sim(base_config, add_to_age("""model.count("state['age']")"""))
	with pytest.raises(ValueError):
		sim()


@pytest.mark.parametrize('expr', ['model._agents', 'model.__class__', 'model.count.__self__'])
def test_nothing_else_is_reachable_from_model(base_config, expr):
	sim = build_mixed_sim(base_config, [{'field': 'age', 'expression': expr}])
	with pytest.raises(ValueError):
		sim()


def test_filter_cannot_call_model(base_config):
	sim = build_mixed_sim(
		base_config, add_to_age("""model.count("model.count() > 0")""")
	)
	with pytest.raises(ValueError, match='model'):
		sim()