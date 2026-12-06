"""AMS-SRS-001 Baseline Schema & PostgreSQL Integrity Triggers.

Revision ID: 20261205_0001
Revises: None
Create Date: 2026-12-05 15:00:00
"""

from typing import Sequence, Union
from alembic import op

from app.models import Base

revision: str = "20261205_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)

    if bind.dialect.name == "postgresql":
        # SRS §11.5 / BR-AUD-001 / AT-AUD-02: Audit log immutability trigger (single statement per execute for asyncpg)
        op.execute(
            """
            CREATE OR REPLACE FUNCTION forbid_audit_log_mutation() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'AUDIT_LOG_IMMUTABLE: audit_logs rows cannot be updated or deleted';
            END $$ LANGUAGE plpgsql
            """
        )
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_audit_update ON audit_logs")
        op.execute(
            """
            CREATE TRIGGER trg_forbid_audit_update
                BEFORE UPDATE OR DELETE ON audit_logs
                FOR EACH ROW EXECUTE FUNCTION forbid_audit_log_mutation()
            """
        )

        # SRS §11.5 / BR-GL-001: Deferred double-entry balance trigger on POSTED journals
        op.execute(
            """
            CREATE OR REPLACE FUNCTION check_journal_balanced_trg() RETURNS trigger AS $$
            DECLARE
                diff numeric(19, 4);
            BEGIN
                IF NEW.status = 'POSTED' THEN
                    SELECT COALESCE(SUM(debit_base), 0) - COALESCE(SUM(credit_base), 0)
                      INTO diff
                      FROM journal_entry_lines
                     WHERE journal_entry_id = NEW.id;
                    IF diff <> 0 THEN
                        RAISE EXCEPTION 'JOURNAL_UNBALANCED: journal % has base difference %', NEW.id, diff;
                    END IF;
                END IF;
                RETURN NEW;
            END $$ LANGUAGE plpgsql
            """
        )
        op.execute("DROP TRIGGER IF EXISTS trg_journal_balanced ON journal_entries")
        op.execute(
            """
            CREATE CONSTRAINT TRIGGER trg_journal_balanced
                AFTER INSERT OR UPDATE ON journal_entries
                DEFERRABLE INITIALLY DEFERRED
                FOR EACH ROW EXECUTE FUNCTION check_journal_balanced_trg()
            """
        )

        # SRS §11.5 / BR-GL-003: Immutability of posted journal entries
        op.execute(
            """
            CREATE OR REPLACE FUNCTION forbid_posted_journal_mutation() RETURNS trigger AS $$
            BEGIN
                IF OLD.status = 'POSTED' AND (
                    NEW.company_id IS DISTINCT FROM OLD.company_id OR
                    NEW.journal_no IS DISTINCT FROM OLD.journal_no OR
                    NEW.status IS DISTINCT FROM OLD.status OR
                    NEW.posting_date IS DISTINCT FROM OLD.posting_date OR
                    NEW.total_debit_base IS DISTINCT FROM OLD.total_debit_base OR
                    NEW.total_credit_base IS DISTINCT FROM OLD.total_credit_base
                ) THEN
                    RAISE EXCEPTION 'JOURNAL_POSTED_IMMUTABLE: posted journal % cannot be altered', OLD.id;
                END IF;
                RETURN NEW;
            END $$ LANGUAGE plpgsql
            """
        )
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_posted_journal_update ON journal_entries")
        op.execute(
            """
            CREATE TRIGGER trg_forbid_posted_journal_update
                BEFORE UPDATE ON journal_entries
                FOR EACH ROW EXECUTE FUNCTION forbid_posted_journal_mutation()
            """
        )

        op.execute(
            """
            CREATE OR REPLACE FUNCTION forbid_posted_journal_delete() RETURNS trigger AS $$
            BEGIN
                IF OLD.status = 'POSTED' THEN
                    RAISE EXCEPTION 'JOURNAL_POSTED_IMMUTABLE: posted journal % cannot be deleted', OLD.id;
                END IF;
                RETURN OLD;
            END $$ LANGUAGE plpgsql
            """
        )
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_posted_journal_delete ON journal_entries")
        op.execute(
            """
            CREATE TRIGGER trg_forbid_posted_journal_delete
                BEFORE DELETE ON journal_entries
                FOR EACH ROW EXECUTE FUNCTION forbid_posted_journal_delete()
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_posted_journal_delete ON journal_entries")
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_posted_journal_update ON journal_entries")
        op.execute("DROP TRIGGER IF EXISTS trg_journal_balanced ON journal_entries")
        op.execute("DROP TRIGGER IF EXISTS trg_forbid_audit_update ON audit_logs")
    Base.metadata.drop_all(bind=bind)
