"""Change ONE setting at a time and average over several seeds. Saves results.csv."""
import csv
from datetime import date, timedelta
from integration import run_tournament

TEAMS = [f"T{i}" for i in range(8)]
VENUES = ["V1", "V2"]
DAYS = {str(date(2026, 1, 1) + timedelta(i)): ["14:00", "18:00"] for i in range(17)}
SEEDS = [1, 2, 3]

EXPERIMENTS = [("default", {}, 20),
    ("roulette", {"selection": "roulette"}, 20),
    ("uniform crossover", {"crossover": "uniform"}, 20),
    ("swap only", {"mutation": "swap"}, 20),
    ("move only", {"mutation": "move"}, 20),
    ("mu+lambda", {"survivors": "mu_plus_lambda"}, 20),
    ("no elitism", {"elitism": False}, 20),
    ("no local search", {"local_search_rate": 0.0}, 20),
    ("more local search", {"local_search_rate": 0.5}, 20),
    ("population 10", {}, 10),
    ("population 40", {}, 40)]

rows = []
for name, options, population in EXPERIMENTS:
    runs = [run_tournament(TEAMS, VENUES, DAYS, population_size=population,
                           generations=20, random_seed=s, options=options)["results"]
            for s in SEEDS]
    for algo in ("Genetic Algorithm", "Memetic Algorithm"):
        avg = lambda k: round(sum(r[algo][k] for r in runs) / len(runs), 4)
        rows.append([name, algo, avg("fitness"), avg("rest_violations"),
                     avg("balance_violations"), avg("execution_time")])
        print(*rows[-1], sep=" | ", flush=True)

with open("results.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["experiment", "algorithm", "fitness", "rest_violations", "balance_violations", "seconds"])
    w.writerows(rows)
