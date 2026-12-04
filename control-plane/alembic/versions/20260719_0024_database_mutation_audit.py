"""Add database-level mutation audit staging and trigger coverage.

Revision ID: 20260719_0024
Revises: 20260719_0023
Create Date: 2026-07-19
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision: str = "20260719_0024"
down_revision: str | None = "20260719_0023"
branch_labels = None
depends_on = None


ROW_CAPTURE_TRIGGER = "security_audit_row_capture"
TRUNCATE_REJECT_TRIGGER = "security_audit_truncate_reject"
STAGE_PROTECT_TRIGGER = "security_audit_stage_protect"


def _stage_id_type() -> sa.types.TypeEngine:
    # SQLite only autoincrements an INTEGER PRIMARY KEY. PostgreSQL compiles the
    # default BigInteger branch to BIGSERIAL for this primary key.
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _create_postgresql_functions() -> None:
    op.execute(
        r"""
        CREATE FUNCTION public.security_audit_redact_jsonb(
            input_value jsonb,
            input_depth integer DEFAULT 0
        )
        RETURNS jsonb
        LANGUAGE plpgsql
        IMMUTABLE
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            value_kind text;
            output_value jsonb;
            object_key text;
            object_value jsonb;
            safe_value jsonb;
            parsed_value jsonb;
            scalar_text text;
            array_value jsonb;
            object_count bigint;
        BEGIN
            IF input_value IS NULL THEN
                RETURN 'null'::jsonb;
            END IF;
            IF input_depth > 12 THEN
                RETURN pg_catalog.to_jsonb('[DEPTH_LIMIT]'::text);
            END IF;

            value_kind := pg_catalog.jsonb_typeof(input_value);
            IF value_kind = 'object' THEN
                output_value := '{}'::jsonb;
                SELECT pg_catalog.count(*)
                INTO object_count
                FROM pg_catalog.jsonb_object_keys(input_value);

                FOR object_key, object_value IN
                    SELECT item.key, item.value
                    FROM pg_catalog.jsonb_each(input_value) AS item
                    ORDER BY item.key
                    LIMIT 256
                LOOP
                    IF object_key ~* '(authorization|cookie|credential|digest|error|key|message|password|passwd|payload|result|secret|token|cipher|hash)' THEN
                        safe_value := pg_catalog.to_jsonb('[REDACTED]'::text);
                    ELSIF pg_catalog.lower(object_key) LIKE '%\_json' ESCAPE '\'
                          AND pg_catalog.jsonb_typeof(object_value) = 'string' THEN
                        BEGIN
                            parsed_value := (object_value #>> '{}')::jsonb;
                            safe_value := public.security_audit_redact_jsonb(
                                parsed_value,
                                input_depth + 1
                            );
                        EXCEPTION WHEN OTHERS THEN
                            safe_value := public.security_audit_redact_jsonb(
                                object_value,
                                input_depth + 1
                            );
                        END;
                    ELSE
                        safe_value := public.security_audit_redact_jsonb(
                            object_value,
                            input_depth + 1
                        );
                    END IF;
                    output_value := output_value || pg_catalog.jsonb_build_object(
                        pg_catalog.left(object_key, 128),
                        safe_value
                    );
                END LOOP;
                IF object_count > 256 THEN
                    output_value := output_value
                        || pg_catalog.jsonb_build_object('[TRUNCATED]', true);
                END IF;
                RETURN output_value;
            ELSIF value_kind = 'array' THEN
                output_value := '[]'::jsonb;
                FOR array_value IN
                    SELECT item.value
                    FROM pg_catalog.jsonb_array_elements(input_value)
                         WITH ORDINALITY AS item(value, ordinal)
                    ORDER BY item.ordinal
                    LIMIT 256
                LOOP
                    output_value := output_value || pg_catalog.jsonb_build_array(
                        public.security_audit_redact_jsonb(
                            array_value,
                            input_depth + 1
                        )
                    );
                END LOOP;
                IF pg_catalog.jsonb_array_length(input_value) > 256 THEN
                    output_value := output_value
                        || pg_catalog.jsonb_build_array('[TRUNCATED]'::text);
                END IF;
                RETURN output_value;
            ELSIF value_kind = 'string' THEN
                scalar_text := input_value #>> '{}';
                IF pg_catalog.char_length(scalar_text) > 4096 THEN
                    scalar_text := pg_catalog.left(scalar_text, 4096) || '[TRUNCATED]';
                END IF;
                RETURN pg_catalog.to_jsonb(scalar_text);
            ELSIF value_kind IN ('number', 'boolean', 'null') THEN
                RETURN input_value;
            END IF;
            RETURN pg_catalog.to_jsonb('[UNSUPPORTED_JSON]'::text);
        END;
        $function$
        """
    )

    op.execute(
        r"""
        CREATE FUNCTION public.security_audit_capture_database_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            raw_before jsonb := 'null'::jsonb;
            raw_after jsonb := 'null'::jsonb;
            identity_source jsonb;
            row_identity jsonb := '{}'::jsonb;
            argument_index integer;
            previous_internal_marker text;
        BEGIN
            IF TG_TABLE_SCHEMA <> 'public'
               OR TG_TABLE_NAME IN ('alembic_version', 'oidc_login_transactions')
               OR TG_TABLE_NAME LIKE 'security_audit_%' THEN
                RAISE EXCEPTION 'database audit capture invoked for excluded table %.%',
                    TG_TABLE_SCHEMA, TG_TABLE_NAME;
            END IF;

            IF TG_OP = 'INSERT' THEN
                raw_after := pg_catalog.to_jsonb(NEW);
                identity_source := raw_after;
            ELSIF TG_OP = 'UPDATE' THEN
                raw_before := pg_catalog.to_jsonb(OLD);
                raw_after := pg_catalog.to_jsonb(NEW);
                identity_source := raw_after;
            ELSIF TG_OP = 'DELETE' THEN
                raw_before := pg_catalog.to_jsonb(OLD);
                identity_source := raw_before;
            ELSE
                RAISE EXCEPTION 'unsupported database audit operation %', TG_OP;
            END IF;

            IF TG_NARGS = 0 THEN
                RAISE EXCEPTION 'audited table %.% has no primary-key trigger arguments',
                    TG_TABLE_SCHEMA, TG_TABLE_NAME;
            END IF;
            FOR argument_index IN 0..TG_NARGS - 1 LOOP
                row_identity := row_identity || pg_catalog.jsonb_build_object(
                    TG_ARGV[argument_index],
                    identity_source -> TG_ARGV[argument_index]
                );
            END LOOP;

            previous_internal_marker := pg_catalog.current_setting(
                'vpsaggregation.audit.internal_stage_write',
                true
            );
            PERFORM pg_catalog.set_config(
                'vpsaggregation.audit.internal_stage_write',
                'capture',
                true
            );

            INSERT INTO public.security_audit_database_mutations (
                database_transaction_id,
                statement_at,
                occurred_at,
                schema_name,
                table_name,
                operation,
                row_identity_json,
                before_json,
                after_json,
                database_principal_id,
                database_session_user,
                database_current_user,
                backend_pid,
                claimed_application_principal_id,
                claimed_auth_method,
                claimed_session_id,
                claimed_roles_json,
                request_id,
                http_method,
                http_path,
                trigger_depth,
                audit_id,
                chained_at
            ) VALUES (
                pg_catalog.txid_current(),
                pg_catalog.statement_timestamp(),
                pg_catalog.clock_timestamp(),
                TG_TABLE_SCHEMA,
                TG_TABLE_NAME,
                pg_catalog.lower(TG_OP),
                public.security_audit_redact_jsonb(row_identity, 0)::text,
                public.security_audit_redact_jsonb(raw_before, 0)::text,
                public.security_audit_redact_jsonb(raw_after, 0)::text,
                pg_catalog.left('postgresql_role:' || SESSION_USER, 192),
                pg_catalog.left(SESSION_USER::text, 192),
                pg_catalog.left(CURRENT_USER::text, 192),
                pg_catalog.pg_backend_pid(),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.principal_id', true
                ), 192), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.auth_method', true
                ), 32), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.session_id', true
                ), 128), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.roles_json', true
                ), 16384), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.request_id', true
                ), 128), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.http_method', true
                ), 8), ''),
                NULLIF(pg_catalog.left(pg_catalog.current_setting(
                    'vpsaggregation.audit.http_path', true
                ), 512), ''),
                pg_catalog.pg_trigger_depth(),
                NULL,
                NULL
            );

            PERFORM pg_catalog.set_config(
                'vpsaggregation.audit.internal_stage_write',
                COALESCE(previous_internal_marker, ''),
                true
            );
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )

    op.execute(
        r"""
        CREATE FUNCTION public.security_audit_protect_database_mutation_stage()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF pg_catalog.pg_trigger_depth() > 1
                   AND pg_catalog.current_setting(
                       'vpsaggregation.audit.internal_stage_write', true
                   ) = 'capture' THEN
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'direct security audit staging INSERT is forbidden';
            ELSIF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'security audit staging DELETE is forbidden';
            ELSIF TG_OP = 'UPDATE' THEN
                IF (pg_catalog.to_jsonb(NEW) - ARRAY['audit_id', 'chained_at'])
                       IS DISTINCT FROM
                   (pg_catalog.to_jsonb(OLD) - ARRAY['audit_id', 'chained_at']) THEN
                    RAISE EXCEPTION 'security audit staging evidence is immutable';
                END IF;
                IF OLD.audit_id IS NOT NULL OR OLD.chained_at IS NOT NULL
                   OR NEW.audit_id IS NULL OR NEW.chained_at IS NULL THEN
                    RAISE EXCEPTION 'security audit staging may be chained exactly once';
                END IF;
                PERFORM 1
                FROM public.security_audit_entries AS entry
                WHERE entry.audit_id = NEW.audit_id
                  AND entry.source_stage_id = OLD.stage_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'security audit staging chain link is invalid';
                END IF;
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'unsupported security audit staging operation %', TG_OP;
        END;
        $function$
        """
    )

    op.execute(
        r"""
        CREATE FUNCTION public.security_audit_reject_truncate()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RAISE EXCEPTION 'TRUNCATE is forbidden on audited table %.%',
                TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END;
        $function$
        """
    )

    op.execute(
        rf"""
        CREATE FUNCTION public.security_audit_install_triggers()
        RETURNS void
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            audited_table record;
            primary_key_arguments text;
        BEGIN
            FOR audited_table IN
                SELECT namespace.nspname AS schema_name,
                       relation.relname AS table_name,
                       relation.oid AS relation_oid,
                       relation.relispartition AS is_partition
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p')
                ORDER BY relation.relname
            LOOP
                IF audited_table.table_name NOT IN (
                    'alembic_version',
                    'oidc_login_transactions'
                ) THEN
                    EXECUTE pg_catalog.format(
                        'DROP TRIGGER IF EXISTS %I ON %I.%I',
                        '{TRUNCATE_REJECT_TRIGGER}',
                        audited_table.schema_name,
                        audited_table.table_name
                    );
                    EXECUTE pg_catalog.format(
                        'CREATE TRIGGER %I BEFORE TRUNCATE ON %I.%I '
                        'FOR EACH STATEMENT EXECUTE FUNCTION '
                        'public.security_audit_reject_truncate()',
                        '{TRUNCATE_REJECT_TRIGGER}',
                        audited_table.schema_name,
                        audited_table.table_name
                    );
                    EXECUTE pg_catalog.format(
                        'ALTER TABLE %I.%I ENABLE ALWAYS TRIGGER %I',
                        audited_table.schema_name,
                        audited_table.table_name,
                        '{TRUNCATE_REJECT_TRIGGER}'
                    );
                END IF;

                IF audited_table.table_name NOT IN (
                    'alembic_version',
                    'oidc_login_transactions'
                )
                   AND audited_table.table_name NOT LIKE 'security_audit_%'
                   AND NOT audited_table.is_partition THEN
                    SELECT pg_catalog.string_agg(
                               pg_catalog.format('%L', attribute.attname),
                               ', ' ORDER BY key_attribute.ordinality
                           )
                    INTO primary_key_arguments
                    FROM pg_catalog.pg_index AS primary_index
                    CROSS JOIN LATERAL pg_catalog.unnest(primary_index.indkey)
                        WITH ORDINALITY AS key_attribute(attribute_number, ordinality)
                    JOIN pg_catalog.pg_attribute AS attribute
                      ON attribute.attrelid = primary_index.indrelid
                     AND attribute.attnum = key_attribute.attribute_number
                    WHERE primary_index.indrelid = audited_table.relation_oid
                      AND primary_index.indisprimary;

                    IF primary_key_arguments IS NULL THEN
                        RAISE EXCEPTION 'audited table %.% must have a primary key',
                            audited_table.schema_name, audited_table.table_name;
                    END IF;
                    EXECUTE pg_catalog.format(
                        'DROP TRIGGER IF EXISTS %I ON %I.%I',
                        '{ROW_CAPTURE_TRIGGER}',
                        audited_table.schema_name,
                        audited_table.table_name
                    );
                    EXECUTE pg_catalog.format(
                        'CREATE TRIGGER %I AFTER INSERT OR UPDATE OR DELETE ON %I.%I '
                        'FOR EACH ROW EXECUTE FUNCTION '
                        'public.security_audit_capture_database_mutation(%s)',
                        '{ROW_CAPTURE_TRIGGER}',
                        audited_table.schema_name,
                        audited_table.table_name,
                        primary_key_arguments
                    );
                    EXECUTE pg_catalog.format(
                        'ALTER TABLE %I.%I ENABLE ALWAYS TRIGGER %I',
                        audited_table.schema_name,
                        audited_table.table_name,
                        '{ROW_CAPTURE_TRIGGER}'
                    );
                END IF;
            END LOOP;
        END;
        $function$
        """
    )


