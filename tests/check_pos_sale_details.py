"""Report integration checks, always rolled back; run inside the Odoo container."""
import logging
import sys

from odoo import api, Command, fields, SUPERUSER_ID
from odoo.modules.registry import Registry
from odoo.tools import config


if len(sys.argv) < 2:
    raise SystemExit('Indica la base de datos como primer argumento.')
database = sys.argv[1]
config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
logging.getLogger('odoo.tools.translate').setLevel(logging.ERROR)
Registry(database)
from odoo.addons.entintados_pdv.models.pos_sale_details import allocate_amount as allocate
assert allocate(100, [1, 1, 1], lambda n: round(n, 2)) == [33.33, 33.33, 33.34]
assert allocate(-100, [1, 1], lambda n: round(n, 2)) == [-50, -50]
assert allocate(5000, [9488.58], lambda n: round(n, 2)) == [5000]

with Registry(database).cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    company = env['res.company'].create({
        'name': 'Sucursal prueba cobros', 'country_id': env.ref('base.mx').id,
        'currency_id': env.ref('base.MXN').id,
    })
    env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    bank = env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'bank')], limit=1)
    methods = env['pos.payment.method'].create([{
        'name': name, 'journal_id': bank.id, 'company_id': company.id,
    } for name in ('Transferencia prueba cobros', 'Tarjeta prueba cobros')])
    pos = env['pos.config'].create({
        'name': 'Caja prueba cobros', 'company_id': company.id, 'cash_control': False,
        'payment_method_ids': [Command.set(methods.ids)]})
    pos_session = env['pos.session'].create({'config_id': pos.id})
    pos_session.action_pos_session_open()
    product = env['product.product'].create({'name': 'Producto prueba cobros', 'type': 'service'})
    partner = env['res.partner'].create({
        'name': 'Cliente prueba cobros', 'phone': '5551234567', 'is_customer': True})

    def ticket(amounts):
        total = sum(amounts)
        order = env['pos.order'].create({
            'session_id': pos_session.id, 'partner_id': partner.id, 'amount_tax': 0, 'amount_total': total,
            'amount_paid': total, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': product.id, 'full_product_name': product.name, 'qty': 1, 'price_unit': total,
                'price_subtotal': total, 'price_subtotal_incl': total, 'tax_ids': [Command.clear()]})],
            'payment_ids': [Command.create({'payment_method_id': method.id, 'amount': amount})
                            for method, amount in zip(methods, amounts)],
        })
        order.action_pos_order_paid()
        return order

    plain, invoiced = ticket([30, 70]), ticket([100, 50])
    invoices = env['account.move'].create([{
        'move_type': 'out_invoice', 'partner_id': partner.id, 'invoice_date': fields.Date.today(),
        'invoice_line_ids': [Command.create({
            'product_id': product.id, 'quantity': 1, 'price_unit': 50, 'tax_ids': [Command.clear()]})],
    } for _index in range(3)])
    invoices.action_post()
    invoiced.split_invoice_ids = [Command.set(invoices.ids)]
    report = env['report.point_of_sale.report_saledetails']
    sample = {group['name']: {row['invoice']: row['amount'] for row in group['rows']}
              for group in report.get_sale_details(session_ids=pos_session.ids)['invoice_payment_groups']}
    unbilled = 'Sin factura · ' + plain.name
    for method, unbilled_amount, parts in zip(methods, (30, 70), ([33.33, 33.33, 33.34], [16.67, 16.67, 16.66])):
        rows = sample[method.name]
        assert set(rows) == {unbilled, *invoices.mapped('name')}, rows
        assert rows[unbilled] == unbilled_amount, rows
        assert sorted(round(rows[name], 2) for name in invoices.mapped('name')) == sorted(parts), rows
    sessions = env['pos.order'].search(
        [('state', 'in', ['paid', 'done'])], order='id desc', limit=100
    ).session_id[:5]
    assert sessions, 'Se requiere una sesión para verificar el reporte'
    checked = 0
    for session in sessions:
        result = report.get_sale_details(session_ids=session.ids)
        orders = env['pos.order'].search(report._get_domain(session_ids=session.ids))
        expected = {}
        for payment in orders.payment_ids:
            key = (payment.payment_method_id.name, payment.pos_order_id.currency_id.id)
            expected[key] = expected.get(key, 0.0) + payment.amount
        assert {(group['name'], group['currency'].id) for group in result['invoice_payment_groups']} == set(expected)
        for group in result['invoice_payment_groups']:
            currency = group['currency']
            assert currency.is_zero(sum(row['amount'] for row in group['rows']) - group['total']), (group['name'], sum(row['amount'] for row in group['rows']), group['total'])
            assert currency.is_zero(group['total'] - expected[(group['name'], currency.id)])
            checked += len(group['rows'])
        html, _ = env['ir.actions.report']._render_qweb_html(
            'point_of_sale.report_saledetails', session.ids)
        if result['invoice_payment_groups']:
            assert b'invoice_payments_detail' in html
    cr.rollback()
    print(f'OK: reparto y redondeo; {len(sessions)} sesiones; {checked} filas; HTML generado; sin cambios de datos.')
