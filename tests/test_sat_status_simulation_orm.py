"""Native SAT queries remain inherited; test cancellation does not force status.

Standalone check, without network calls or committed writes. Receives the name
of a disposable database as its only argument.
"""
import sys
from unittest.mock import patch
from odoo import api, Command, fields, SUPERUSER_ID
from odoo.tools import config
from odoo.modules.registry import Registry


def create_stamped_document(env):
    company = env['res.company'].create({
        'name': 'SAT status regression', 'country_id': env.ref('base.mx').id,
        'currency_id': env.ref('base.MXN').id,
    })
    env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
    invoice = env['account.move'].with_company(company).create({
        'move_type': 'out_invoice', 'invoice_date': fields.Date.today(),
        'partner_id': env['res.partner'].create({'name': 'SAT status customer'}).id,
        'invoice_line_ids': [Command.create({
            'name': 'SAT status regression', 'quantity': 1, 'price_unit': 100,
            'tax_ids': [Command.clear()],
        })],
    })
    invoice.action_post()
    return env['l10n_mx_edi.document'].create({
        'move_id': invoice.id, 'invoice_ids': [Command.set(invoice.ids)],
        'state': 'invoice_sent', 'sat_state': 'valid', 'datetime': fields.Datetime.now(),
    })


def run(database):
    config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
    registry = Registry(database)
    with registry.cursor() as cr, \
         patch.object(cr, 'commit', side_effect=AssertionError('Unexpected commit')):
        try:
            env = api.Environment(cr, SUPERUSER_ID, {})
            docs = env['l10n_mx_edi.document']
            assert docs._fetch_sat_status.__module__ == 'odoo.addons.l10n_mx_edi.models.l10n_mx_edi_document'
            sample = create_stamped_document(env)
            root = docs._get_company_cfdi_values(sample.move_id.company_id)['root_company']
            root.l10n_mx_edi_pac_test_env = True
            before = sample.sat_state
            calls = []
            def no_pac(*args, **kwargs):
                raise AssertionError('Unexpected PAC call')
            with patch.object(type(docs), '_can_commit', lambda record: False), \
                 patch.object(type(docs), '_get_pac_method_map', no_pac):
                sample._cancel_api(sample.move_id.company_id, '02', no_pac, lambda: calls.append(True))
            assert calls == [True]
            assert sample.sat_state == before
            assert any('Cancelación simulada por PAC de pruebas' in str(message.body)
                       for message in sample.move_id.message_ids), 'The simulation must be logged'
            print('PASS: native SAT query inherited; test cancellation callback preserved; SAT status not overwritten. No network calls; rollback enforced.')
        finally:
            cr.rollback()


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Indique la base de pruebas: python3 test_sat_status_simulation_orm.py <base>')
    run(sys.argv[1])