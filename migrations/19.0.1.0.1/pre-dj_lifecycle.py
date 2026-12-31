"""Preserve legacy route identities, status, journals and chatter on upgrade."""
import logging

from odoo.tools import sql

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    table = 'osel_payment_journal_route'
    if not sql.table_exists(cr, table):
        # Direct upgrade from a version without DJ; ORM creates its table.
        return
    active = sql.column_exists(cr, table, 'active')
    protected = sql.column_exists(cr, table, 'deletion_protected')
    if active and protected:
        # Idempotent: never reclassify already migrated drafts.
        return
    if active or protected:
        raise RuntimeError('DJ lifecycle schema is partially migrated; review before upgrading.')
    # Native Boolean column creation defaults to false; this would incorrectly
    # archive legacy profiles and mark their history as unprotected. Explicit
    # defaults on the new columns backfill all previously existing rows.
    # PostgreSQL 17 atomic DDL, no modification of any existing field.
    cr.execute("""
        ALTER TABLE osel_payment_journal_route
          ADD COLUMN active boolean NOT NULL DEFAULT TRUE,
          ADD COLUMN deletion_protected boolean NOT NULL DEFAULT TRUE
    """)
    cr.execute('SELECT count(*) FROM osel_payment_journal_route')
    _logger.info('DJ06D_LEGACY_PROFILES_PROTECTED: %s', cr.fetchone()[0])
