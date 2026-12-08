# -*- coding: utf-8 -*-
{
    'name': "Entintados PDV",

    'summary': "Cotizar fórmulas de entintado en Ventas y configurar pintura desde el Punto de Venta",

    'description': """
Entintado de pintura en el Punto de Venta
=========================================

Permite configurar y vender pintura entintada directamente desde la caja,
y cotizar fórmulas existentes en Ventas con un encabezado de color,
precio del entintado y desglose de base y puntos de colorante.

Catálogo de entintado
---------------------
* Tipos de base (White, Medium, Deep, Accent, Neutral, Yellow, Red) con su
  porcentaje de llenado de envase y sus puntos de colorante por litro.
* Presentaciones de envase (Litro, Galón, Cubeta) con su volumen nominal.
* Matriz de capacidad máxima de colorante por tipo de base y presentación,
  precargada con la tabla del fabricante y verificada automáticamente.
* Manejo nativo de la unidad de dispensado: el punto, con la onza como
  unidad derivada (una onza equivale a 48 puntos) y presentación en la
  notación mixta que usa la operación.
* Instrucciones operativas por tipo de base, como la extracción previa del
  10% requerida por las bases de color de línea.
    """,

    'author': "Tekuno",
    'website': "https://www.tekuno.mx",

    # Categories can be used to filter modules in modules listing
    # Check https://github.com/odoo/odoo/blob/19.0/odoo/addons/base/data/ir_module_category_data.xml
    # for the full list
    'category': 'Sales/Point of Sale',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',

    # any module necessary for this one to work correctly
    'depends': ['base', 'contacts', 'account', 'account_reports', 'l10n_mx_edi', 'l10n_mx_edi_sale', 'portal', 'product', 'point_of_sale', 'pos_sale', 'pos_settle_due', 'sale', 'sale_stock', 'sale_crm', 'sale_management', 'sale_margin', 'purchase', 'crm', 'phone_validation', 'hr', 'mail', 'calendar','sale_loyalty', 'approvals', 'stock', 'pos_loyalty', 'l10n_mx_edi_pos', 'pos_hr'],

    "assets": {
        "point_of_sale._assets_pos": [
            "entintados_pdv/static/src/app/overrides/closing_cash_reports.js",
            "entintados_pdv/static/src/app/overrides/closing_cash_reports.xml",
            "entintados_pdv/static/src/app/overrides/fixed_opening_cash.js",
            "entintados_pdv/static/src/app/overrides/fixed_opening_cash.xml",
            "entintados_pdv/static/src/app/overrides/pos_sale_quotation.js",
            "entintados_pdv/static/src/app/overrides/pos_sale_quotation.xml",
            "entintados_pdv/static/src/app/components/branch_stock_dialog.js",
            # Corrección de incompatibilidad Odoo 19 (community vs enterprise pos_settle_due)
            ("after", "web/static/src/core/registry.js", "entintados_pdv/static/src/app/overrides/patch_registry.js"),
            "entintados_pdv/static/src/app/overrides/advance_controls.js",
            "entintados_pdv/static/src/app/overrides/advance_controls.xml",
            "entintados_pdv/static/src/app/overrides/advance_sale_pos.js",
            "entintados_pdv/static/src/app/overrides/advance_line_lock.js",
            "entintados_pdv/static/src/app/overrides/pos_financing.js",
            "entintados_pdv/static/src/app/overrides/pos_invoice_collection.js",
            "entintados_pdv/static/src/app/overrides/pos_receipt_invoice.js",
            "entintados_pdv/static/src/app/overrides/pos_receipt_invoice.xml",
            "entintados_pdv/static/src/app/overrides/pos_debt_line_removal.js",
            "entintados_pdv/static/src/app/overrides/pos_financing.xml",
            "entintados_pdv/static/src/app/overrides/pos_bank_payments.xml",
            "entintados_pdv/static/src/app/overrides/pos_bank_payments.js",
            "entintados_pdv/static/src/app/overrides/payment_screen.js",
            "entintados_pdv/static/src/app/overrides/payment_screen.xml",
            "entintados_pdv/static/src/app/utils/customer_summary.js",
            "entintados_pdv/static/src/app/overrides/order_price_breakdown.js",
            "entintados_pdv/static/src/app/overrides/order_price_breakdown.xml",
            # Estilos del POS
            "entintados_pdv/static/src/app/style/tint.scss",
            "entintados_pdv/static/src/app/style/pos_list_dialog.scss",
            # Componentes reutilizables (js + xml co-localizados)
            "entintados_pdv/static/src/app/components/customer_contact_info/customer_contact_info.js",
            "entintados_pdv/static/src/app/components/customer_contact_info/customer_contact_info.xml",
            "entintados_pdv/static/src/app/components/customer_payment_summary/customer_payment_summary.js",
            "entintados_pdv/static/src/app/components/customer_payment_summary/customer_payment_summary.xml",
            "entintados_pdv/static/src/app/components/tint_table/tint_table.js",
            "entintados_pdv/static/src/app/components/tint_table/tint_table.xml",
            "entintados_pdv/static/src/app/components/tint_formula_popup/tint_formula_popup.js",
            "entintados_pdv/static/src/app/components/tint_formula_popup/tint_formula_popup.xml",
            "entintados_pdv/static/src/app/components/tint_base_popup/tint_base_popup.js",
            "entintados_pdv/static/src/app/components/tint_base_popup/tint_base_popup.xml",
            "entintados_pdv/static/src/app/components/tint_create_color_popup/tint_create_color_popup.js",
            "entintados_pdv/static/src/app/components/tint_create_color_popup/tint_create_color_popup.xml",
            # Desglose del combo: la plantilla es la de Ventas
            "entintados_pdv/static/src/app/components/combo_breakdown_popover/combo_breakdown_popover.js",
            "entintados_pdv/static/src/fields/combo_breakdown/combo_breakdown_popover.xml",
            # Modelos del POS
            "entintados_pdv/static/src/app/models/tint_models.js",
            # Módulos comunes con Ventas
            "entintados_pdv/static/src/common/promo_hint_rows.js",
            "entintados_pdv/static/src/common/price_origin_display.js",
            # Utilidades
            "entintados_pdv/static/src/app/utils/tint_points.js",
            "entintados_pdv/static/src/app/utils/pos_stock.js",
            "entintados_pdv/static/src/app/utils/pricing_rules.js",
            "entintados_pdv/static/src/app/utils/agreement_rules.js",
            "entintados_pdv/static/src/app/utils/pricelist_rules.js",
            "entintados_pdv/static/src/app/utils/origin_badge.js",
            "entintados_pdv/static/src/app/utils/combo_rules.js",
            "entintados_pdv/static/src/app/utils/price_origin.js",
            "entintados_pdv/static/src/app/utils/promotion_rules.js",
            "entintados_pdv/static/src/app/utils/cashier_permissions.js",
            "entintados_pdv/static/src/app/utils/tint_order.js",
            "entintados_pdv/static/src/app/utils/tint_flow.js",
            "entintados_pdv/static/src/app/utils/invoice_options.js",
            "entintados_pdv/static/src/app/utils/quotation_print.js",
            "entintados_pdv/static/src/app/utils/sale_order_import.js",
            # Pantalla de seleccion de color
            "entintados_pdv/static/src/app/screens/tint_color_screen/tint_color_screen.js",
            "entintados_pdv/static/src/app/screens/tint_color_screen/tint_color_screen.xml",
            "entintados_pdv/static/src/app/screens/tint_color_screen/tint_color_screen.scss",
            # Product screen: panel de entintado y pestanas
            "entintados_pdv/static/src/app/screens/product_screen/tint_panel.js",
            "entintados_pdv/static/src/app/screens/product_screen/tint_panel.xml",
            "entintados_pdv/static/src/app/screens/product_screen/tint_products_widget.js",
            "entintados_pdv/static/src/app/screens/product_screen/tint_products_widget.xml",
            "entintados_pdv/static/src/app/screens/product_screen/pos_customer.xml",
            # PoS ticket screen: vista de ticket para cliente
            "entintados_pdv/static/src/app/screens/pos_ticket_screen/order_receipt.js",
            "entintados_pdv/static/src/app/screens/pos_ticket_screen/order_receipt.xml",
            # Overrides (patch) a componentes/servicios del core POS
            "entintados_pdv/static/src/app/overrides/partner_line.xml",
            "entintados_pdv/static/src/app/overrides/partner_payment_filter.js",
            "entintados_pdv/static/src/app/overrides/partner_payment_filter.xml",
            "entintados_pdv/static/src/app/overrides/product_pricing.js",
            "entintados_pdv/static/src/app/overrides/pos_store.js",
            "entintados_pdv/static/src/app/overrides/pos_stock.js",
            "entintados_pdv/static/src/app/overrides/pos_customer.js",
            "entintados_pdv/static/src/app/overrides/pos_order_line.js",
            "entintados_pdv/static/src/app/overrides/pos_order_pricing.js",
            "entintados_pdv/static/src/app/overrides/pos_order_promotions.js",
            # Después de pos_store.js y pos_order_pricing.js: recalcula con sus reglas.
            "entintados_pdv/static/src/app/overrides/sale_order_import.js",
            # Después de los parches de las entradas del teclado (pos_store, pos_order_line,
            # pos_order_pricing y advance_line_lock): así el permiso se revisa primero.
            "entintados_pdv/static/src/app/overrides/cashier_permissions.js",
            "entintados_pdv/static/src/app/overrides/native_rewards.js",
            "entintados_pdv/static/src/app/overrides/promotion_selector.js",
            "entintados_pdv/static/src/app/overrides/control_buttons.xml",
            "entintados_pdv/static/src/app/overrides/orderline.js",
            "entintados_pdv/static/src/app/overrides/orderline.xml",
            "entintados_pdv/static/src/app/overrides/control_buttons/tint_control_button.js",
            "entintados_pdv/static/src/app/overrides/control_buttons/tint_control_button.xml",
            # Widgets de campos reutilizables en formularios del POS
            "entintados_pdv/static/src/fields/contact_type_selector/contact_type_selector_field.js",
            "entintados_pdv/static/src/fields/contact_type_selector/contact_type_selector_field.xml",
            # Widgets de campos reutilizables en wizard de facturacion en el POS
            "entintados_pdv/static/src/app/overrides/add_info_popup.js",
            "entintados_pdv/static/src/app/overrides/add_info_popup.xml",
        ],
        "web.assets_backend": [
            "entintados_pdv/static/src/fields/branch_supply_method.js",
            "entintados_pdv/static/src/fields/branch_warehouse_route.js",
            "entintados_pdv/static/src/views/branch_availability.scss",
            "entintados_pdv/static/src/views/sale_order_controls.scss",
            "entintados_pdv/static/src/views/branch_cash_cut_groups.js",
            "entintados_pdv/static/src/fields/pos_tint_grouped_lines.js",
            "entintados_pdv/static/src/fields/pos_tint_grouped_lines.xml",
            "entintados_pdv/static/src/reports/ppd_receivable_line_cell.xml",
            "entintados_pdv/static/src/reports/customer_advance_report.xml",
            "entintados_pdv/static/src/reports/sales_collection_filters.xml",
            "entintados_pdv/static/src/reports/monthly_payment_report.css",
            "entintados_pdv/static/src/fields/customer_payment_policy.js",
            "entintados_pdv/static/src/views/tint_sales_report.js",
            "entintados_pdv/static/src/views/tint_sales_report.xml",
            "entintados_pdv/static/src/views/mat_invoice_preview.js",
            "entintados_pdv/static/src/views/mat_invoice_preview.xml",
            "entintados_pdv/static/src/fields/financial_risk.css",
            "entintados_pdv/static/src/fields/sale_tint/sale_tint_label.js",
            "entintados_pdv/static/src/fields/sale_tint/sale_tint_label.xml",
            "entintados_pdv/static/src/fields/crm_material_product/merge_material_product.js",
            "entintados_pdv/static/src/fields/crm_material_product/crm_material_product.js",
            "entintados_pdv/static/src/fields/opportunity_relations/opportunity_relations.js",
            "entintados_pdv/static/src/fields/opportunity_relations/opportunity_relations.xml",
            "entintados_pdv/static/src/fields/opportunity_relations/stock_demo_relations.js",
            "entintados_pdv/static/src/fields/opportunity_relations/approval_demo_relations.js",
            "entintados_pdv/static/src/fields/stock_availability/stock_availability_field.js",
            "entintados_pdv/static/src/fields/stock_availability/stock_availability_field.xml",
            "entintados_pdv/static/src/fields/payment_group_invoices/payment_group_invoices.js",
            "entintados_pdv/static/src/fields/payment_group_invoices/payment_group_invoices.xml",
            # Widget de campo del backend (usado en la vista de res.partner)
            "entintados_pdv/static/src/fields/contact_type_selector/contact_type_selector_field.js",
            "entintados_pdv/static/src/fields/contact_type_selector/contact_type_selector_field.xml",
            # Módulos comunes con la caja
            "entintados_pdv/static/src/common/promo_hint_rows.js",
            "entintados_pdv/static/src/common/price_origin_display.js",
            # Desglose del reparto del precio de un combo en las líneas de venta
            "entintados_pdv/static/src/fields/combo_breakdown/combo_breakdown_popover.js",
            "entintados_pdv/static/src/fields/combo_breakdown/combo_breakdown_popover.xml",
            "entintados_pdv/static/src/fields/combo_breakdown/combo_columns_patch.js",
            # Indicador del origen del precio en las líneas de venta
            "entintados_pdv/static/src/fields/price_origin/price_origin_field.js",
            "entintados_pdv/static/src/fields/price_origin/price_origin_field.xml",
            "entintados_pdv/static/src/fields/price_origin/price_origin_field.scss",
            # Promoción disponible en las líneas de venta
            "entintados_pdv/static/src/fields/promo_hint/promo_hint_text.js",
            "entintados_pdv/static/src/fields/promo_hint/promo_hint_field.js",
            "entintados_pdv/static/src/fields/promo_hint/promo_hint_field.xml",
            # Importe antes de descuento y descuento total en la tabla de totales de ventas
            "entintados_pdv/static/src/fields/tax_totals_discount/tax_totals_discount.xml",
            # Sin creación rápida de productos: quedarían sin referencia interna
            "entintados_pdv/static/src/fields/product_no_quick_create/product_no_quick_create.js",
            # Sin creación rápida de contactos: quedarían sin teléfono
            "entintados_pdv/static/src/fields/partner_no_quick_create/partner_no_quick_create.js",
        ],
        "web.assets_unit_tests": [
            "entintados_pdv/static/tests/unit/**/*",
        ],
        "web.assets_tests": [
            "entintados_pdv/static/tests/tours/**/*",
        ],
    },

    # always loaded
    'data': [
        'security/security.xml',
        'security/sales_collection_security.xml',
        'security/demo_flow_security.xml',
        'security/pos_accounting_access.xml',
        'security/vendor_credit_security.xml',
        'security/ir.model.access.csv',
        # Catálogo de entintado: datos maestros físicos
        'data/uom_data.xml',
        'data/payment_method_data.xml',
        'data/return_adjustment_product.xml',
        'data/tint_size_data.xml',
        'data/tint_base_type_data.xml',
        'data/tint_base_capacity_data.xml',
        'data/tint_gallery_data.xml',
        'data/tint_category_data.xml',
        'data/mail_activity_type_data.xml',
        'data/demo_activity_mail_template.xml',
        'data/type_operations_data.xml',
        'data/hr_departament_data.xml',
        'data/crm_approval_sequence.xml',
        'data/pos_credit_approval_sequence.xml',
        'data/vendor_payment_group_sequence.xml',
        'data/approval_request_data.xml',
        'data/note_seq.xml',
        'data/crm_opportunity_sequence.xml',
        'data/account_payment_cfdi_cron.xml',
        'views/tint_size_views.xml',
        'views/tint_base_type_views.xml',
        'views/tint_base_capacity_views.xml',
        'views/product_template_tint_views.xml',
        'views/product_default_code_views.xml',
        'views/product_recent_purchases_views.xml',
        'views/tint_gallery_views.xml',
        'views/tint_category_views.xml',
        'views/tint_color_views.xml',
        'views/tint_color_formula_views.xml',
        'views/tint_schema_views.xml',
        # lines_product_views.xml debe cargarse antes que tint_menu_views.xml:
        # este último tiene un <menuitem action="lines_product_action"/> y esa
        # acción se define ahí.
        'views/lines_product_views.xml',
        'views/tint_menu_views.xml',
        'views/pos_bank_payment_views.xml',
        'data/pos_bank_payment_data.xml',
        # Contactos, ventas, compras y riesgo financiero
        'views/res_partner_views.xml',
        # Reemplazar el botón anterior de cobro antes de validar otras vistas de Ventas.
        'views/sale_invoice_division_views.xml',
        # Update the stored advance button before validating the tint view it used to inherit.
        'views/sale_cash_advance_button_views.xml',
        'views/sale_order_views.xml',
        'views/sale_tint_views.xml',
        'views/tint_sales_report_views.xml',
        'report/tint_sales_report.xml',
        'report/invoice_tint.xml',
        'report/invoice_mat.xml',
        'report/sale_quotation.xml',
        'views/purchase_order_views.xml',
        'views/branch_purchase_request_views.xml',
        'views/osel_operation_controls_views.xml',
        # Actualizar la vista de resurtido guardada antes de validar el formulario compartido de Ajustes.
        'views/pos_config_views.xml',
        'report/branch_request_reports.xml',
        'views/product_supplierinfo_views.xml',
        'views/account_move_views.xml',
        'views/account_payment_register.xml',
        'views/vendor_credit_reason_views.xml',
        'views/vendor_credit_wizard_views.xml',
        'views/vendor_payment_group_views.xml',
        'report/vendor_payment_group.xml',
        'data/vendor_credit_reason_data.xml',
        'data/customer_credit_reason_data.xml',
        'views/customer_account_adjustment_views.xml',
        'views/pos_accounting_return_views.xml',
        'views/customer_credit_reason_views.xml',
        'views/account_payment_views.xml',
        'views/crm_lead_views.xml',
        'views/crm_opportunity_list_views.xml',
        'views/crm_lead_to_opportunity_views.xml',
        'views/crm_menu_views.xml',
        'views/crm_stages_view.xml',
        'views/stock_picking_view.xml',
        'views/stock_demo_list_views.xml',
        'views/stock_return_credit_views.xml',
        'views/return_credit_navigation_views.xml',
        'views/sale_contact_owner_views.xml',
        'views/approval_request_views.xml',
        'views/approval_demo_list_views.xml',
        'views/demo_flow_menu_views.xml',
        'views/res_users_views.xml',
        'views/account_financial_risk_view.xml',
        'views/portal_templates.xml',
        'views/res_config_risk_view.xml',
        'views/res_config_settings_sale_views.xml',
        'views/res_partner_risk_view.xml',
        'views/advance_accounting_views.xml',
        'report/customer_advance.xml',
        'data/pos_financing_data.xml',
        'views/pos_financing_views.xml',
        'views/pos_credit_approval_views.xml',
        'views/sale_credit_views.xml',
        'views/loyalty_reward_views.xml',
        'views/product_pricelist_item_views.xml',
        'views/product_pricelist_views.xml',
        'report/report_picking_action.xml',
        'report/report_picking_crm.xml',
        'report/pos_sale_details.xml',
        'report/distributed_credit_report.xml',
        'views/distributed_credit_export_actions.xml',
        'wizards/partner_risk_exceeded_view.xml',
        'wizards/crm_field_visit_confirm_wizard_view.xml',
        'wizards/crm_material_request_partner_wizzard_views.xml',
        'wizards/crm_material_auditor_assign_wizard_views.xml',
        'wizards/sale_order_discount_views.xml',
        'wizards/product_stock_lookup_views.xml',
        'wizards/branch_cash_cut_views.xml',
        'report/branch_cash_cut.xml',
        'views/ppd_receivable_report_views.xml',
        'views/customer_advance_report_views.xml',
        'views/sales_collection_report_views.xml',
        'views/invoice_commission_cost_views.xml',
        # Reportes y vistas de actividades
        'views/mail_activity_views.xml',
        'views/mail_activity_menu_views.xml',
        'views/pos_order_views.xml',
        'views/accounting_menu_sections.xml',
        'views/commission_settings_views.xml',
        'data/commission_ranges.xml',
        'report/vendor_monthly_payment.xml',
        'report/vendor_document_reports.xml',
        'data/advance_accounting_data.xml',
    ],
    'demo': [],
    "installable": True,
    "application": False,
}
