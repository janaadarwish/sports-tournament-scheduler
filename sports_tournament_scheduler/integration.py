"""Streamlit integration layer for the existing tournament scheduling modules.

The original team files are kept unchanged. This adapter supplies the UI inputs
through a temporary input_validation module, then reuses the team's functions.
"""
from __future__ import annotations

import contextlib
import copy
import importlib
import io
import random
import sys
import time
import types
from typing import Any
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
TEAM_CODE_DIR = PROJECT_DIR / "sports_tournament_scheduler"

if TEAM_CODE_DIR.exists():
    sys.path.insert(0, str(TEAM_CODE_DIR))

# constraints.py has no module-level side effects or dependencies, so it is
# safe to import its helpers directly for normalizing the UI constraint toggles.
from constraints import normalize_constraints


def _load_project_modules(teams, venues, days_and_slots):
    """Load existing modules with UI-provided inputs, without terminal prompts."""
    # These modules have module-level execution. Reload them for every run so
    # their globals reflect the current Streamlit configuration.
    module_names = [
        "genetic_algorithm", "memetic_algorithm", "fitness",
        "scheduler", "match_generator", "genetic_operators",
        "constraints", "input_validation",
    ]
    for name in module_names:
        sys.modules.pop(name, None)

    inputs = types.ModuleType("input_validation")
    inputs.teams = list(teams)
    inputs.venues = list(venues)
    inputs.days_and_slots = copy.deepcopy(days_and_slots)
    sys.modules["input_validation"] = inputs

    # Existing modules print diagnostic output at import time. Keep it out of
    # the Streamlit page while still allowing their functions to be imported.
    with contextlib.redirect_stdout(io.StringIO()):
        match_generator = importlib.import_module("match_generator")
        scheduler = importlib.import_module("scheduler")
        constraints = importlib.import_module("constraints")
        fitness = importlib.import_module("fitness")
        operators = importlib.import_module("genetic_operators")
        memetic = importlib.import_module("memetic_algorithm")

    return match_generator, scheduler, constraints, fitness, operators, memetic


# Which algorithms run for each "Optimization Method" choice in
# 04 / Algorithm Parameters:
#   "Genetic Algorithm"  -> evolution only (selection + crossover + mutation)
#   "Memetic Algorithm"  -> local search inside every generation
#   "Both"               -> both run independently from the same
#                           initial population
# The Baseline is always produced as the reference schedule.
ALGORITHM_MODES = {
    "Genetic Algorithm": ("ga",),
    "Memetic Algorithm": ("memetic",),
    "Both": ("ga", "memetic"),
}


DEFAULT_OPTIONS = {
    "selection": "tournament",      # or "roulette"
    "crossover": "one_point",       # or "uniform"
    "mutation": "both",             # or "swap" / "move"
    "survivors": "generational",    # or "mu_plus_lambda"
    "elitism": True,
    "crossover_rate": 0.8,
    "local_search_rate": 0.2,
    "local_search_iterations": 20,
}


def _select_survivors(parents, offspring, size, options, best, fitness):
    """Decide who moves on to the next generation."""
    if options["survivors"] == "mu_plus_lambda":
        # best individuals out of old population + children
        survivors = sorted(parents + offspring, key=fitness, reverse=True)[:size]
    else:
        # generational: children replace the old population
        survivors = offspring[:size]
    if options["elitism"]:
        worst = min(range(len(survivors)), key=lambda i: fitness(survivors[i]))
        survivors[worst] = copy.deepcopy(best)
    return survivors


