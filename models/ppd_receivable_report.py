from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from io import BytesIO
from unicodedata import combining, normalize

from PIL import Image

from odoo import _, api, fields, models
from odoo.fields import Domain
from odoo.tools import format_amount


HANDLER = 'account.ppd.receivable.report.handler'


class PpdReceivableReport(models.Model):
    _inherit = 'account.report'

    @api.model
    def _setup_ppd_receivable_report(self):
        """Copy the native aging hierarchy once, retaining its reconciliation engine."""
        report = self.env.ref('entintados_pdv.ppd_receivable_report', raise_if_not_found=False)
        if not report:
            report = self.env.ref('account_reports.aged_receivable_report').copy()
            self.env['ir.model.data'].create({
                'module': 'entintados_pdv', 'name': 'ppd_receivable_report',
                'model': 'account.report', 'res_id': report.id, 'noupdate': True,
            })
        report.write({
            'name': 'Cuentas por cobrar PPD',
            'root_report_id': False,
            'custom_handler_model_id': self.env['ir.model']._get_id(HANDLER),
            # Native computed filter fields are not retained by report.copy().
            # Aging must include all invoices through the cutoff, not just one month.
            'filter_date_range': False,
            'default_opening_date_filter': 'today',
            'filter_unfold_all': True,
            'filter_partner': True,
            'filter_period_comparison': False,
            'filter_account_type': 'receivable',
            'filter_hierarchy': 'never',
            'filter_multi_company': 'selector',
            'filter_show_draft': False,
        })
        # The native copy retains translated titles, including Latin American Spanish.
        for code, _name in self.env['res.lang'].get_installed():
            if code.startswith('es'):
                report.with_context(lang=code).name = 'Cuentas por cobrar PPD'
        if not report.column_ids.filtered(lambda c: c.expression_label == 'ppd_credit_limit'):
            self.env['account.report.column'].create({
                'report_id': report.id, 'name': 'Límite de crédito',
                'expression_label': 'ppd_credit_limit', 'figure_type': 'monetary',
                'sequence': 0, 'sortable': False,
            })
        extra_columns = [('ppd_credit_days', 'Días de crédito', 'integer'),
                         ('ppd_due_date', 'Fecha de vencimiento', 'date'),
                         ('ppd_days_overdue', 'Días de vencimiento', 'integer')]
        for label, name, figure_type in extra_columns:
            if not report.column_ids.filtered(lambda c: c.expression_label == label):
                self.env['account.report.column'].create({
                    'report_id': report.id, 'name': name, 'expression_label': label,
                    'figure_type': figure_type, 'sortable': False,
                })
        # El límite va primero: una columna recién creada queda al final de `column_ids` sin importar su secuencia.
        credit_limit = report.column_ids.filtered(lambda c: c.expression_label == 'ppd_credit_limit')
        extra_labels = {label for label, _name, _figure_type in extra_columns}
        columns = [credit_limit, *(report.column_ids - credit_limit).filtered(
            lambda c: c.expression_label not in extra_labels)]
        invoice_index = next(i for i, c in enumerate(columns) if c.expression_label == 'invoice_date')
        for offset, (label, _name, _figure_type) in enumerate(extra_columns, 1):
            columns.insert(invoice_index + offset,
                           report.column_ids.filtered(lambda c: c.expression_label == label))
        for index, column in enumerate(columns):
            column.sequence = index * 10

    def _init_options_date(self, options, previous_options):
        if self.custom_handler_model_name == HANDLER and previous_options.get('is_opening_report'):
            # Reset the browser's remembered date only when entering the report.
            previous_options = {**previous_options, 'date': {}}
        return super()._init_options_date(options, previous_options)

    def export_to_pdf(self, options):
        report = self
        if self.custom_handler_model_name == HANDLER:
            report = self.with_context(ppd_receivable_pdf=True)
        return super(PpdReceivableReport, report).export_to_pdf(options)

    def _get_pdf_export_html(self, options, lines, additional_context=None, template=None):
        if self.custom_handler_model_name == HANDLER:
            root_ids = {line['id'] for line in lines if not line.get('parent_id')}
            lines = [line for line in lines if self._get_markup(line['id']) != 'total'
                     or line.get('parent_id') in root_ids]
            options = {**options, 'custom_display_config': {
                **options['custom_display_config'], 'pdf_export': {
                    **options['custom_display_config'].get('pdf_export', {}),
                    'pdf_export_main': 'entintados_pdv.ppd_receivable_pdf_layout',
                    'company_information': 'entintados_pdv.ppd_receivable_pdf_company',
                    'pdf_export_filters': 'entintados_pdv.ppd_receivable_pdf_filters',
                },
            }}
            limit = None
            partner_ids = options.get('partner_ids') or []
            if len(partner_ids) == 1:
                partner = self.env['res.partner'].browse(int(partner_ids[0])).exists()
                if partner:
                    companies = self.env['res.company'].browse(self.get_report_company_ids(options))
                    currency = self.env.company.currency_id
                    date = fields.Date.to_date(options['date']['date_to'])
                    amount = self.env[HANDLER]._credit_limit(partner, companies, currency, date)
                    limit = format_amount(self.env, amount, currency)
            company = self.env.company.with_context(bin_size=False, bin_size_logo=False, bin_size_image_1920=False)
            logo = company.logo or company._get_logo()
            try:
                with Image.open(BytesIO(b64decode(logo, validate=True))) as image:
                    png = BytesIO()
                    image.convert('RGBA').save(png, format='PNG')
                    logo = b64encode(png.getvalue())
            except (Base64Error, OSError):
                logo = company._get_logo()
            additional_context = {
                **(additional_context or {}),
                'ppd_customer_credit_limit': limit,
                'ppd_company_logo': logo,
            }
        return super()._get_pdf_export_html(options, lines, additional_context, template)

    def _get_options_domain(self, options, date_scope):
        domain = super()._get_options_domain(options, date_scope)
        if self.custom_handler_model_name == HANDLER:
            domain &= Domain([
                ('move_id.move_type', '=', 'out_invoice'),
                ('move_id.state', '=', 'posted'),
                ('move_id.l10n_mx_edi_payment_policy', '=', 'PPD'),
                ('move_id.commercial_partner_id.is_credit', '=', True),
            ])
        return domain


