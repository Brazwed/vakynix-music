import asyncpg
import asyncio
import os
import logging
import ssl
from urllib.parse import urlparse, parse_qsl

logger = logging.getLogger("VakynixBot")

_pool = None
_pool_lock = asyncio.Lock()


_SSL_OFF = {"0", "false", "no", "off", "disable"}
_SSL_REQUIRE = {"1", "true", "yes", "on", "require"}
_SSL_VERIFY_CA = {"verify-ca", "verify_ca"}
_SSL_VERIFY_FULL = {"verify-full", "verify_full", "verify"}
_SSL_URL_VERIFY_FULL = {"verify-full", "verify_full"}
_SSL_VERIFIED = _SSL_VERIFY_CA | _SSL_VERIFY_FULL
_SSL_WEAK = {"prefer", "allow"}


class SSLConfigurationError(RuntimeError):
    pass


def _make_require_context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _make_verified_context(cafile: str, check_hostname: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.check_hostname = check_hostname
    return ctx


def _resolve_ssl_ca_file(source: str) -> str | None:
    if source == "filho":
        return os.getenv("FILHO_DB_SSL_CA_FILE", "").strip() or None
    return os.getenv("DB_SSL_CA_FILE", "").strip() or None


def _ssl_ca_env_name(source: str) -> str:
    return "FILHO_DB_SSL_CA_FILE" if source == "filho" else "DB_SSL_CA_FILE"


def _db_url_sslmode(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except (ValueError, AttributeError, TypeError):
        return None
    params = parse_qsl(parsed.query, keep_blank_values=True)
    seen: list[str] = []
    for key, value in params:
        if key.lower() == "sslmode":
            seen.append(value.strip().lower())
    if not seen:
        return None
    if len(seen) > 1:
        raise SSLConfigurationError("sslmode appears multiple times in database URL")
    return seen[0]


def _resolve_explicit_ssl_mode(source: str) -> tuple[str, str, str]:
    db_ssl = os.getenv("DB_SSL", "").strip().lower()
    if db_ssl:
        return db_ssl, "main", "DB_SSL"
    if source == "filho":
        filho_ssl = os.getenv("FILHO_DB_SSL", "").strip().lower()
        if filho_ssl:
            return filho_ssl, "filho", "FILHO_DB_SSL"
    return "", source, ""


def _resolve_ssl_mode(url: str, source: str = "main") -> bool | ssl.SSLContext:
    """Determine the ``ssl`` argument for ``asyncpg.create_pool``.

    Resolution order:
    1. ``DB_SSL`` env var (``0/false/no/disable`` -> off; ``1/true/yes/require``
       -> TLS without CA verification; ``verify-ca`` -> verify CA only;
       ``verify-full``/``verify`` -> verify CA + hostname; ``prefer``/``allow``
       -> rejected as invalid).
    2. ``sslmode`` query parameter in ``DATABASE_URL``
       (``disable`` -> off; ``verify-ca``/``verify-full`` -> verify with
       CA file; ``require`` -> TLS without CA verification; ``prefer``/``allow``
       -> rejected as invalid; duplicate -> rejected as ambiguous).
    3. Default: off (preserves prior dev behavior; production must opt in
       via env or URL).

    For ``verify-ca`` and ``verify-full``, ``DB_SSL_CA_FILE`` (or
    ``FILHO_DB_SSL_CA_FILE`` for child connections) must be set and point
    to a PEM file.  If the CA file is missing, ``SSLConfigurationError``
    is raised.

    ``sslrootcert``/``sslcert``/``sslkey`` in the DSN are not supported;
    use ``DB_SSL_CA_FILE``/``FILHO_DB_SSL_CA_FILE`` instead.

    ``source`` must be ``"main"`` when resolving for ``DATABASE_URL`` or
    ``"filho"`` when resolving for ``FILHO_DB_URL``.  It determines which
    CA file env var to consult.
    """
    explicit, ca_source, ssl_env_name = _resolve_explicit_ssl_mode(source)

    if explicit in _SSL_OFF:
        return False

    if explicit in _SSL_VERIFIED:
        cafile = _resolve_ssl_ca_file(ca_source)
        if not cafile:
            raise SSLConfigurationError(
                f"{ssl_env_name}={explicit} requires {_ssl_ca_env_name(ca_source)} to be set"
            )
        check_hostname = explicit in _SSL_VERIFY_FULL
        return _make_verified_context(cafile, check_hostname)

    if explicit in _SSL_REQUIRE:
        return _make_require_context()

    if explicit:
        raise SSLConfigurationError(f"{ssl_env_name} has invalid SSL mode")

    sslmode = _db_url_sslmode(url)
    if sslmode is None:
        return False
    if sslmode == "disable":
        return False
    if sslmode in _SSL_VERIFY_CA or sslmode in _SSL_URL_VERIFY_FULL:
        cafile = _resolve_ssl_ca_file(source)
        if not cafile:
            raise SSLConfigurationError(
                f"sslmode=verify-ca/verify-full in URL requires {_ssl_ca_env_name(source)} to be set"
            )
        check_hostname = sslmode in _SSL_URL_VERIFY_FULL
        return _make_verified_context(cafile, check_hostname)
    if sslmode == "require":
        return _make_require_context()
    raise SSLConfigurationError("sslmode in database URL is invalid")


async def get_pool():
    global _pool
    if _pool is not None:
        return _pool
    async with _pool_lock:
        if _pool is not None:
            return _pool
        url = os.getenv("DATABASE_URL") or os.getenv("FILHO_DB_URL")
        if not url:
            raise RuntimeError("DATABASE_URL/FILHO_DB_URL não configurada no .env")
        source = "filho" if not os.getenv("DATABASE_URL") and os.getenv("FILHO_DB_URL") else "main"
        ssl_setting = _resolve_ssl_mode(url, source=source)
        if ssl_setting is False:
            logger.info("PostgreSQL connection sem SSL (DB_SSL off / sslmode=disable)")
        elif isinstance(ssl_setting, ssl.SSLContext):
            if ssl_setting.check_hostname:
                logger.info("PostgreSQL connection com SSL (verify-full)")
            elif ssl_setting.verify_mode == ssl.CERT_REQUIRED:
                logger.info("PostgreSQL connection com SSL (verify-ca)")
            else:
                logger.info("PostgreSQL connection com SSL (require / sem verificacao de certificado)")
        else:
            logger.info("PostgreSQL connection com SSL (modo desconhecido)")
        _pool = await asyncpg.create_pool(
            url, min_size=2, max_size=30, ssl=ssl_setting
        )
        logger.info("Connection pool PostgreSQL criado")
    return _pool


async def close_pool():
    global _pool
    if _pool:
        await _pool.close()
        _pool = None
        logger.info("🛑 Connection pool PostgreSQL fechado")
