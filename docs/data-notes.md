# Data notes (checked on December 5, 2026)

The Track 3 datasets come from Hugging Face `autogluon/chronos_datasets` (named in the resource pack).
The facts below were read from that source through the Hugging Face dataset API. Check them again on
the ClickHouse copy before relying on them.

| Table | Time range | Where | Series | Notes |
|---|---|---|---|---|
| `ercot_hourly` | 2004-01-01 01:00 to 2021-09-01 00:00, hourly | Texas, 8 ERCOT weather zones | 8 | Zones: `COAST`, `EAST`, `FAR_WEST`, `NORTH`, `NORTH_C`, `SOUTHERN`, `SOUTH_C`, `WEST`. 154,872 hours per zone. |
| `solar_1h` | 2006 only, hourly | United States | 5,166 | Has `latitude`, `longitude`, `capacity_mw` and a state label in `subset`. 112 plants are in Texas (`tx-pv-2006`: 56, `tx-east-pv-2006`: 56). Source: NREL Solar Power Data for Integration Studies. |
| `wind_farms_hourly` | 2019-08-01 to 2020-07-31, hourly | Australia | 337 | No location columns. Source: Monash forecasting archive (AEMO data). Some farms have long gaps. |
| `electricity_15min` | 2012-01-01 to 2015-01-01, 15 min | Portugal | 370 | Series ids `MT_001` ... Source: UCI ElectricityLoadDiagrams20112014. Not loaded by this project. |
| `weatherbench_hourly_*` | 1979-01-01 to 2018-12-31, hourly | Global grid, 5.625 degrees | 14 variables | About 2 to 3 grid points fall inside Texas. Not loaded by this project yet. |

## What this means for the project

- **Load, solar and wind do not describe the same place and time.** Solar is a 2006 US dataset, wind is
  a 2019-2020 Australian dataset, load is Texas 2004-2021. This project therefore never subtracts
  solar or wind from the Texas load. Each dataset can only be forecast and backtested on its own.
- **Only Texas in 2006** has load, solar (112 plants) and weather that line up in place and time.
- **Weather covariates** from WeatherBench stop at the end of 2018 and are coarse. A backtest with
  weather has to sit in 2018 or earlier. In a backtest the "known future" weather is the observed
  weather, which is a perfect weather forecast and flatters the result: report it next to the run
  without weather.
- **Timestamps** are stored exactly as the source gives them (naive local hours) and labelled UTC, so
  no time-zone or daylight-saving conversion is applied anywhere.
