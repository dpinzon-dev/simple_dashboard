# Simple Dashboard — Odoo 19

Ready-made basic charts for a business using Odoo 19. Review sales, products
and stock in predefined views without designing charts or building a dashboard
from scratch. Choose a date range and currency to explore the information
your Odoo records already contain. The application menu is **My Business**
(**Mi Negocio** in Spanish).

Additional inventory and purchase planning tools are available when needed;
you can use the basic charts without configuring those planning settings.

## Requirements and installation

Requires Odoo 19 with `point_of_sale`, `sale_margin`, `purchase_stock`, `stock`
and `account`. Copy `simple_dashboard` into your addons path, restart Odoo,
update the apps list and install **Simple Dashboard**. On an existing database,
upgrade the module after updating its files.

Internal users can open the dashboard. Values and available actions depend on
their permissions on the underlying POS, sales, purchases, stock and accounting
models. Installing this module does not grant those permissions.

## Features

- Date filters, sales, transactions, average ticket and gross margin with
  comparison against the previous period.
- Currency selector: amounts and sales charts are separated by document currency,
  with the corresponding symbol and precision. No conversion or mixed-currency total.
- Product and category rankings, customer and cashier breakdowns, payment
  methods and sales activity by time of day.
- Stock coverage, slow-moving products, replenishment alerts and receivables.
- Product purchase planning: lead time, review period, safety stock, minimums,
  order multiples, demand adjustments and shelf-life constraints.
- A replenishment action opens a request for quotation for user review.

Open a storable product's **Predicción de productos** tab with inventory
permissions to configure planning parameters. Results are computed per variant;
planning settings are shared across the template's variants.

## Calculation limits

Dashboard sales and margin use the rules implemented for confirmed Sales and
paid/done/invoiced POS orders; these indicators are not an accounting statement.
The selected dashboard period is limited to one year. Coverage uses recent
history; seasonal and statistical suggestions depend on available history and
are estimates, not a guarantee against shortages. Review suggestions before
placing orders. Validate refunds, taxes and timezones against your own data.

Choose a currency in the filters. Sales, comparisons, customers, payments,
rankings, activity and purchases include only documents in that currency from
the selected companies that the user can access. Available currencies come from
those companies and accessible documents, including archived currencies in use.
Receivables use the invoice's remaining amount in its own currency, subtracting
credit notes. Inventory value includes only companies whose base currency is
the selected currency, using each company's product cost. Physical stock,
coverage and replenishment quantities remain independent of document currency.
POS sales without a comparable cost in the selected currency are excluded from
margin, with a warning; the dashboard never converts their company cost itself.

## License and credits

GNU Affero General Public License v3 only (`AGPL-3.0-only`; Odoo: `AGPL-3`).
See `LICENSE` and `LICENCIA.md`. Complete module source is supplied here.
Modified versions offered over a network must provide corresponding source
as required by section 13. Prior LGPL grants remain valid for prior releases.

Existing author credit: **Technova**. Preserved from the original manifest.

Source repository (Odoo 19): [Simple Dashboard](https://github.com/dpinzon-dev/simple_dashboard/tree/19.0).