def _evolve_population(
    population, all_matches, teams, venues, days_and_slots,
    population_size, generations, mutation_rate,
    fitness_module, operators, constraint_toggles, min_rest_hours,
    options
):
    """Run the generational evolution loop of the Genetic Algorithm.

    Each generation: evaluate -> track the best individual -> tournament
    selection -> crossover -> mutation -> elitism. Returns the best
    individual ever seen and the final population.
    """
    best_individual = None
    generation_history = []

    for generation in range(1, generations + 1):
        evaluated = fitness_module.evaluate_population(
            population, all_matches, teams,
            min_rest_hours=min_rest_hours, constraints=constraint_toggles
        )
        generation_best = max(evaluated, key=lambda item: item["fitness"])
        if best_individual is None or generation_best["fitness"] > best_individual["fitness"]:
            best_individual = copy.deepcopy(generation_best)

        # Store the best fitness found so far for the convergence plot.
        generation_history.append({
            "generation": generation,
            "best_fitness": float(best_individual["fitness"]),
        })

        parents = operators.select_parents(
            evaluated, population_size, options["selection"]
        )
        offspring = []
        for index in range(0, len(parents) - 1, 2):
            if random.random() < options["crossover_rate"]:
                child1 = operators.crossover(
                    parents[index], parents[index + 1], all_matches, venues, days_and_slots,
                    constraints=constraint_toggles, min_rest_hours=min_rest_hours,
                    method=options["crossover"]
                )
                child2 = operators.crossover(
                    parents[index + 1], parents[index], all_matches, venues, days_and_slots,
                    constraints=constraint_toggles, min_rest_hours=min_rest_hours,
                    method=options["crossover"]
                )
            else:
                child1, child2 = parents[index], parents[index + 1]
            offspring.append(operators.mutation(
                child1, all_matches, venues, days_and_slots, mutation_rate,
                constraints=constraint_toggles, min_rest_hours=min_rest_hours,
                method=options["mutation"]
            ))
            offspring.append(operators.mutation(
                child2, all_matches, venues, days_and_slots, mutation_rate,
                constraints=constraint_toggles, min_rest_hours=min_rest_hours,
                method=options["mutation"]
            ))
        if len(parents) % 2:
            offspring.append(copy.deepcopy(parents[-1]))
        population = _select_survivors(
            population, offspring, population_size, options,
            best_individual["schedule"],
            lambda x: fitness_module.fitness_function(
                x, all_matches, teams, min_rest_hours, constraint_toggles
            )
        )

    final_evaluated = fitness_module.evaluate_population(
        population, all_matches, teams,
        min_rest_hours=min_rest_hours, constraints=constraint_toggles
    )
    final_best = max(final_evaluated, key=lambda item: item["fitness"])
    if best_individual is None or final_best["fitness"] > best_individual["fitness"]:
        best_individual = copy.deepcopy(final_best)

    # Include any improvement found in the final population in the last generation.
    if generation_history:
        generation_history[-1]["best_fitness"] = float(best_individual["fitness"])

    return best_individual, population, generation_history


def _run_memetic(
    population, all_matches, teams, venues, days_and_slots,
    population_size, generations, mutation_rate,
    fitness_module, operators, memetic, constraint_toggles, min_rest_hours,
    options
):
    crossover_rate = options["crossover_rate"]
    local_search_rate = options["local_search_rate"]
    local_search_iterations = options["local_search_iterations"]

    """Memetic Algorithm, following the lecture pseudocode."""
    def fitness(schedule):
        return fitness_module.fitness_function(
            schedule, all_matches, teams,
            min_rest_hours=min_rest_hours, constraints=constraint_toggles
        )

    def maybe_local_search(schedule):
        # local_search only accepts neighbours with better fitness
        if random.random() < local_search_rate:
            return memetic.local_search(
                schedule, all_matches, teams, venues, days_and_slots,
                local_search_iterations, constraint_toggles, min_rest_hours
            )
        return schedule

    def mutate(schedule):
        return operators.mutation(
            schedule, all_matches, venues, days_and_slots, mutation_rate,
            constraints=constraint_toggles, min_rest_hours=min_rest_hours,
            method=options["mutation"]
        )

    def cross(first, second):
        return operators.crossover(
            first, second, all_matches, venues, days_and_slots,
            constraints=constraint_toggles, min_rest_hours=min_rest_hours,
            method=options["crossover"]
        )

    best = copy.deepcopy(max(population, key=fitness))
    generation_history = []

    for generation in range(1, generations + 1):
        # Step 2: local search on individuals of P
        population = [maybe_local_search(x) for x in population]
        evaluated = fitness_module.evaluate_population(
            population, all_matches, teams,
            min_rest_hours=min_rest_hours, constraints=constraint_toggles
        )
        best = copy.deepcopy(max(population + [best], key=fitness))

        # Step 3: selection, crossover, mutation, local search on offspring
        offspring = []
        while len(offspring) < population_size:
            parent1, parent2 = operators.select_parents(
                evaluated, 2, options["selection"]
            )
            if random.random() < crossover_rate:
                child1, child2 = cross(parent1, parent2), cross(parent2, parent1)
            else:
                child1, child2 = parent1, parent2
            child1, child2 = mutate(child1), mutate(child2)
            if random.random() < local_search_rate:
                child1, child2 = (
                    memetic.local_search(
                        child, all_matches, teams, venues, days_and_slots,
                        local_search_iterations, constraint_toggles,
                        min_rest_hours
                    )
                    for child in (child1, child2)
                )
            offspring += [child1, child2]

        # Step 4: replacement, keeping the best individual (elitism)
        best = copy.deepcopy(max(offspring + [best], key=fitness))
        population = _select_survivors(
            population, offspring, population_size, options, best, fitness
        )

        # Record the best-so-far result after local search and elitist replacement.
        generation_history.append({
            "generation": generation,
            "best_fitness": float(fitness(best)),
        })

    return {
        "schedule": best,
        "fitness": fitness(best),
        "generation_history": generation_history,
    }


