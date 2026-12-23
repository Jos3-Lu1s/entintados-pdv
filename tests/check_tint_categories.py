"""Check catalog data and views on Odoo without committing changes."""
from pathlib import Path

exec(Path(__file__).with_name('check_customer_payment_policy.py').read_text().split('@common.tagged')[0])
from odoo import api, Command, SUPERUSER_ID
from odoo.tools.convert import convert_file

with Registry(database).cursor() as cr:
    try:
        env = api.Environment(cr, SUPERUSER_ID, {})
        env.registry.init_models(cr, ['tint.category', 'product.category', 'product.template',
                                     'tint.color.formula', 'tint.sales.report', 'tint.category.sales.report'],
                                 {'module': 'entintados_pdv'}, install=False)
        for filename in ('security/ir.model.access.csv', 'data/tint_category_data.xml',
                         'views/tint_category_views.xml', 'views/product_template_tint_views.xml',
                         'views/tint_color_formula_views.xml', 'views/tint_menu_views.xml',
                         'views/tint_sales_report_views.xml', 'report/tint_sales_report.xml'):
            convert_file(env, 'entintados_pdv', filename, {}, mode='update')
        root = env.ref('entintados_pdv.product_category_tints')
        for family in ('vinyl', 'acrylic', 'enamel'):
            category = env.ref(f'entintados_pdv.tint_category_{family}')
            product_category = env.ref(f'entintados_pdv.product_category_tint_{family}')
            assert product_category.parent_id == root
            assert product_category in category.product_category_ids
            product = env['product.template'].new({'name': 'Pintura QA', 'categ_id': product_category.id})
            assert product.tint_category_id == category
        base = env['product.product'].create({
            'name': 'Base categoria QA', 'tint_role': 'base', 'is_storable': True,
            'tint_base_type_id': env['tint.base.type'].search([], limit=1).id,
            'tint_size_id': env['tint.size'].search([], limit=1).id})
        pos = env['pos.config'].create({'name': 'Caja categoria QA'})
        session = env['pos.session'].create({'config_id': pos.id, 'state': 'opened'})
        ticket = env['pos.order'].create({
            'session_id': session.id, 'amount_tax': 0, 'amount_total': 200, 'amount_paid': 200, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': base.id, 'qty': 2, 'price_unit': 100, 'price_subtotal': 200,
                'price_subtotal_incl': 200, 'tint_color_code': 'QA-AZUL', 'tint_color_name': 'Azul QA',
                'tax_ids': [Command.clear()]})]})
        ticket.state = 'paid'
        env.flush_all()
        source = env['tint.sales.report']
        report = env['tint.category.sales.report']
        sold = source.search([('pos_order_id', '=', ticket.id)])
        assert len(sold) == 1 and sold.quantity == 2 and sold.status == 'pending'
        assert not report.search_count([('pos_order_id', '=', ticket.id)])
        base.product_tmpl_id.categ_id = env.ref('entintados_pdv.product_category_tint_vinyl')
        env.flush_all()
        env.invalidate_all()
        row = report.search([('pos_order_id', '=', ticket.id)])
        assert row.tint_category_id == env.ref('entintados_pdv.tint_category_vinyl')
        assert row.quantity == 2
        assert env.ref('entintados_pdv.action_tint_sales_by_category').res_model == report._name
        assert not report.search_count([('status', '=', 'quotation')])
        html, _ = env['ir.actions.report']._render_qweb_html(
            'entintados_pdv.action_tint_category_sales_pdf', row.ids)
        assert b'Ventas de entintados por' in html and b'QA-AZUL' in html
        print('PASS: category hierarchy, links, product classification and Odoo views')
    finally:
        cr.rollback()
