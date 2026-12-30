# Santiago de Compostela bus feeds

Unofficial GTFS and GTFS-Realtime for STELA, the urban bus network of Santiago de Compostela, built from the data behind the STELA Bus app. A stopgap until the Concello publishes its own feeds.

| Feed | URL |
|---|---|
| GTFS | https://buses-compostela.github.io/gtfs.zip |
| Vehicle positions | https://manueldeprada.com/stela-gtfs-rt/vehicle-positions.pb |
| Trip updates | https://manueldeprada.com/stela-gtfs-rt/trip-updates.pb |

Both realtime feeds also exist as `.json`, and `/health` reports status. Buses report every 24 s (median), so vehicle positions are estimates of where each bus is now along its route. `vehicle-positions-raw.pb` has the last reported positions. Trip updates keep the stops a bus has passed while their timetable time is still ahead, also after the bus has finished the trip, so that a reader does not fall back to the timetable there for a bus running early. When no bus of a line has reported for 15 minutes and two of its departures have passed without one, the line's trips without a bus are published as canceled until a bus of the line reports again (a day that ends early without a notice).

For apps that show one stop, `https://manueldeprada.com/stela-gtfs-rt/arrivals/<stop_id>.json` lists its trip updates, soonest first, with Unix times (`scheduled`, `estimated`). `bus` is false for a trip that has not left and has no bus yet.

Predictions of 2 to 5 min are up to a minute early on purpose (never under 2 min because of this), because missing a bus is worse than waiting a minute for it.