def _evaluate_metrics(
    schedule, all_matches, teams,
    constraints, fitness_module,
    constraint_toggles=None, min_rest_hours=48
):
    # Violation counts are always measured for every constraint so the
    # Analytics page can show the full picture, even when a constraint
    # is switched off in the UI.
    team_conflicts = constraints.count_team_conflicts(schedule)
    venue_conflicts = constraints.count_venue_conflicts(schedule)
    unscheduled = constraints.count_unscheduled_matches(all_matches, schedule)
    rest_violations, rest_details = constraints.evaluate_rest_periods(
        schedule, min_rest_hours=min_rest_hours
    )
    balance_violations, balance_details = constraints.evaluate_game_balance(
        schedule, teams
    )
    # The fitness score only penalizes the constraints enabled in the UI.
    fitness_value = fitness_module.fitness_function(
        schedule, all_matches, teams,
        min_rest_hours=min_rest_hours,
        constraints=constraint_toggles
    )
    return {
        "fitness": fitness_value,
        "team_conflicts": team_conflicts,
        "venue_conflicts": venue_conflicts,
        "conflicts": team_conflicts + venue_conflicts,
        "unscheduled_matches": unscheduled,
        "rest_violations": rest_violations,
        "balance_violations": balance_violations,
        "rest_details": rest_details,
        "balance_details": balance_details,
    }


