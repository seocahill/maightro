# Maytró timetable engine

A rebuild of the Maytró scheduling code. It answers one question: **given the
railway as it is (or with a new passing loop), what is the most useful
timetable a given number of railcars can run?** It sits alongside the Ruby
site, which is unchanged.

It is built in three parts.

1. **The official timetable.** It reads Irish Rail's open GTFS feed, published
   by the National Transport Authority, in place of the website's private
   journey-planner API. `python -m maytro_engine fetch` downloads today's copy.
   The tests use a copy of the real Thursday 23 November 2023 timetable, rebuilt
   from the Ruby test recordings, so they run offline and give the same answer
   every time.
2. **The railway in one file.** [`data/railway.yaml`](data/railway.yaml) holds
   the stations, the single track sections and their running times, which
   stations can cross trains, the loops a scenario may switch on (Foxford,
   Castlebar, Manulla), turnaround and connection times, freight paths, and
   shift length. [`data/scenarios.yaml`](data/scenarios.yaml) says which
   railcars run and where they may turn back. Each scenario is a combination of
   settings rather than its own algorithm.
3. **A real solver.** Google OR-Tools CP-SAT chooses which railcar trips run and
   when. It keeps every main line train at its published time, lets only one
   train into a single track section at a time, never puts more trains at a
   station than it has tracks, and allows each railcar its turnaround. By
   default it also keeps every Dublin connection that exists today. Within
   those rules it gets the highest score it can.

## The score

For each pair of towns (Ballina, Foxford, Castlebar, Westport, Claremorris,
Ballyhaunis), count the hours from 06:00 to 22:59 in which a train leaves,
either direct or with one change of 2 to 30 minutes. The score is the sum over
all pairs. It rewards trains spread through the day, not trains bunched
together. A tiny cost per running minute stops the solver adding trips that
score nothing.

[`maytro_engine/evaluate.py`](maytro_engine/evaluate.py) scores every
timetable independently of the solver, both today's published one and the
solver's. It also re-checks every rule, and the report lists any rule break
it finds.

## Use

```sh
cd engine
pip install -r requirements.txt
python -m pytest -q tests                      # about a minute

python -m maytro_engine fetch                  # today's Irish Rail GTFS into data/gtfs/
python -m maytro_engine compare                # all scenarios, table in results/comparison.md
python -m maytro_engine compare --loop-variants   # ...and each with each loop switched on
python -m maytro_engine solve through --loops foxford   # one scenario, full timetable in results/
```

Without a downloaded feed, it uses the 2023 copy. `--date` picks the day; the
default is the next Thursday the feed covers. GitHub Actions runs the tests,
then runs every scenario against the live feed and attaches the results to the
run.

## Results on the 2023 timetable

`python -m maytro_engine compare status_quo connections through`:

| scenario | score | Ballina→Castlebar | Castlebar→Ballina | Dublin connections | railcar trips | running min |
|---|---|---|---|---|---|---|
| status_quo (published) | 124 | 3/17 hours | 2/17 | 10/10 | 16 | 432 |
| connections (old 1a) | 146 | 4/17 | 4/17 | 10/10 | 26 | 702 |
| through (old Option 2) | 180 | 7/17 | 8/17 | 10/10 | 25 | 778 |

Today's published timetable passes every rule in the model with no breaks.
That's the main check that the model of tracks and loops is right.

## What the model does not do yet

- **No freight.** Freight paths are empty until someone enters them from the
  working timetable. Every report says so.
- **Manulla is simplified.** The Ballina railcar is modelled as waiting on its
  own track at Manulla, clear of the main line. Check this against the real
  layout.
- **Layover is rough.** Main line trains that end at Westport are counted at
  the station only for one turnaround, not for their whole layover.
- **Trains can't wait part-way.** A railcar trip runs at fixed timings, and it
  can only pause at the stations where it turns back.
- **Large runs may stop short of the best answer.** The two-railcar scenarios
  and the loop variants can hit the time limit before proving their answer is
  the best. The report shows how far from proven it is ("gap"). Each solve is
  warm-started from a quick coarse solve. A loop variant also starts from its
  loop-free answer, so switching a loop on never scores lower than leaving it
  off. Give it more `--time-limit` for better answers.
- **No costs or demand.** It reports running minutes and rough driver shifts
  only. Costings, demand estimates and charts are the next stage.

## Follow-up work (agreed December 2026)

These came out of cross-checking the engine against the original Option 1a.
The engine first missed 1a because of how it was set up, not because of the
solver.

1. **Let the solver move main line trains itself,** within a window such as
   ±30 min. This replaces the greedy `scripts/find_mainline_shift.py` search,
   which is a heuristic.
2. **Score journey quality** (door-to-door time) rather than "hours with a
   train". Today any change of up to 30 min counts as a usable connection.
3. **Add Option 1a as a regression test.** The evaluator must accept the 1a
   timetable, and the solver must find one at least as good.
4. **Print every assumption on every result:** turnaround, trip cap,
   connection window, and which main line trains moved.
