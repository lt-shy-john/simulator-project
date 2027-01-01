"""Tests for the `print` rule step."""

import logging

import pytest

from runner.simulation import Simulation


def _run(base_config: dict, steps: list, caplog) -> list[str]:
	"""Run a simulation with the given person behaviours; return log messages."""
	base_config['behaviours']['person'] = steps
	logger = logging.getLogger('simulator')
	propagate, logger.propagate = logger.propagate, False  # avoid capturing twice
	logger.addHandler(caplog.handler)
	logger.setLevel(logging.INFO)
	try:
		sim = Simulation.from_config(base_config)
		sim()
	finally:
		logger.removeHandler(caplog.handler)
		logger.propagate = propagate
	return [r.getMessage() for r in caplog.records]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
	"""Skip the run loop's one-second pause."""
	monkeypatch.setattr('runner.simulation.time.sleep', lambda _: None)


def test_static_string_prints_per_agent_per_step(base_config, caplog):
	messages = _run(base_config, [{'print': 'hello world'}], caplog)
	assert messages.count('hello world') == 5 * 3


def test_variables_and_format_spec(base_config, caplog):
	messages = _run(base_config, [{'print': 'There are {model.count()} people {{x}} {model.count():03d}'}], caplog)
	assert 'There are 5 people {x} 005' in messages


def test_only_prints_when_condition_holds(base_config, caplog):
	steps = [{'condition': "state['age'] < 0", 'then': [{'print': 'yes'}], 'else': [{'print': 'no'}]}]
	messages = _run(base_config, steps, caplog)
	assert 'yes' not in messages and 'no' in messages


@pytest.mark.parametrize('template', ["{state['missing']}", '{nope}', '{model.count():z}'])
def test_error_stops_the_run(base_config, caplog, template):
	with pytest.raises(ValueError, match='failed for agent'):
		_run(base_config, [{'print': template}], caplog)


@pytest.mark.parametrize('template', ['{', '{}', '{a b}', '{1:10000}'])
def test_bad_template_rejected_at_build(base_config, caplog, template):
	with pytest.raises(ValueError):
		_run(base_config, [{'print': template}], caplog)


def test_round_trips_through_to_config(base_config):
	base_config['behaviours']['person'] = [{'print': 'hi'}]
	dumped = Simulation.from_config(base_config).to_config()
	assert dumped['behaviours']['person'][0]['print'] == 'hi'
	assert Simulation.from_config(dumped).to_config() == dumped
