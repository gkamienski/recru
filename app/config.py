from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    ollama_base_url: str
    ollama_model: str
    matcher_ollama_model: str
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    solid_jobs_campaign: str = "recruflow"
    batch_scoring_limit: int = 50
    scoring_max_concurrency: int = 5
    scoring_job_interval_seconds: int = 60
    detail_retry_job_interval_seconds: int = 300
    detail_retry_min_age_seconds: int = 1800
    detail_retry_max_attempts: int = 5
    # False = connectors fetch directly from this machine's IP instead of via the free-proxy
    # pool (the pool can be empty for long stretches, which zeroes every source's fetch).
    # Pracuj.pl is proxy-only and still needs the pool.
    proxy_pool_enabled: bool = True
    proxy_pool_target_size: int = 5
    proxy_pool_topup_interval_seconds: int = 120
    app_env: str = "development"
    log_level: str = "INFO"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_allow_origin: str = "http://localhost:5173"
    # Empty = disabled. docker-compose.yml sets it for the api service only, so tests never
    # pick up a developer's personal profile file.
    default_profile_path: str = ""
    # JSON list of companies whose ATS career boards the `company_careers` connector reads
    # (see app/connectors/company_careers.py). Empty = connector fetches nothing.
    company_careers_path: str = ""
    # How often the scheduler re-runs company discovery (app/connectors/discover_companies.py)
    # to add new companies to `company_careers_path`. <= 0 disables the job; it also does
    # nothing while `company_careers_path` is empty (as in tests).
    company_discovery_interval_seconds: int = 7200
    # Most companies one scheduled discovery run may add, and whether it also matches the
    # profile's skills in job descriptions (finds more companies, takes much longer).
    company_discovery_max_new: int = 100
    company_discovery_match_descriptions: bool = False
    # Job-board offers first posted more than this many days ago count as expired: hidden
    # from the offer list by default and never scored. <= 0 disables the age rule; the default
    # is off so tests with fixed historical dates are unaffected, and docker-compose.yml turns
    # it on (30) for the real stack.
    offer_max_age_days: int = 0
    # An offer marked applied (or a repost of it, see app/ingestion/repost.py) stays out of the
    # main offer list for this many days after `Offer.applied_at`, then shows up again so it
    # can be applied to afresh. <= 0 keeps applied offers out of the main list for good.
    applied_cooldown_days: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()
