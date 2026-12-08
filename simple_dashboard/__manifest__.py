# SPDX-License-Identifier: AGPL-3.0-only
{
    'name': 'Simple Dashboard',
    'version': '19.0.1.8.2',
    'category': 'Sales/Point of Sale',
    'summary': 'Ready-made basic business charts for sales, products and stock',
    'description': """
Ready-made basic business charts for Odoo 19. Review sales, products and stock
in predefined views without designing charts or building a dashboard from
scratch. Choose a period and currency to explore your business records.
Additional stock coverage and purchase planning tools are available when needed.
Data visibility follows the current user's access rights. Purchase suggestions
are estimates for review. See README.md for setup, calculation limits and AGPL terms.
    """,
    'author': 'Diego Alexander Pinzon Camargo',
    'maintainer': 'Diego Alexander Pinzon Camargo',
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
