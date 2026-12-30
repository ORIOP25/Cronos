from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.config import settings
from app.models import Base

DATABASE_URL_KEY = "sqlalchemy.url"

config = context.config
configured_url = config.get_main_option(DATABASE_URL_KEY) or settings.MIGRATION_DATABASE_URL
if configured_url is None:
    raise RuntimeError("MIGRATION_DATABASE_URL is required for Alembic")
# A URL without a driver would take the default of SQLAlchemy, which is not installed.
migration_url = str(configured_url).replace("postgresql://", "postgresql+psycopg2://", 1)
config.set_main_option(DATABASE_URL_KEY, migration_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Importing app.models registers every model on Base.metadata.
target_metadata = Base.metadata


def include_object(object_, name, type_, reflected, compare_to):
    """Ignore migration-only native tenant constraints during drift checks."""
    if (
        reflected
        and compare_to is None
        and type_
        in {
            "foreign_key_constraint",
            "unique_constraint",
        }
    ):
        return not ((name or "").endswith("_org") or (name or "").endswith("_org_id"))
    return True


def run_migrations_offline() -> None:
    """Emit SQL without connecting to the database."""
    url = config.get_main_option(DATABASE_URL_KEY)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and apply the migrations."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