def _install_postgresql_triggers_and_permissions() -> None:
    op.execute(
        f"""
        CREATE TRIGGER {STAGE_PROTECT_TRIGGER}
        BEFORE INSERT OR UPDATE OR DELETE
        ON public.security_audit_database_mutations
        FOR EACH ROW
        EXECUTE FUNCTION public.security_audit_protect_database_mutation_stage()
        """
    )
    op.execute(
        f"""
        ALTER TABLE public.security_audit_database_mutations
        ENABLE ALWAYS TRIGGER {STAGE_PROTECT_TRIGGER}
        """
    )
    op.execute("SELECT public.security_audit_install_triggers()")

    op.execute(
        "REVOKE ALL PRIVILEGES ON TABLE "
        "public.security_audit_database_mutations FROM PUBLIC"
    )
    op.execute(
        r"""
        DO $do$
        DECLARE
            stage_sequence text;
        BEGIN
            stage_sequence := pg_catalog.pg_get_serial_sequence(
                'public.security_audit_database_mutations',
                'stage_id'
            );
            IF stage_sequence IS NOT NULL THEN
                EXECUTE pg_catalog.format(
                    'REVOKE ALL PRIVILEGES ON SEQUENCE %s FROM PUBLIC',
                    stage_sequence
                );
            END IF;
        END;
        $do$
        """
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON FUNCTION "
        "public.security_audit_redact_jsonb(jsonb, integer) FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON FUNCTION "
        "public.security_audit_capture_database_mutation() FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON FUNCTION "
        "public.security_audit_protect_database_mutation_stage() FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON FUNCTION "
        "public.security_audit_reject_truncate() FROM PUBLIC"
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON FUNCTION "
        "public.security_audit_install_triggers() FROM PUBLIC"
    )