class PpdReceivableReportHandler(models.AbstractModel):
    _name = HANDLER
    _inherit = 'account.aged.receivable.report.handler'
    _description = 'Cuentas por cobrar PPD de clientes de crédito'

    def _get_custom_groupby_map(self):
        groupby_map = super()._get_custom_groupby_map()
        if self.env.context.get('ppd_receivable_pdf'):
            return groupby_map
        return {
            **groupby_map,
            'partner_id': {
                'model': 'res.partner',
                'domain_builder': lambda partner_id: [('partner_id', '=', partner_id)],
                'label_builder': self._ppd_customer_labels,
            },
        }

    def _ppd_customer_labels(self, partner_ids):
        partners = self.env['res.partner'].browse([partner_id for partner_id in partner_ids if partner_id])
        partners = partners.sorted(lambda partner: (
            ''.join(char for char in normalize('NFD', partner.name or '') if not combining(char)).casefold(),
            partner.id,
        ))
        labels = {
            partner.id: f'{partner.name or partner.display_name} · {partner.company_registry}'
            if partner.company_registry else partner.display_name
            for partner in partners
        }
        if None in partner_ids:
            labels[None] = _('Unknown')
        return labels

    def _credit_limit(self, partner, companies, currency, date):
        commercial = partner.commercial_partner_id
        return sum(
            (customer.risk_currency_id or customer.env.company.currency_id)._convert(
                customer.credit_limit, currency, customer.env.company, date,
            )
            for customer in (commercial.with_company(company) for company in companies)
        )

    def _custom_options_initializer(self, report, options, previous_options):
        super()._custom_options_initializer(report, options, previous_options)
        if self.env.context.get('ppd_receivable_pdf'):
            options['columns'] = [column for column in options['columns']
                                  if column['expression_label'] not in ('ppd_credit_limit', 'ppd_credit_days')]
        options['custom_display_config']['templates']['AccountReportLineCell'] = (
            'entintados_pdv.PpdReceivableLineCell'
        )
        if self.env.context.get('ppd_receivable_pdf'):
            return
        options['custom_display_config']['templates']['AccountReportHeader'] = 'entintados_pdv.PpdReceivableHeader'
        options['ppd_header_company_id'] = self.env.company.id
        options['order_column'] = None
        for column in options['columns']:
            column['sortable'] = False

    def _custom_line_postprocessor(self, report, options, lines):
        lines = super()._custom_line_postprocessor(report, options, lines)
        partner_lines = []
        invoice_lines = []
        for line in lines:
            # Native subtotal rows share their parent's column list.
            line['columns'] = list(line['columns'])
            model, res_id = report._get_model_info_from_id(line['id'])
            if model == 'res.partner' and res_id:
                partner_lines.append((line, res_id))
            elif model == 'account.move.line' and res_id:
                invoice_lines.append((line, res_id))
        partners = self.env['res.partner'].browse([pid for _, pid in partner_lines])
        companies = self.env['res.company'].browse(report.get_report_company_ids(options))
        currency = self.env.company.currency_id
        date = fields.Date.to_date(options['date']['date_to'])
        limits = {partner.id: self._credit_limit(partner, companies, currency, date) for partner in partners}
        # Limits belong to the customer, never to an invoice or the report total.
        for line, partner_id in partner_lines:
            for index, column in enumerate(options['columns']):
                if column['expression_label'] == 'ppd_credit_limit':
                    line['columns'][index] = report._build_column_dict(
                        limits[partner_id], column, options=options, currency=currency,
                    )
        # Use each receivable installment's actual due date, independently of aging basis.
        installments = self.env['account.move.line'].browse([rid for _, rid in invoice_lines])
        due_dates = {aml.id: aml.date_maturity or aml.move_id.invoice_date_due or aml.date
                     for aml in installments}
        invoice_dates = {aml.id: aml.move_id.invoice_date or aml.date for aml in installments}
        for line, aml_id in invoice_lines:
            due_date = due_dates[aml_id]
            values = {'ppd_due_date': due_date,
                      'ppd_credit_days': max((due_date - invoice_dates[aml_id]).days, 0),
                      'ppd_days_overdue': max((date - due_date).days, 0)}
            for index, column in enumerate(options['columns']):
                if column['expression_label'] in values:
                    line['columns'][index] = report._build_column_dict(
                        values[column['expression_label']], column, options=options,
                    )
        return lines