def run_tournament(
    teams,
    venues,
    days_and_slots,
    population_size=50,
    generations=100,
    mutation_rate=0.2,
    random_seed=None,
    constraints=None,
    min_rest_hours=48,
    algorithm="Both",
    options=None,
):
    options = {**DEFAULT_OPTIONS, **(options or {})}
    """Run the Baseline plus the algorithm(s) chosen in the UI.

    Returns a dictionary containing each schedule and its measured metrics.
    Input format:
      teams: list[str]
      venues: list[str]
      days_and_slots: {"YYYY-MM-DD": ["HH:MM", ...]}
      constraints: optional toggles from the UI (05 / Scheduling Constraints)
        {"rest": bool, "venue": bool, "team": bool, "balance": bool}
      min_rest_hours: minimum rest period used when "rest" is enabled
      algorithm: "Genetic Algorithm", "Memetic Algorithm" or "Both"
        (04 / Algorithm Parameters). Only the selected algorithm(s) run
        and appear in the returned "results"; the Baseline is always
        included as the reference schedule.
    """
    mode = ALGORITHM_MODES.get(algorithm)

    if mode is None:
        raise ValueError(
            "Unknown algorithm. Choose 'Genetic Algorithm', "
            "'Memetic Algorithm' or 'Both'."
        )
    teams = list(teams)
    venues = list(venues)
    days_and_slots = copy.deepcopy(days_and_slots)

    # Normalize the UI toggles once, then use them everywhere
    # (fitness, schedule building, repair and local search).
    constraint_toggles = normalize_constraints(constraints)

    if len(teams) < 2:
        raise ValueError("At least two teams are required.")
    if not venues:
        raise ValueError("At least one venue is required.")
    if not days_and_slots or any(not slots for slots in days_and_slots.values()):
        raise ValueError("Add at least one available time slot for every tournament day.")
    if population_size < 2:
        raise ValueError("Population size must be at least 2.")
    if generations < 1:
        raise ValueError("Number of generations must be at least 1.")
    if min_rest_hours < 0:
        raise ValueError("Minimum rest period cannot be negative.")

    if random_seed is not None:
        random.seed(random_seed)

    match_generator, scheduler, constraints, fitness_module, operators, memetic = (
        _load_project_modules(teams, venues, days_and_slots)
    )
    all_matches = copy.deepcopy(match_generator.all_matches)

    if not scheduler.check_enough_slots(all_matches, venues, days_and_slots):
        total_slots = sum(len(slots) for slots in days_and_slots.values()) * len(venues)
        raise ValueError(
            f"Not enough available slots: {total_slots} slots for {len(all_matches)} matches."
        )

    # Baseline (respects the enabled constraints while placing matches)
    started = time.perf_counter()
    baseline_schedule = scheduler.create_baseline_schedule(
        copy.deepcopy(all_matches), venues, days_and_slots,
        constraints=constraint_toggles, min_rest_hours=min_rest_hours
    )
    baseline_time = time.perf_counter() - started
    baseline_metrics = _evaluate_metrics(
        baseline_schedule, all_matches, teams, constraints, fitness_module,
        constraint_toggles, min_rest_hours
    )

    # Genetic Algorithm: reuse the team's initialization, selection,
    # crossover, mutation, repair, and fitness functions. All of them
    # respect the constraint toggles from the UI.
    started = time.perf_counter()
    population = operators.initialize_population(
        population_size, all_matches, venues, days_and_slots,
        constraints=constraint_toggles, min_rest_hours=min_rest_hours
    )
    if not population:
        raise RuntimeError("The optimization algorithms could not create an initial population.")

    results = {
        "Baseline": {
            "schedule": baseline_schedule,
            "execution_time": baseline_time,
            **baseline_metrics,
        }
    }

    initialization_time = time.perf_counter() - started

    if "ga" in mode:
        started = time.perf_counter()
        best_individual, _, ga_generation_history = _evolve_population(
            copy.deepcopy(population), all_matches, teams, venues, days_and_slots,
            population_size, generations, mutation_rate,
            fitness_module, operators, constraint_toggles, min_rest_hours,
            options
        )
        evolution_time = initialization_time + (time.perf_counter() - started)
        ga_schedule = copy.deepcopy(best_individual["schedule"])
        ga_metrics = _evaluate_metrics(
            ga_schedule, all_matches, teams, constraints, fitness_module,
            constraint_toggles, min_rest_hours
        )
        results["Genetic Algorithm"] = {
            "schedule": ga_schedule,
            "execution_time": evolution_time,
            "generation_history": ga_generation_history,
            **ga_metrics,
        }

    if "memetic" in mode:
        started = time.perf_counter()
        memetic_best = _run_memetic(
            copy.deepcopy(population), all_matches, teams, venues, days_and_slots,
            population_size, generations, mutation_rate,
            fitness_module, operators, memetic, constraint_toggles, min_rest_hours,
            options
        )
        memetic_schedule = copy.deepcopy(memetic_best["schedule"])
        memetic_time = initialization_time + (time.perf_counter() - started)
        memetic_metrics = _evaluate_metrics(
            memetic_schedule, all_matches, teams, constraints, fitness_module,
            constraint_toggles, min_rest_hours
        )
        results["Memetic Algorithm"] = {
            "schedule": memetic_schedule,
            "execution_time": memetic_time,
            "generation_history": memetic_best["generation_history"],
            **memetic_metrics,
        }

    return {
        "all_matches": all_matches,
        "algorithm": algorithm,
        "constraints_applied": constraint_toggles,
        "min_rest_hours": min_rest_hours,
        "results": results,
    }