def upgrade() -> None:
    op.add_column(
        "security_audit_entries",
        sa.Column("source_stage_id", sa.BigInteger(), nullable=True),
    )
    op.create_index(
        "ix_security_audit_entries_source_stage_id",
        "security_audit_entries",
        ["source_stage_id"],
        unique=True,
    )

    op.create_table(
        "security_audit_database_mutations",
        sa.Column("stage_id", _stage_id_type(), autoincrement=True, nullable=False),
        sa.Column("database_transaction_id", sa.BigInteger(), nullable=False),
        sa.Column("statement_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("schema_name", sa.String(length=63), nullable=False),
        sa.Column("table_name", sa.String(length=63), nullable=False),
        sa.Column("operation", sa.String(length=16), nullable=False),
        sa.Column("row_identity_json", sa.Text(), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("after_json", sa.Text(), nullable=False),
        sa.Column("database_principal_id", sa.String(length=192), nullable=False),
        sa.Column("database_session_user", sa.String(length=192), nullable=False),
        sa.Column("database_current_user", sa.String(length=192), nullable=False),
        sa.Column("backend_pid", sa.Integer(), nullable=False),
        sa.Column(
            "claimed_application_principal_id",
            sa.String(length=192),
            nullable=True,
        ),
        sa.Column("claimed_auth_method", sa.String(length=32), nullable=True),
        sa.Column("claimed_session_id", sa.String(length=128), nullable=True),
        sa.Column("claimed_roles_json", sa.Text(), nullable=True),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("http_method", sa.String(length=8), nullable=True),
        sa.Column("http_path", sa.String(length=512), nullable=True),
        sa.Column("trigger_depth", sa.Integer(), nullable=False),
        sa.Column("audit_id", sa.String(length=64), nullable=True),
        sa.Column("chained_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["audit_id"],
            ["security_audit_entries.audit_id"],
            name="fk_security_audit_database_mutations_audit_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("stage_id"),
        sa.UniqueConstraint(
            "audit_id",
            name="uq_security_audit_database_mutations_audit_id",
        ),
    )
    op.create_index(
        "ix_security_audit_database_mutations_pending",
        "security_audit_database_mutations",
        ["audit_id", "stage_id"],
    )
    op.create_index(
        "ix_security_audit_database_mutations_txid",
        "security_audit_database_mutations",
        ["database_transaction_id", "stage_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        _create_postgresql_functions()
        _install_postgresql_triggers_and_permissions()


def _drop_postgresql_triggers_and_functions() -> None:
    op.execute(
        rf"""
        DO $do$
        DECLARE
            installed_trigger record;
        BEGIN
            FOR installed_trigger IN
                SELECT namespace.nspname AS schema_name,
                       relation.relname AS table_name,
                       trigger.tgname AS trigger_name
                FROM pg_catalog.pg_trigger AS trigger
                JOIN pg_catalog.pg_class AS relation
                  ON relation.oid = trigger.tgrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE NOT trigger.tgisinternal
                  AND trigger.tgparentid = 0
                  AND namespace.nspname = 'public'
                  AND trigger.tgname IN (
                      '{ROW_CAPTURE_TRIGGER}',
                      '{TRUNCATE_REJECT_TRIGGER}',
                      '{STAGE_PROTECT_TRIGGER}'
                  )
                ORDER BY relation.relname, trigger.tgname
            LOOP
                EXECUTE pg_catalog.format(
                    'DROP TRIGGER %I ON %I.%I',
                    installed_trigger.trigger_name,
                    installed_trigger.schema_name,
                    installed_trigger.table_name
                );
            END LOOP;
        END;
        $do$
        """
    )
    op.execute(
        "DROP FUNCTION public.security_audit_install_triggers() RESTRICT"
    )
    op.execute(
        "DROP FUNCTION public.security_audit_capture_database_mutation() RESTRICT"
    )
    op.execute(
        "DROP FUNCTION public.security_audit_protect_database_mutation_stage() RESTRICT"
    )
    op.execute(
        "DROP FUNCTION public.security_audit_reject_truncate() RESTRICT"
    )
    op.execute(
        "DROP FUNCTION public.security_audit_redact_jsonb(jsonb, integer) RESTRICT"
    )


def downgrade() -> None:
    bind = op.get_bind()
    pending_count = bind.execute(
        sa.text(
            "SELECT count(*) FROM security_audit_database_mutations "
            "WHERE audit_id IS NULL OR chained_at IS NULL"
        )
    ).scalar_one()
    if pending_count:
        raise RuntimeError(
            "cannot downgrade 20260719_0024 while security audit database "
            f"mutations remain unchained: {pending_count} pending row(s)"
        )

    if bind.dialect.name == "postgresql":
        _drop_postgresql_triggers_and_functions()

    op.drop_index(
        "ix_security_audit_database_mutations_txid",
        table_name="security_audit_database_mutations",
    )
    op.drop_index(
        "ix_security_audit_database_mutations_pending",
        table_name="security_audit_database_mutations",
    )
    op.drop_table("security_audit_database_mutations")
    op.drop_index(
        "ix_security_audit_entries_source_stage_id",
        table_name="security_audit_entries",
    )
    op.drop_column("security_audit_entries", "source_stage_id")
