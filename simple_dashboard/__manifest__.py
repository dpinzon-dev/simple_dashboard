# SPDX-License-Identifier: AGPL-3.0-only
{
    'name': 'Simple Dashboard',
    'version': '19.0.1.8.0',
    'category': 'Sales/Point of Sale',
    'summary': 'POS and sales dashboard, stock coverage and replenishment planning',
    'description': """
Business dashboard for Odoo 19 with POS and sales indicators, product rankings,
inventory coverage, receivables and replenishment estimates. Data visibility
follows the current user's access rights. Purchase suggestions are estimates
and require review. See README.md for setup, calculation limits and AGPL terms.
    """,
    'author': 'Technova',
    'website': 'https://github.com/dpinzon-dev/simple_dashboard/tree/19.0',
    'images': ['static/description/cover.png'],
    'license': 'AGPL-3',
    'depends': [
        'point_of_sale',
        'sale_margin',
        'purchase_stock',
        'stock',
        'account',
    ],
    'data': [
        'security/ir.model.access.csv',
        'views/dashboard_action.xml',
        'views/product_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'simple_dashboard/static/src/js/chart_hook.js',
            'simple_dashboard/static/src/js/dashboard.js',
            'simple_dashboard/static/src/xml/dashboard.xml',
            'simple_dashboard/static/src/scss/dashboard.scss',
        ],
    },
    'application': True,
    'installable': True,
}
