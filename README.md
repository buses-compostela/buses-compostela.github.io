# STELA GTFS (unofficial)

GTFS and GTFS-Realtime for the urban buses of Santiago de Compostela (STELA), built from the data behind the STELA Bus app. A stopgap until the Concello publishes its own feeds.

| Feed | URL |
|---|---|
| GTFS | https://buses-compostela.github.io/gtfs.zip |
| Vehicle positions | https://manueldeprada.com/stela-gtfs-rt/vehicle-positions.pb |
| Trip updates | https://manueldeprada.com/stela-gtfs-rt/trip-updates.pb |

Both realtime feeds also exist as `.json`, and `/health` reports status.

## Licence

- **Data:** CC BY-SA 4.0. Clause 5.2.1.5 of the technical specification of contract CON2025000075 (page 27 of [the PDF](https://buses-compostela.github.io/docs/PPT_CON2025000075_castellano.pdf), machine-translated copy; [original on the tender platform](https://contrataciondelestado.es/wps/poc?uri=deeplink:detalle_licitacion&idEvl=Qok7U4Fd%2BQaFQ%2FlhRK79lA%3D%3D)) requires the service data and its API to be published under that licence. Credit: Concello de Santiago de Compostela, STELA.
- **Code:** MIT.

## Limits

- Unofficial. Not published by the Concello or the operator.
- Timetables run 2026-12-21 to 2027-12-31, the last date the API serves. They come from the API on sampled dates, with a summer timetable (July and August) on lines 1, 5, 6, 8, C1, C2, and C4. Line 8 follows the school calendar. The API has no holiday timetables, so holidays use the weekday timetable. Times are minutes in the source; stops after the first get +30 s.
- Fares cover five products. Line 2 (airport) has its own fare, which is not published, so it is left out. There is no accessibility data.
- The source has no trip ids, so realtime trips are inferred from position and delay. A check against buses seen leaving a terminal found the right trip 97% of the time (one afternoon, about 25 buses). Delays are estimates.

## Rebuild

About an hour of API requests, 0.3 to 0.6 s apart.

```
pip install gtfs-realtime-bindings
python src/fetch_static.py && python src/fetch_week.py 2026-12-22 2026-12-22
python src/fetch_week.py 2027-01-11 2027-01-17 && python src/fetch_week.py 2027-07-12 2027-07-18
python src/fetch_trayectos.py && python src/fetch_itinerarios.py && python src/fetch_horaspaso.py
python src/build_gtfs.py        # out/gtfs.zip
python src/check_calendar.py out/gtfs.zip   # one timetable per line and day
python src/rt_live.py 8090      # realtime server, polls every 5 s
python src/check_rt.py          # live trip updates against the published zip
```

`gtfs_parts/` holds the calendar, transfers, and fares used by the build.
