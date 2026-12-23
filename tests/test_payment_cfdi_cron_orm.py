"""Exercise cron pagination on the real ORM, without fiscal calls or commits.

Receives the name of a disposable database as its only argument. The company and
the invoices are created here and rolled back at the end.
"""
import sys
from unittest.mock import patch
from pathlib import Path
from lxml import etree
from odoo import api, Command, fields, SUPERUSER_ID
from odoo.tools import config
from odoo.modules.registry import Registry

if len(sys.argv) != 2:
    sys.exit('Indique la base de pruebas: python3 test_payment_cfdi_cron_orm.py <base>')
database = sys.argv[1]
config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
registry = Registry(database)


def create_invoice(company, partner, policy='PPD', stamped=True):
    invoice = company.env['account.move'].with_company(company).create({
        'move_type': 'out_invoice', 'partner_id': partner.id,
        'invoice_date': fields.Date.today(), 'l10n_mx_edi_payment_policy': policy,
        'invoice_line_ids': [Command.create({
            'name': 'Payment cron regression', 'quantity': 1, 'price_unit': 100,
            'tax_ids': [Command.clear()],
        })],
    })
    invoice.action_post()
    if stamped:
        company.env['l10n_mx_edi.document'].create({
            'move_id': invoice.id, 'invoice_ids': [Command.set(invoice.ids)],
            'state': 'invoice_sent', 'sat_state': 'valid', 'datetime': fields.Datetime.now(),
        })
    return invoice


with registry.cursor() as cr, \
     patch.object(cr, 'commit', side_effect=AssertionError('Unexpected commit')):
    try:
        env = api.Environment(cr, SUPERUSER_ID, {})
        company = env['res.company'].create({
            'name': 'Payment cron regression', 'country_id': env.ref('base.mx').id,
            'currency_id': env.ref('base.MXN').id,
        })
        env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
        partner = env['res.partner'].create({'name': 'Payment cron customer'})
        expected_invoices = env['account.move'].union(
            *(create_invoice(company, partner) for _index in range(3)))
        excluded_invoices = (
            create_invoice(company, partner, policy='PUE')
            | create_invoice(company, partner, stamped=False)
        )
        moves = env['account.move']
        key = 'entintados_pdv.payment_cfdi_cron_last_invoice_id'
        params = env['ir.config_parameter'].sudo()
        params.set_param(key, '0')
        eligible = moves.with_context(allowed_company_ids=env.user.company_ids.ids).search([
            ('move_type', '=', 'out_invoice'), ('state', '=', 'posted'),
            ('country_code', '=', 'MX'), ('l10n_mx_edi_payment_policy', '=', 'PPD'),
            ('l10n_mx_edi_cfdi_state', '=', 'sent'),
            ('company_id', 'in', env.user.company_ids.ids),
        ], order='id')
        assert expected_invoices <= eligible, 'Stamped PPD invoices must be processed'
        assert not excluded_invoices & eligible, 'PUE and unstamped invoices must be skipped'
        calls = []
        rollbacks = []
        progress = []
        def compute(records):
            for record in records:
                record.l10n_mx_edi_update_payments_needed = True
        def update(record):
            calls.append(record.id)
            if record.id == eligible[0].id:
                raise ValueError('Simulated invoice failure')
        # A savepoint stands in for each cron commit, so a failure only undoes
        # what happened after the last one, as in production.
        def commit(record, processed=0, **kwargs):
            progress.append((processed, kwargs))
            cr.flush()
            cr.execute('SAVEPOINT cron_progress')
            return 60
        def rollback():
            rollbacks.append(True)
            cr.clear()
            cr.execute('ROLLBACK TO SAVEPOINT cron_progress')
        with patch.object(type(moves), '_compute_l10n_mx_edi_update_payments_needed', compute), \
             patch.object(type(moves), 'l10n_mx_edi_cfdi_invoice_try_update_payments', update), \
             patch.object(type(env['ir.cron']), '_commit_progress', commit), \
             patch.object(cr, 'rollback', rollback):
            for index, invoice in enumerate(eligible):
                moves._cron_l10n_mx_edi_update_payments(batch_size=1)
                assert calls[-1] == invoice.id
                expected = str(invoice.id) if index + 1 < len(eligible) else '0'
                assert params.get_param(key) == expected
            assert calls == eligible.ids, (calls, eligible.ids)
            assert progress[-1] == (1, {'remaining': 0})
            assert len(rollbacks) == 1, 'Only the failing invoice should be rolled back'
            calls.clear()
            def no_pending(records):
                for record in records:
                    record.l10n_mx_edi_update_payments_needed = False
            with patch.object(type(moves), '_compute_l10n_mx_edi_update_payments_needed', no_pending):
                moves._cron_l10n_mx_edi_update_payments()
            assert not calls, 'Unchanged invoices should not invoke fiscal updates'
            params.set_param(key, str(eligible[-1].id))
            moves._cron_l10n_mx_edi_update_payments()
            assert params.get_param(key) == '0'
            calls.clear()
            params.set_param(key, '0')
            with patch.object(type(env['ir.cron']), '_commit_progress', return_value=0):
                moves._cron_l10n_mx_edi_update_payments()
            assert not calls, 'Expired scheduler budget should stop processing'
        xml = Path(__file__).resolve().parents[1] / 'data/account_payment_cfdi_cron.xml'
        tree = etree.parse(str(xml))
        assert tree.xpath("string(//field[@name='code'])") == 'model._cron_l10n_mx_edi_update_payments()'
        print('PASS: ORM domain, pagination, failure isolation, cursor reset, unchanged invoices, time budget and XML. Fiscal calls and commits mocked; rollback enforced.')
    finally:
        cr.rollback()
