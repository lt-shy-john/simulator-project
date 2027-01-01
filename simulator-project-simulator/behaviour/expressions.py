"""
Safe expression evaluation for expression fields (S-05).

Scope:
  - evaluate_expression: parses and safely executes a single assignment-
    style expression string against an agent's own state, e.g.
    'state["energy"] -= 1'. Legacy single-string form, kept as is.
  - evaluate_step / run_rule_steps: execute a list of steps (plain
    {field, expression, topology_name?} assignments and nested
    {condition, then, else} conditionals) built by behaviour.rule_steps.
    Steps carry PURE expressions (e.g. 'state["age"] + 1'); the write is
    done here, since simpleeval only evaluates expressions.
  - Read-only access to neighbour state is available inside expressions
    via a precomputed `neighbours` list — see below.
  - The same underlying safe-eval machinery backs Model.count() and
    Model.mean() (see model.py) for their filter_expr argument.

Design notes:
  - simpleeval evaluates EXPRESSIONS, not statements. The legacy path
    parses 'state["energy"] -= 1' with a regex into (key, operator, rhs),
    evaluates rhs with simpleeval, then applies the operator manually.
    The step path gets the same effect by desugaring statements into
    {field, expression} pairs at config-build time (rule_steps.desugar_line).
  - Only the current agent's own state can ever be written. Neighbour-
    affecting logic belongs in a BehaviourModule using NeighbourAccessor
    (accessor.py), so write_mode enforcement cannot be bypassed.
  - Sequential semantics (own state): every step's write is applied
    immediately via agent.set(), and each evaluation takes a fresh copy of
    agent.state, so later steps see earlier writes — same as native Python.
  - Snapshot semantics (neighbour reads): `neighbours` is precomputed by
    the executor from start-of-step state (strict t-1, same guarantee as
    NeighbourAccessor.read()). For steps, the executor supplies a
    `neighbours_for(topology_name)` lookup into that same snapshot.
  - NEVER uses raw eval() or exec() — simpleeval only, per ticket notes.

Not in scope here:
  - Multi-statement strings in the legacy path — one string = one
    assignment. Multiple assignments are expressed as multiple steps.
  - Assignment to anything other than state[...].
  - Config-time validation (topology_name rules, nesting warning): see
    behaviour/rule_steps.py.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable
from numpy.random import Generator

import ast
from functools import lru_cache
from simpleeval import EvalWithCompoundTypes, InvalidExpression

from behaviour.expression_steps import (
	NEIGHBOUR_HELPERS,
	AssignmentStep,
	ConditionalRule,
	PrintStep,
	RuleStep,
	parse_template,
)
from behaviour.neighbour_helpers import make_neighbour_helpers
from behaviour.expression_comprehensions import (
	NEIGHBORS_NAMES,
	AgentView,
	SandboxConfig,
	analyse_expression,
	check_comprehension_policy,
	check_neighbour_cap,
	enable_comprehensions,
	build_views_from_states,
)
from behaviour.expression_distributions import build_distribution_functions
from behaviour.population_view import PopulationView
from runner.state import AgentState


logger = logging.getLogger('simulator')


# Functions explicitly whitelisted for use inside expressions. simpleeval
# does not expose any builtins by default — anything used inside an
# expression (e.g. any(), sum()) must be listed here explicitly. Keep this
# list deliberately small; it is the actual security boundary for what
# expression fields can do. Ticket 3's neighbour helpers (neighbor_count,
# neighbor_mean, ...) are passed in per call via `extra_functions`, because
# they are bound to the current step's snapshot.
_SAFE_FUNCTIONS = {
	'any': any,
	'all': all,
	'sum': sum,
	'len': len,
	'min': min,
	'max': max,
	'abs': abs,
	'round': round,
}


# Matches: state["key"] OP rest_of_expression
# OP is one of: =, +=, -=, *=, /=
# Captures: key (quoted string), operator, rhs (everything after operator)
_ASSIGNMENT_PATTERN = re.compile(r'^\s*state\[(["\'])(?P<key>\w+)\1\]\s*(?P<op>=|\+=|-=|\*=|/=)\s*(?P<rhs>.+)$')

_SUPPORTED_OPS = {
	'=': lambda current, rhs: rhs,
	'+=': lambda current, rhs: current + rhs,
	'-=': lambda current, rhs: current - rhs,
	'*=': lambda current, rhs: current * rhs,
	'/=': lambda current, rhs: current / rhs,
}

# Returns the start-of-step neighbour snapshots for a topology.
NeighboursFor = Callable[[str | None], list[AgentState]]


def _safe_eval(
	expression: str,
	agent: AgentState,
	neighbours_state: list[dict[str, Any]],
	extra_functions: dict[str, Callable[..., Any]] | None = None,
	display: str | None = None,
	sandbox: SandboxConfig | None = None,
	rng: Generator | None = None,
	model_view: 'PopulationView | None' = None,
) -> Any:
	"""Evaluate one pure expression with simpleeval and return its value.

	Args:
	    expression: the expression to evaluate, e.g. 'state["age"] + 1'.
	    agent: supplies `state` (a fresh copy, so expressions can't mutate it).
	    neighbours_state: read-only list of neighbour state dicts (t-1).
	        Entries may be AgentViews, which allow ``n['neighbours']``.
	    extra_functions: additional whitelisted callables, e.g. the
	        snapshot-bound neighbour helpers from Ticket 3.
	    display: text used in error messages (defaults to `expression`);
	        lets the legacy path keep reporting the full original string.
	    sandbox: comprehension limits; defaults to ``SandboxConfig()``.
	    rng: the simulation's central generator. When given, the
	        distribution helpers (random, normal, binomial, poisson) are
	        available to the expression. Unseeded calls draw from it;
	        seeded calls ignore it. When None, the helpers are not
	        defined and using one raises ValueError.
	    model_view: Per-step read-only population view, exposed to the
			expression as ``model`` (None when no population is available).

	Raises:
	    ValueError: on any unsafe, undefined or syntactically invalid
	        expression, a comprehension over too many neighbours, or a
	        configured hard hop cap being exceeded, so callers never see
	        simpleeval's own exceptions.
	"""
	shown = display if display is not None else expression
	sandbox = sandbox or SandboxConfig()

	report = check_comprehension_policy(
		expression,
		soft_threshold=sandbox.soft_hop_threshold,
		max_hops=sandbox.max_hops,
	)
	if report.has_comprehension and neighbours_state is not None:
		check_neighbour_cap(
			neighbours_state,
			sandbox.max_neighbours,
			agent_id=getattr(agent, 'agent_id', None),
		)

	context = {
		'state': dict(agent.state),
		**{alias: neighbours_state for alias in NEIGHBORS_NAMES},
	}
	if model_view is not None:
		context['model'] = model_view
	functions = {**_SAFE_FUNCTIONS, **(extra_functions or {})}
	if rng is not None:
		functions.update(build_distribution_functions(rng))

	try:
		evaluator = enable_comprehensions(EvalWithCompoundTypes(names=context, functions=functions))
		return evaluator.eval(expression)
	except InvalidExpression as e:
		raise ValueError(f"Expression '{shown}' failed to evaluate safely: {e}") from e
	except (SyntaxError, NameError) as e:
		raise ValueError(f"Expression '{shown}' failed to evaluate: {e}") from e


def _neighbour_views(
	expression: str,
	neighbour_agents: list[AgentState],
	topology_name: str | None,
	neighbours_for: NeighboursFor,
	sandbox: SandboxConfig | None,
) -> list[dict[str, Any]]:
	"""Neighbour state dicts for one step, with lazy deeper hops if needed.

	Plain state dicts are returned unless the expression reaches beyond the
	first hop (``n['neighbours']`` inside a comprehension), in which case
	each neighbour becomes an AgentView.

	Args:
	    expression: the expression about to be evaluated.
	    neighbour_agents: the focal agent's neighbours (hop 0).
	    topology_name: the step's topology, used for deeper-hop lookups.
	    neighbours_for: the per-agent lookup from the executor.
	    sandbox: comprehension limits; defaults to ``SandboxConfig()``.
	"""
	if analyse_expression(expression).max_hop < 1:
		return [a.state for a in neighbour_agents]
	limits = sandbox or SandboxConfig()
	return build_views_from_states(
		neighbour_agents,
		lambda aid: neighbours_for(topology_name, aid),
		max_neighbors=limits.max_neighbours,
	)


def evaluate_expression(
	expr: str,
	agent: AgentState,
	neighbours_state: list[dict[str, Any]],
	sandbox: SandboxConfig | None = None,
	rng: Generator | None = None,
	model_view=None,
) -> None:
	"""Parse and execute one assignment-style expression against agent.state.

	Legacy single-string form. Mutates agent.state in place. Always a
	self-write — expressions cannot target neighbour state (see module
	docstring). Reading neighbour state is allowed via the `neighbours`
	name inside the expression.

	Args:
	    expr: the expression string, e.g. 'state["energy"] -= 1' or
	          'state["infected"] = any(n["infected"] for n in neighbours)'
	    agent: the AgentState being mutated
	    neighbours_state: read-only list of dicts, one per neighbour,
	        each containing that neighbour's state as of the start of
	        this step. Precomputed by the executor before calling this
	        function — same t-1 guarantee as NeighbourAccessor.read().
	    sandbox: comprehension limits (neighbour cap, hop warning
	        threshold); defaults to ``SandboxConfig()``.
	    rng: the simulation's central generator. When given, the
	        distribution helpers (random, normal, binomial, poisson) are
	        available to the expression.
	    model_view: Per-step read-only population view, exposed to the
			expression as ``model`` (None when no population is available).

	Raises:
	    ValueError: if expr doesn't match the required
	        'state["key"] OP expression' shape, or if the rhs expression
	        fails to evaluate safely (undefined names, disallowed
	        operations, syntax errors), or a comprehension exceeding
	        the neighbour cap or a configured hard hop cap (both are
	        ValueError subclasses).
	    KeyError: if the target key is not a defined attribute on agent
	        (raised by AgentState.get/set — see runner/state.py). This
	        applies to '=' as well, consistent with S-02's design that new
	        attributes cannot be added to an agent's state at runtime.
	"""
	match = _ASSIGNMENT_PATTERN.match(expr)
	if not match:
		raise ValueError(...)  # unchanged

	sandbox = sandbox or SandboxConfig()
	key = match.group('key')
	op = match.group('op')
	rhs_value = _safe_eval(
		match.group('rhs'),
		agent,
		neighbours_state,
		display=expr,
		sandbox=sandbox,
		rng=rng,
		model_view=model_view,
	)

	current_value = agent.get(key) if op != '=' else None
	try:
		new_value = _SUPPORTED_OPS[op](current_value, rhs_value)
	except (ZeroDivisionError, TypeError) as e:
		raise ValueError(f"Expression '{expr}' failed to apply: {e}") from e
	agent.set(key, new_value)


def evaluate_step(
	step: AssignmentStep,
	agent: AgentState,
	neighbours_for: NeighboursFor,
	sandbox: SandboxConfig | None = None,
	rng: Generator | None = None,
	model_view: 'PopulationView | None' = None,
) -> None:
	"""Evaluate one plain step and write the result to agent.state[field].

	Args:
	    step: the validated AssignmentStep.
	    agent: the AgentState being mutated.
	    neighbours_for: resolves topology_name to neighbour AgentState
	        snapshots (start-of-step).
	    sandbox: comprehension limits; defaults to ``SandboxConfig()``.
	    rng: the simulation's central generator. When given, the
	        distribution helpers (random, normal, binomial, poisson) are
	        available to the expression.
	    model_view: Per-step read-only population view, exposed to the
			expression as ``model`` (None when no population is available).

	Raises:
	    ValueError: if the expression fails to evaluate safely.
	    KeyError: if step.field is not defined on the agent.
	"""
	neighbour_agents = neighbours_for(step.topology_name)
	value = _safe_eval(
		step.expression,
		agent,
		_neighbour_views(
			step.expression,
			neighbour_agents,
			step.topology_name,
			neighbours_for,
			sandbox,
		),
		make_neighbour_helpers(neighbour_agents),
		sandbox=sandbox,
		rng=rng,
		model_view=model_view,
	)
	agent.set(step.field, value)


def run_print_step(
	step: PrintStep,
	agent: AgentState,
	neighbours_for: NeighboursFor,
	sandbox: SandboxConfig | None = None,
	model_view: PopulationView | None = None,
) -> None:
	"""Render a print step's template for one agent and log it.

	No rng is passed on, so printing can never change the simulation's
	random stream. Distribution helpers are therefore unavailable here.

	Args:
		step: the validated PrintStep.
		agent: the agent whose ``state`` the placeholders read.
		neighbours_for: resolves topology_name to neighbour snapshots.
		sandbox: comprehension limits; defaults to ``SandboxConfig()``.
		model_view: exposed to placeholders as ``model``.

	Raises:
		ValueError: if any placeholder fails to evaluate or format. It is
			not caught by the run loop, so the simulation stops.
	"""
	output = []
	try:
		for literal, expression, spec, conversion in parse_template(step.print_):
			output.append(literal)
			if expression is None:
				continue
			neighbour_agents = neighbours_for(step.topology_name)
			value = _safe_eval(
				expression,
				agent,
				_neighbour_views(expression, neighbour_agents, step.topology_name, neighbours_for, sandbox),
				make_neighbour_helpers(neighbour_agents),
				sandbox=sandbox,
				model_view=model_view,
			)
			if conversion:
				value = repr(value) if conversion == 'r' else str(value)
			output.append(format(value, spec))
	except Exception as exc:  # e.g. KeyError for a misspelt attribute
		message = f'print {step.print_!r} failed for agent {agent.agent_id}: {type(exc).__name__}: {exc}'
		logger.error(message)
		raise ValueError(message) from exc
	logger.info(''.join(output))


@lru_cache(maxsize=1024)
def _uses_neighbours(expression: str) -> bool:
	"""True if the expression calls a neighbour helper or reads `neighbours`.

	Cached, so conditions that only read own state skip building the
	neighbour list (which is O(N) under AllPairs).
	"""
	return any(
		(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in NEIGHBOUR_HELPERS)
		or (isinstance(n, ast.Name) and n.id in NEIGHBORS_NAMES)
		for n in ast.walk(ast.parse(expression, mode='eval'))
	)


def run_rule_steps(
	steps: list[RuleStep],
	agent: AgentState,
	neighbours_for: NeighboursFor,
	sandbox: SandboxConfig | None = None,
	rng: Generator | None = None,
    model_view: PopulationView | None = None,
) -> None:
	"""Run a rule's steps in order against one agent.

	Conditions are evaluated at the point they are reached, so they see
	writes made by earlier steps. Conditions may call the neighbour
	helpers; they resolve neighbours through the conditional's own
	topology_name. Iterative, so nesting depth has no hard cap.

	Args:
	    steps: AssignmentStep / ConditionalRule list from build_rule_steps.
	    agent: the AgentState being mutated.
	    neighbours_for: resolves topology_name to start-of-step neighbour
	        AgentState snapshots.
	    sandbox: comprehension limits (neighbour cap, hop warning
	        threshold); defaults to ``SandboxConfig()``.
	    rng: the simulation's central generator, forwarded to every
	        condition and assignment so the distribution helpers work in
	        if-conditions and in then/else blocks.
	    model_view: Per-step read-only population view, exposed to the
			expression as ``model`` (None when no population is available).
	"""
	from behaviour.condition import _evaluate_condition  # lazy, as in S-10

	stack = [iter(steps)]
	while stack:
		step = next(stack[-1], None)
		if step is None:
			stack.pop()
		elif isinstance(step, ConditionalRule):
			if _uses_neighbours(step.condition):
				neighbour_agents = neighbours_for(step.topology_name)
				taken = _evaluate_condition(
					step.condition,
					agent,
					neighbour_agents,
					make_neighbour_helpers(neighbour_agents),
					sandbox=sandbox,
					neighbours_of=lambda aid, name=step.topology_name: neighbours_for(name, aid),
					rng=rng,
					model_view=model_view,
				)
			else:
				taken = _evaluate_condition(step.condition, agent, rng=rng, model_view=model_view)
			stack.append(iter(step.then if taken else step.else_))
		elif isinstance(step, PrintStep):
			run_print_step(step, agent, neighbours_for, sandbox=sandbox, model_view=model_view)
		else:
			evaluate_step(step, agent, neighbours_for, sandbox=sandbox, rng=rng, model_view=model_view)