**In Transitous since 2026-12-23.** [Transitous](https://transitous.org/), a community-run routing service, imports the GTFS nightly and uses the trip updates (not the vehicle positions). Apps built on it, such as [Publit](https://publit.eu), can show these buses with realtime departures.

**Next buses at your stop:** [parada](https://buses-compostela.github.io/parada/), in large type. It is [Autobús Santiago](https://github.com/palmentropyc/buses-santiago) by palmentropyc (MIT), reading our trip updates (`web/build.sh`).

**How good is it?** The [prediction benchmark](https://buses-compostela.github.io/bench/) compares our predicted times and the app's with when buses came. The [route and tracking check](https://buses-compostela.github.io/check/) shows a day of bus positions on the map.

## License

- **Data:** CC BY-SA 4.0. Clause 5.2.1.5 of the technical specification of contract CON2025000075 (page 27 of [the PDF](https://buses-compostela.github.io/docs/PPT_CON2025000075_castellano.pdf), machine-translated copy; [original on the tender platform](https://contrataciondelestado.es/wps/poc?uri=deeplink:detalle_licitacion&idEvl=Qok7U4Fd%2BQaFQ%2FlhRK79lA%3D%3D)) requires the service data and its API to be published under that license. Credit: Concello de Santiago de Compostela, STELA.
- **Code:** MIT.

## Limits

- Unofficial. Not published by the Concello or the operator.
- Timetables are those the API serves, up to its last date (now 2027-12-31), and a daily job follows its changes (see Updates). Times are minutes in the source; stops after the first get +30 s.
- The API returns the weekday timetable on holidays. The feed runs the Sunday one on the 15 dates of `gtfs_parts/calendar/holidays.json`, as the contract does ("Domingos e festivos"). No night buses run after a holiday (seen on Dec 25). For Dec 24, 25, and 31 and Jan 1 it follows the first and last departures of [the operator's notice](https://bus.stela.gal/horarios-especiais-do-bus-urbano-os-dias-24-25-e-31-de-decembro-e-1-de-xaneiro/), except two night buses on Jan 1 (C2 at 5:30, C4 at 6:00), which the API does not have.
- The API lists departures after midnight under the evening before. The feed has them on the day they run.
- On line 1 the API lists 7 weekday departures twice, under two service ids with identical times. The feed keeps one of each pair: on 2026-12-21 one bus left at each of the 5 pairs recorded.
- Fares cover five products. Line 2 (airport) has its own fare, which is not published, so it is left out. There is no accessibility data: the contract requires low-floor buses with ramps, but no published source confirms the buses in service.
- Route shapes come from the API, except 12 stretches on lines L1, L6, L7, L12, 1A, C1, and C3 where the buses recorded on 2026-12-21 used another road (`gtfs_parts/shapes/`, made by `src/shape_check.py`). The new stretch is taken from another API route that uses that road when there is one, else traced from the recorded positions. On the same day, buses on L3 and L8 skipped loops with scheduled stops (6 and 3 stops); the feed keeps the timetable's stops. Since 2026-12-27, 25 route variants on lines 3, 6, 8, 12, C3, C5, and C6 also leave out loops of 200 to 2,180 m that no bus drove on 2026-12-21 to 26: there the API's shape turns off the road to touch a stop a few meters from the bus's lane. Their stops stay, at most 24 m from the line. Since 2026-12-30, 21 variants on lines 1, 2, 3, 4, 7, 10, 12, 1A, 8A, and C2 follow the road that buses drove on each of those days, drawn from the positions of all lines. The operator has since redrawn two other variants the same way.
- The source has no trip ids, so realtime trips are inferred from position and delay. Against buses seen leaving a terminal, the trip is right 93 to 95% of the time (2026-12-22 to 2026-12-28, the days used to build and check it). Delays are predicted from the measured time between consecutive stops, the time of day, and recent traffic. A bus running about one headway late can alternate between two departures.

## Updates

A GitHub Actions workflow (`.github/workflows/update.yml`) runs every day at 13:15 UTC (GitHub starts it hours later), before Transitous fetches feeds for its nightly import:

1. `src/update.py` keeps `data/`, a compact copy of the API responses, current. Each run fetches every line's timetable for the next 10 days and for one day in 21 of the rest, probes past the last served date, and rescans a line on every date when its timetable changes. Pass times are rechecked for one service in 28. About 650 requests, 0.55 s apart.
2. `src/build_gtfs.py` builds the zip. `src/services.py` turns the per-date timetables into GTFS services.
3. When the service differs from the published zip (`src/compare.py`), or the published feed starts more than 28 days earlier, `src/qa.py` checks the zip (every line and date against the API, MobilityData validator without errors, Transitous's `gtfsclean` dropping no trips), and the workflow commits and deploys it.

The realtime server checks for a new zip every 15 minutes and restarts with it (`deploy/`). Trip ids are line, trayecto, and API service id, so they change only when the API's timetables do.

Locally (`pip install -r requirements.txt` is needed for the realtime scripts only):

```
python src/update.py            # --full rescans every date and service (about 2 hours)
python src/build_gtfs.py        # out/gtfs.zip
python src/qa.py out/gtfs.zip --validator gtfs-validator-cli.jar --gtfsclean gtfsclean
python src/rt_live.py 8090      # realtime server, polls every 5 s
python src/check_rt.py          # live feeds against the published zip and against each other
python src/holiday_check.py rec/vehicles-2026-12-25.jsonl   # which timetable the buses ran
python src/holiday_log.py 2026-12-25                       # API, feed, recorded buses, and the official app on a special day
python src/bench.py prepare 2026-12-22 --history 2026-12-21 && python src/bench.py run 2026-12-22   # predictions and trips, scored
python src/place_eval.py 2026-12-22 8 9.5 2026-12-21         # published bus positions against the real ones
python src/eta_eval.py 2026-12-22                             # app and live predictions against passes
STELA_HOME=. python src/restart_test.py 2026-12-22 2026-12-21  # realtime server restarts without losing buses
STELA_HOME=. python src/listen_test.py                         # a request sent during a restart is answered
STELA_HOME=. python src/poll_test.py                           # one unreadable bus does not cost the others their positions
```

The realtime server predicts from the time buses took between stops (`src/predict.py`, `src/forecast.py`), learned from the positions it records. It saves its state so that a restart continues where it stopped; `rt_live.py --warm` builds that state for new code while the old code still serves, and with `deploy/stela-gtfs-rt.socket` requests wait during a restart instead of failing. `bench.py`, `eta_eval.py` and `restart_test.py` need recordings under `rec/`. `progress.py` scores earlier versions of the code on the same questions, for the chart of the benchmark page.

`gtfs_parts/` holds the fares and the holiday list.
