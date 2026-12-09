# Maytró

Please see https://maytro.info for details.

## Using

- tailwind
- htmx https://htmx.org/
- sinatra
- simple datatables https://github.com/fiduswriter/Simple-DataTables

## Tests

```shell
RACK_ENV=test bundle exec rake test TEST=test/option1a_test.rb TESTOPTS="--name=/wb_duration/"
```

## Timetable engine (Python)

[`engine/`](engine/README.md) is a rebuild of the scheduling side: the official
Irish Rail GTFS timetable in, a railway description in one YAML file, and a
constraint solver (OR-Tools) that finds the best timetable for each scenario,
including with new passing loops.
