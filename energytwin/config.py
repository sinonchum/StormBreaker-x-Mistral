"""Central configuration. Every value can be overridden with an environment variable (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # .env is optional
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
except Exception:  # pragma: no cover
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_float(name: str, default: float) -> float:
    raw = _env(name)
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw else default


# Zone metadata. Coordinates are a representative city per ERCOT weather zone, used only to
# place the zone in the 3D twin (and to fetch weather for it when weather covariates are loaded).
ZONES: dict[str, dict] = {
    "COAST": {"name": "Coast", "lat": 29.76, "lon": -95.37},
    "EAST": {"name": "East", "lat": 32.35, "lon": -95.30},
    "FAR_WEST": {"name": "Far West", "lat": 31.99, "lon": -102.08},
    "NORTH": {"name": "North", "lat": 33.91, "lon": -98.49},
    "NORTH_C": {"name": "North Central", "lat": 32.78, "lon": -96.80},
    "SOUTHERN": {"name": "Southern", "lat": 27.80, "lon": -97.40},
    "SOUTH_C": {"name": "South Central", "lat": 29.42, "lon": -98.49},
    "WEST": {"name": "West", "lat": 32.45, "lon": -99.73},
}

# Quantile levels stored for every forecast step (all are native Timestral levels).
QUANTILES: tuple[float, ...] = (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
QUANTILE_COLUMNS: tuple[str, ...] = ("q05", "q10", "q25", "q50", "q75", "q90", "q95")


@dataclass(frozen=True)
class Settings:
    # --- ClickHouse -------------------------------------------------------------------------
    # Leave CLICKHOUSE_HOST empty to use an embedded local ClickHouse (chDB) for development.
    ch_host: str = field(default_factory=lambda: _env("CLICKHOUSE_HOST"))
    ch_port: int = field(default_factory=lambda: _env_int("CLICKHOUSE_PORT", 8443))
    ch_user: str = field(default_factory=lambda: _env("CLICKHOUSE_USER", "default"))
    ch_password: str = field(default_factory=lambda: _env("CLICKHOUSE_PASSWORD"))
    ch_secure: bool = field(default_factory=lambda: _env("CLICKHOUSE_SECURE", "true").lower() != "false")
    ch_database: str = field(default_factory=lambda: _env("CLICKHOUSE_DATABASE", "energytwin"))
    chdb_path: str = field(default_factory=lambda: _env("CHDB_PATH", ".chdb"))

    # --- Source table (names follow autogluon/chronos_datasets, long format) -------------------
    ercot_table: str = field(default_factory=lambda: _env("ERCOT_TABLE", "ercot_hourly"))
    col_id: str = field(default_factory=lambda: _env("ERCOT_COL_ID", "zone"))
    col_ts: str = field(default_factory=lambda: _env("ERCOT_COL_TS", "ts"))
    col_value: str = field(default_factory=lambda: _env("ERCOT_COL_VALUE", "load_mw"))

    # --- Timestral ------------------------------------------------------------------------------
    timestral_model: str = field(default_factory=lambda: _env("TIMESTRAL_MODEL", "mistralai/Timestral-209M"))
    context_hours: int = field(default_factory=lambda: _env_int("CONTEXT_HOURS", 8760))
    horizon_hours: int = field(default_factory=lambda: _env_int("HORIZON_HOURS", 168))

    # --- Mistral ----------------------------------------------------------------------------------
    mistral_api_key: str = field(default_factory=lambda: _env("MISTRAL_API_KEY"))
    orchestrator_model: str = field(default_factory=lambda: _env("MISTRAL_ORCHESTRATOR_MODEL", "mistral-large-4-0"))
    subagent_model: str = field(default_factory=lambda: _env("MISTRAL_SUBAGENT_MODEL", "mistral-small-latest"))
    # Large 4 reasons before it answers and accepts low / medium / high. Left unset it behaved like
    # "high" here: about 20,000 hidden output tokens and two minutes for one short briefing.
    reasoning_effort: str = field(default_factory=lambda: _env("MISTRAL_REASONING_EFFORT", "low"))
    # USD per million tokens, used for the per-run cost. Large 4 list price on 2026-12-05.
    price_in_per_m: float = field(default_factory=lambda: _env_float("MISTRAL_PRICE_IN_PER_M", 0.7))
    price_out_per_m: float = field(default_factory=lambda: _env_float("MISTRAL_PRICE_OUT_PER_M", 2.1))

    # --- Langfuse (the SDK reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL) ----
    langfuse_public_key: str = field(default_factory=lambda: _env("LANGFUSE_PUBLIC_KEY"))
    langfuse_secret_key: str = field(default_factory=lambda: _env("LANGFUSE_SECRET_KEY"))
    langfuse_base_url: str = field(default_factory=lambda: _env("LANGFUSE_BASE_URL", "https://cloud.langfuse.com"))
    # Public Mapbox token for the solar map page. Empty hides the basemap; plant data still loads.
    mapbox_token: str = field(default_factory=lambda: _env("MAPBOX_ACCESS_TOKEN"))

    # --- Critic thresholds --------------------------------------------------------------------------
    # Design peak = the highest hourly load the zone has served up to the forecast origin (its record).
    # It is a proxy for the zone's operating limit: we have no real capacity data. A forecast above it
    # means "this week may go beyond anything this zone has served before", which a human must look at.
    # DESIGN_PEAK_QUANTILE below 1 and DESIGN_WINDOW_DAYS above 0 make the proxy stricter or more recent.
    design_peak_quantile: float = field(default_factory=lambda: _env_float("DESIGN_PEAK_QUANTILE", 1.0))
    design_window_days: int = field(default_factory=lambda: _env_int("DESIGN_WINDOW_DAYS", 0))
    warn_fraction: float = field(default_factory=lambda: _env_float("WARN_FRACTION", 0.95))
    max_risk_actions_per_zone: int = field(default_factory=lambda: _env_int("MAX_RISK_ACTIONS_PER_ZONE", 8))
    max_relative_spread: float = field(default_factory=lambda: _env_float("MAX_RELATIVE_SPREAD", 0.35))
    min_backtest_coverage: float = field(default_factory=lambda: _env_float("MIN_BACKTEST_COVERAGE", 0.60))
    max_line_loading_pct: float = field(default_factory=lambda: _env_float("MAX_LINE_LOADING_PCT", 90.0))
    vm_min_pu: float = field(default_factory=lambda: _env_float("VM_MIN_PU", 0.95))
    vm_max_pu: float = field(default_factory=lambda: _env_float("VM_MAX_PU", 1.05))
    # The representative feeder reaches its first limit when every zone is this far above its design peak.
    feeder_headroom: float = field(default_factory=lambda: _env_float("FEEDER_HEADROOM", 0.02))
    maintenance_hours: int = field(default_factory=lambda: _env_int("MAINTENANCE_HOURS", 6))

    @property
    def model_size(self) -> str:
        return self.timestral_model.rsplit("-", 1)[-1]

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key)

    @property
    def mistral_enabled(self) -> bool:
        return bool(self.mistral_api_key)


def get_settings() -> Settings:
    return Settings()
