from sqlalchemy.engine.url import URL, make_url

SUPPORTED_DATABASE_SCHEMES = frozenset(
    {
        "postgresql",
        "postgres",
        "postgresql+psycopg",
    }
)
NORMALIZED_DRIVER = "postgresql+psycopg"


def normalize_database_url(raw_url: str) -> str:
    """Convert a PostgreSQL URL to the SQLAlchemy psycopg driver.

    Accepts ``postgresql://``, ``postgres://``, and ``postgresql+psycopg://``.
    Credentials, percent-encoding, hosts, and query parameters are preserved.
    """
    stripped = raw_url.strip()
    if not stripped:
        raise ValueError("DATABASE_URL must not be empty")

    try:
        url = make_url(stripped)
    except Exception as exc:
        raise ValueError("DATABASE_URL is not a valid database URL") from exc

    if url.drivername not in SUPPORTED_DATABASE_SCHEMES:
        raise ValueError(
            f"DATABASE_URL scheme {url.drivername!r} is not supported. "
            "Use postgresql://, postgres://, or postgresql+psycopg://."
        )

    if url.drivername != NORMALIZED_DRIVER:
        url = url.set(drivername=NORMALIZED_DRIVER)

    return url.render_as_string(hide_password=False)


def database_url_for_engine(raw_url: str) -> URL:
    """Return a SQLAlchemy URL with driver set and SSL query keys removed.

    ``DATABASE_SSL_MODE`` is applied via connect args so a query parameter
    cannot silently override production SSL policy.
    """
    normalized = normalize_database_url(raw_url)
    url = make_url(normalized)
    query = dict(url.query)
    query.pop("sslmode", None)
    query.pop("ssl", None)
    return url.set(query=query)
