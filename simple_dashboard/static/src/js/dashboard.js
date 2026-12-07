import { Component, onWillStart, useEffect, useRef, useState } from "@odoo/owl";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { formatFloat } from "@web/core/utils/numbers";
import { DateTimeInput } from "@web/core/datetime/datetime_input";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useOwnedDialogs, useService } from "@web/core/utils/hooks";
import { SelectCreateDialog } from "@web/views/view_dialogs/select_create_dialog";
import { useChartJs } from "./chart_hook";

const { DateTime } = luxon;
const CHART_COLORS = ["#875A7B", "#017E84", "#F06050", "#F4A460", "#5B899E", "#6CC1ED", "#814968", "#EB7E7F", "#2C8397"];

export class KpiCard extends Component {
    static template = "simple_dashboard.KpiCard";
    static props = {
        title: String, value: [String, Number],
        delta: { type: [Number, { value: null }], optional: true },
        deltaLabel: { type: String, optional: true }, subtitle: { type: String, optional: true },
        warning: { type: String, optional: true }, icon: { type: String, optional: true }, variant: { type: String, optional: true },
    };
    get hasDelta() { return typeof this.props.delta === "number"; }
    get deltaClass() { const d = this.props.delta; if (!d) return "o_sd_delta_flat"; return d > 0 ? "o_sd_delta_up" : "o_sd_delta_down"; }
    get deltaIcon() { const d = this.props.delta; if (!d) return "fa-minus"; return d > 0 ? "fa-arrow-up" : "fa-arrow-down"; }
    get deltaText() { return `${Math.abs(this.props.delta).toFixed(1)}%`; }
}

export class SimpleDashboard extends Component {
    static template = "simple_dashboard.Dashboard";
    static components = { DateTimeInput, KpiCard, AutoComplete };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        this.charts = useChartJs();
        
        this.topProductsRef = useRef("topProductsChart");
        this.categoriesRef = useRef("categoriesChart");
        this.dailySalesRef = useRef("dailySalesChart");
        this.paymentRef = useRef("paymentChart");
        this.cashierRef = useRef("cashierChart");
        this.hourRef = useRef("hourChart");
        this.weekdaySalesRef = useRef("weekdaySalesChart");
        this.trafficRef = useRef("trafficChart");
        this.bottomProductsRef = useRef("bottomProductsChart");
        this.categoryMarginRef = useRef("categoryMarginChart");
        this.vendorPurchasesRef = useRef("vendorPurchasesChart");

        this._requestId = 0;
        this.labels = this.buildLabels();
        this.filters = [
            { key: "today", label: _t("Today") }, { key: "yesterday", label: _t("Yesterday") },
            { key: "week", label: _t("This week") },
            { key: "month", label: _t("This month") }, { key: "year", label: _t("This year") },
        ];
        const range = this.computeRange("today");
        
        this.state = useState({
            data: null, error: null, loading: false,
            currencyId: null,
            dateFilter: "today", dateFrom: range.from, dateTo: range.to, dirty: false,
            activeTab: "summary", 
            coverageData: null, coverageLoading: false,
            coverageProductName: '',
            hourMetric: 'amount',
            topProductMetric: 'amount',
            bottomProductMetric: 'amount',
        });

        this.addDialog = useOwnedDialogs();
        this.productSources = [
            {
                options: async (term) => {
                    const matches = await this.orm.call("product.product", "name_search", [], {
                        name: term,
                        domain: [],
                        operator: "ilike",
                        limit: 10,
                    });
                    return [
                        ...matches.map(([id, displayName]) => ({
                            label: displayName,
                            onSelect: () => this.onProductSelected({
                                id,
                                display_name: displayName,
                            }),
                        })),
                        {
                            label: _t("Search more..."),
                            onSelect: () => this.openProductSearch(term),
                        },
                    ];
                },
            },
        ];

        onWillStart(async () => {
            await this.loadDashboardData();
        });
        useEffect(() => this.renderCharts(), () => [
            this.state.data,
            this.state.activeTab,
            this.state.topProductMetric,
            this.state.bottomProductMetric,
        ]);
    }

    buildLabels() {
        return {
            apply: _t("Apply"), refresh: _t("Refresh"), loading: _t("Loading"),
            currency: _t("Currency"),
            currencyScope: _t("Amounts and sales charts use the selected document currency, without conversion. Stock quantities cover the selected companies; inventory value includes only companies using this currency."),
            previousPeriod: _t("Previous period"), nextPeriod: _t("Next period"),
            netSales: _t("Net sales"), transactions: _t("Transactions"), averageTicket: _t("Average ticket"),
            grossMargin: _t("Gross margin"), vsPrevious: _t("vs previous"), noSalesPeriod: _t("No sales data for this period."),
            noData: _t("No data for this period"), topProducts: _t("Top 5 products"), salesByCategory: _t("Sales by category"),
            dailySales: _t("Daily Sales Evolution"), monthlySales: _t("Monthly Sales Evolution"),
            inventorySection: _t("Inventory and purchasing"), inventoryValue: _t("Inventory value"), atCost: _t("Valued at cost"),
            purchasesInTransit: _t("Purchases in transit"), awaitingReceipt: _t("Confirmed, not yet received"),
            replenishmentAlerts: _t("Replenishment alerts"), createPo: _t("Create PO"), noAlerts: _t("No products below reorder point."),
            accountsReceivable: _t("Accounts receivable"), pendingCollection: _t("Pending collection"),
            latestSales: _t("Latest sales"), noSales: _t("No sales yet."), pos: _t("POS"), sale: _t("Sale"),
            tabSummary: _t("Summary"), tabSales: _t("Sales & Operation"), tabProducts: _t("Products & Margins"), tabInventory: _t("Inventory & Purchases"),
            paymentMethods: _t("Payment Methods"), salesByCashier: _t("Sales by Cashier"), salesByHour: _t("Sales by Hour"),
            salesByWeekday: _t("Sales by Day of the Week"),
            weekdaySalesUpdateRequired: _t("Restart the Odoo service and upgrade Simple Dashboard to load weekday sales."),
            customerTraffic: _t("Customer Traffic (15 min)"),
            expectedReferenceDescription: _t("Expected total (comparable weekdays, 12 weeks)"),
            uomBreakdown: _t("Kilos vs Units Sold"), kilos: _t("Kilos"), units: _t("Units"),
            topCustomers: _t("Top 5 Customers"),
            bottomProducts: _t("Bottom 5 Products (Slow Movers)"), marginByCategory: _t("Margin by Category"),
            deadStock: _t("Dead Stock (No sales in 30 days)"), noDeadStock: _t("All stock has moved recently."),
            coverageTitle: _t("Product Stock Coverage"), searchProduct: _t("Search a product..."),
            maxDateRange: _t("The date range cannot exceed one year."),
            daysLeft: _t("Days of Stock"), available: _t("Available"), dailySalesLabel: _t("Avg Daily Sales"),
            suggestedOrder: _t("Suggested Order (30 days)"),
            seasonalSuggestedOrder: _t("Purchase recommendation"),
            seasonalSuggestionBasis: _t("Supplier lead time, safety stock, scheduled movements and demand"),
            purchasesByVendor: _t("Purchases by Vendor"),
            coverageMethods: _t("30-day coverage and purchase planning"),
            viewMoney: _t("Money"), viewQty: _t("Quantity"),
            ordersCount: _t("Orders"),
        };
    }

    computeRange(filterKey) {
        const now = DateTime.now();
        if (filterKey === "yesterday") {
            const yesterday = now.minus({ days: 1 });
            return { from: yesterday.toISODate(), to: yesterday.toISODate() };
        }
        const unit = { today: "day", week: "week", month: "month", year: "year" }[filterKey] || "day";
        return { from: now.startOf(unit).toISODate(), to: now.endOf(unit).toISODate() };
    }

    get showWeekdaySales() {
        const period = this.state.data?.period;
        return Boolean(
            period?.date_from && period?.date_to && period.date_from < period.date_to
        );
    }

    get dateFromValue() { return DateTime.fromISO(this.state.dateFrom); }
    get dateToValue() { return DateTime.fromISO(this.state.dateTo); }

    setTab(tab) { this.state.activeTab = tab; }

    setHourMetric(metric) {
        this.state.hourMetric = metric;
        this.renderCharts();
    }

    setTopProductMetric(metric) {
        this.state.topProductMetric = metric;
    }

    setBottomProductMetric(metric) {
        this.state.bottomProductMetric = metric;
    }

    async loadDashboardData() {
        const requestId = ++this._requestId;
        this.state.loading = true;
        try {
            const data = await this.orm.call("simple.dashboard", "get_dashboard_data", [this.state.dateFrom, this.state.dateTo, this.state.currencyId]);
            if (requestId !== this._requestId) return;
            if (data.error) { this.showError(data.error); } else {
                this.state.error = null;
                this.state.data = data;
                this.state.currencyId = data.currency_id;
            }
        } catch (error) {
            if (requestId !== this._requestId) return;
            this.showError(_t("The dashboard could not be loaded."));
        } finally {
            if (requestId === this._requestId) this.state.loading = false;
        }
    }

    async openProductSearch(term) {
        let dynamicFilters = [];
        if (term) {
            try {
                const matches = await this.orm.call("product.product", "name_search", [], {
                    name: term,
                    domain: [],
                    operator: "ilike",
                    limit: 320,
                });
                dynamicFilters = [{
                    description: _t("Quick search: %s", term),
                    domain: [["id", "in", matches.map(([id]) => id)]],
                }];
            } catch (error) {
                this.notification.add(_t("Could not search products."), { type: "danger" });
                return;
            }
        }

        this.addDialog(SelectCreateDialog, {
            title: _t("Search products"),
            resModel: "product.product",
            domain: [],
            context: {},
            dynamicFilters,
            multiSelect: false,
            noCreate: true,
            onSelected: async (ids) => {
                const [productId] = ids;
                if (!productId) {
                    return;
                }
                try {
                    const [product] = await this.orm.read(
                        "product.product",
                        [productId],
                        ["id", "display_name"]
                    );
                    if (product) {
                        await this.onProductSelected(product);
                    }
                } catch (error) {
                    this.notification.add(_t("Could not load product coverage."), { type: "danger" });
                }
            },
        });
    }

    async onProductSelected(product) {
        this.state.coverageProductName = product.display_name;
        this.state.coverageLoading = true;
        try {
            const res = await this.orm.call("simple.dashboard", "get_product_coverage", [product.id]);
            this.state.coverageData = res.error ? null : res;
            if (res.error) this.notification.add(res.error, { type: "danger" });
        } catch (e) {
            this.notification.add(_t("Error searching product."), { type: "danger" });
        } finally {
            this.state.coverageLoading = false;
        }
    }

    showError(msg) { 
        this.state.error = msg; 
        this.state.data = null; 
        this.notification.add(msg, { type: "danger" }); 
    }

    onFilterClick(key) { 
        const r = this.computeRange(key); 
        this.state.dateFilter = key; 
        this.state.dateFrom = r.from; 
        this.state.dateTo = r.to; 
        this.state.dirty = false; 
        this.loadDashboardData(); 
    }

    navigatePeriod(direction) {
        const from = DateTime.fromISO(this.state.dateFrom);
        const to = DateTime.fromISO(this.state.dateTo);
        const filter = this.state.dateFilter;
        let nextFrom;
        let nextTo;

        if (["week", "month", "year"].includes(filter)) {
            const shifted = from.startOf(filter).plus({ [filter]: direction });
            nextFrom = shifted.startOf(filter);
            nextTo = shifted.endOf(filter);
        } else if (filter === "today" || filter === "yesterday") {
            nextFrom = from.plus({ days: direction });
            nextTo = nextFrom;
        } else {
            const days = Math.round(to.diff(from, "days").days) + 1;
            nextFrom = from.plus({ days: days * direction });
            nextTo = to.plus({ days: days * direction });
        }

        const maxNextTo = nextFrom.plus({ years: 1 }).minus({ days: 1 });
        if (nextTo > maxNextTo) {
            nextTo = maxNextTo;
            this.notification.add(this.labels.maxDateRange, { type: "warning" });
        }
        this.state.dateFrom = nextFrom.toISODate();
        this.state.dateTo = nextTo.toISODate();
        if (filter === "today" || filter === "yesterday") {
            const today = DateTime.now();
            this.state.dateFilter = nextFrom.hasSame(today, "day")
                ? "today"
                : nextFrom.hasSame(today.minus({ days: 1 }), "day") ? "yesterday" : "custom";
        }
        this.state.dirty = false;
        this.loadDashboardData();
    }

    onDateFromChange(d) { 
        if (!d) return; 
        const from = d.startOf("day");
        const currentTo = DateTime.fromISO(this.state.dateTo);
        const maxTo = from.plus({ years: 1 }).minus({ days: 1 });
        this.state.dateFrom = from.toISODate();
        if (currentTo < from) {
            this.state.dateTo = this.state.dateFrom;
        } else if (currentTo > maxTo) {
            this.state.dateTo = maxTo.toISODate();
            this.notification.add(this.labels.maxDateRange, { type: "warning" });
        }
        this.state.dateFilter = "custom"; 
        this.state.dirty = true; 
    }

    onDateToChange(d) { 
        if (!d) return; 
        const to = d.startOf("day");
        const from = DateTime.fromISO(this.state.dateFrom);
        const maxTo = from.plus({ years: 1 }).minus({ days: 1 });
        if (to < from) {
            this.state.dateFrom = to.toISODate();
            this.state.dateTo = this.state.dateFrom;
        } else if (to > maxTo) {
            this.state.dateTo = maxTo.toISODate();
            this.notification.add(this.labels.maxDateRange, { type: "warning" });
        } else {
            this.state.dateTo = to.toISODate();
        }
        this.state.dateFilter = "custom"; 
        this.state.dirty = true; 
    }

    onApplyFilter() { 
        if (!this.state.dirty || this.state.loading) return; 
        this.state.dirty = false; 
        this.loadDashboardData(); 
    }

    onRefresh() { this.loadDashboardData(); }

    async onCreatePurchaseOrder(rule) {
        try {
            const action = await this.orm.call("simple.dashboard", "action_create_purchase_order", [rule.orderpoint_id]);
            await this.action.doAction(action);
        } catch (error) {
            this.notification.add(_t("The purchase order could not be prepared."), { type: "danger" });
        }
    }

    openSale(sale) { 
        this.action.doAction({ type: "ir.actions.act_window", res_model: sale.res_model, res_id: sale.id, views: [[false, "form"]], target: "current" }); 
    }

    async onCurrencyChange(event) {
        this.state.currencyId = Number(event.target.value);
        await this.loadDashboardData();
    }

    formatMoney(v) {
        const data = this.state.data;
        const currency = data?.currencies.find(item => item.id === data.currency_id);
        if (!currency) return formatFloat(v || 0);
        const amount = formatFloat(v || 0, { digits: [69, currency.decimal_places] });
        return currency.position === "before"
            ? `${currency.symbol}\u00a0${amount}` : `${amount}\u00a0${currency.symbol}`;
    }
    formatPercent(v) { return `${(v || 0).toFixed(1)}%`; }
    formatQty(v) { return String(Math.round((v || 0) * 100) / 100); }
    formatSaleDate(v) { return formatDateTime(deserializeDateTime(v)); }

    formatHour(value) {
        // Slots already represent the user's local time; keep that wall time.
        const time = DateTime.fromISO(`2000-01-01T${value}`, { zone: "UTC" });
        return time.isValid ? time.toFormat(localization.timeFormat) : value;
    }

    salesEvolutionTitle(data) {
        return data.daily_sales_period === "month" ? this.labels.monthlySales : this.labels.dailySales;
    }
    
    salesSubtitle(kpi) { 
        return kpi.delta === null ? _t("No sales in previous period") : _t("Previous: %s", this.formatMoney(kpi.previous)); 
    }
    marginSubtitle(kpi) { return _t("Margin: %s", this.formatPercent(kpi.percent)); }
    marginWarning(kpi) { return !kpi.excluded_sales ? undefined : _t("%s of sales have no cost in this currency and are excluded from margin", this.formatMoney(kpi.excluded_sales)); }
    alertSummary(rule) { return _t("On hand: %(h)s · Forecast: %(f)s · Min: %(m)s", { h: this.formatQty(rule.qty_on_hand), f: this.formatQty(rule.qty_forecast), m: this.formatQty(rule.min_qty) }); }

    renderCharts() {
        const data = this.state.data;
        if (!data) { this.charts.destroyAll(); return; }
        const tab = this.state.activeTab;

        if (tab === "summary") {
            this.renderDailySales(data.summary_data);
            this.renderTopProducts(data.summary_data);
            this.renderCategories(data.summary_data);
        } else if (tab === "sales") {
            this.renderPayments(data.sales_data);
            this.renderCashiers(data.sales_data);
            this.renderWeekdaySales(data.sales_data);
            this.renderHours(data.sales_data);
            this.renderTraffic(data.sales_data);
        } else if (tab === "products") {
            this.renderBottomProducts(data.products_data);
            this.renderCategoryMargin(data.products_data);
        } else if (tab === "inventory") {
            this.renderVendorPurchases(data.inventory_data);
        }
    }

    renderDailySales(data) {
        if (!data.daily_sales || !data.daily_sales.length) return this.charts.destroy("daily_sales");
        const period = data.daily_sales_period;
        const labels = data.daily_sales.map((item) => {
            const date = period === "month"
                ? DateTime.fromFormat(item.date, "yyyy-MM")
                : DateTime.fromISO(item.date);
            return date.toLocaleString(period === "month"
                ? { month: "short", year: "numeric" }
                : { day: "numeric", month: "short" });
        });
        this.charts.render("daily_sales", this.dailySalesRef.el, {
            type: "line",
            data: {
                labels,
                datasets: [{ label: _t("Sales"), data: data.daily_sales.map(d => d.amount), borderColor: CHART_COLORS[0], backgroundColor: "rgba(135, 90, 123, 0.1)", fill: true, tension: 0.3 }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        callbacks: {
                            title: (items) => {
                                const value = data.daily_sales[items[0].dataIndex].date;
                                const date = period === "month"
                                    ? DateTime.fromFormat(value, "yyyy-MM")
                                    : DateTime.fromISO(value);
                                return date.toLocaleString(period === "month"
                                    ? { month: "long", year: "numeric" }
                                    : DateTime.DATE_MED);
                            },
                            label: (context) => this.formatMoney(context.parsed.y),
                        },
                    },
                },
                scales: { x: { ticks: { autoSkip: true, maxTicksLimit: Math.min(12, labels.length) } } },
            }
        });
    }

    renderTopProducts(data) {
        if (!data.top_products.length) return this.charts.destroy("top");
        const isMoney = this.state.topProductMetric === "amount";
        this.charts.render("top", this.topProductsRef.el, {
            type: "bar",
            data: {
                labels: data.top_products.map((product) => product.name),
                datasets: [{
                    label: isMoney ? _t("Sales") : _t("Quantity"),
                    data: data.top_products.map((product) => isMoney ? product.amount : product.qty),
                    backgroundColor: CHART_COLORS[1],
                    borderRadius: 6,
                }],
            },
            options: {
                indexAxis: "y",
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        callbacks: {
                            label: (context) => isMoney
                                ? this.formatMoney(context.parsed.x)
                                : this.formatQty(context.parsed.x),
                        },
                    },
                },
            },
        });
    }

    renderCategories(data) {
        if (!data.categories.length) return this.charts.destroy("categories");
        this.charts.render("categories", this.categoriesRef.el, { type: "doughnut", data: { labels: data.categories.map(c => c.name), datasets: [{ data: data.categories.map(c => c.amount), backgroundColor: CHART_COLORS, borderWidth: 2 }] }, options: { responsive: true, maintainAspectRatio: false, cutout: "62%" } });
    }

    renderPayments(data) {
        if (!data.payments.length) return this.charts.destroy("payments");
        this.charts.render("payments", this.paymentRef.el, { type: "pie", data: { labels: data.payments.map(p => p.name), datasets: [{ data: data.payments.map(p => p.amount), backgroundColor: CHART_COLORS }] }, options: { responsive: true, maintainAspectRatio: false } });
    }

    renderCashiers(data) {
        if (!data.cashiers.length) return this.charts.destroy("cashiers");
        this.charts.render("cashiers", this.cashierRef.el, { type: "bar", data: { labels: data.cashiers.map(c => c.name), datasets: [{ label: _t("Sales"), data: data.cashiers.map(c => c.amount), backgroundColor: CHART_COLORS[2], borderRadius: 4 }] }, options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } } });
    }

    renderWeekdaySales(data) {
        const rows = data.weekday_sales;
        if (!rows || !rows.length) return this.charts.destroy("weekday_sales");
        const datasets = [{
            label: _t("Sales"),
            data: rows.map(row => row.amount),
            backgroundColor: CHART_COLORS[3],
            borderRadius: 4,
            barPercentage: 0.6,
            grouped: false,
            order: 0,
        }];
        if (rows.some(row => row.average_amount !== undefined)) {
            datasets.push({
                label: _t("Expected reference"),
                data: rows.map(row => row.average_amount),
                backgroundColor: "rgba(244, 164, 96, 0.3)",
                borderColor: "rgba(244, 164, 96, 0.5)",
                borderWidth: 1,
                borderRadius: 4,
                barPercentage: 0.95,
                grouped: false,
                clip: 0,
                order: 1,
            });
        }
        const monday = DateTime.fromISO("2024-01-01");
        this.charts.render("weekday_sales", this.weekdaySalesRef.el, {
            type: "bar",
            data: {
                labels: rows.map(row => monday.plus({ days: row.weekday }).toFormat("cccc")),
                datasets,
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: "index", intersect: false },
                scales: { y: this.getPeriodValueScale(datasets[0].data) },
                plugins: {
                    legend: { display: datasets.length > 1 },
                    tooltip: {
                        callbacks: {
                            label: context => `${context.dataset.label}: ${this.formatMoney(context.parsed.y)}`,
                        },
                    },
                },
            },
        });
    }

    getPeriodValueScale(values) {
        const minimum = Math.min(0, ...values);
        const maximum = Math.max(0, ...values);
        const padding = (maximum - minimum) * 0.1;
        return {
            min: minimum < 0 ? minimum - padding : 0,
            max: maximum > 0 ? maximum + padding : minimum < 0 ? 0 : 1,
        };
    }

    renderHours(data) {
        if (!data.hours.length) return this.charts.destroy("hours");
        const isMoney = this.state.hourMetric === "amount";
        const datasets = [{
            label: isMoney ? _t("Sales") : _t("Units"),
            data: data.hours.map(h => isMoney ? h.amount : h.qty),
            borderColor: CHART_COLORS[3],
            tension: 0.3,
            fill: false,
            order: 0,
        }];
        if (data.hours.some(h => h.average_amount !== undefined)) {
            datasets.push({
                label: _t("Expected reference"),
                clip: 0,
                data: data.hours.map(h => isMoney ? h.average_amount : h.average_qty),
                borderColor: "rgba(244, 164, 96, 0.4)",
                backgroundColor: "rgba(244, 164, 96, 0.08)",
                borderDash: [6, 4],
                borderWidth: 3,
                pointRadius: 0,
                tension: 0.3,
                fill: true,
                order: 1,
            });
        }
        this.charts.render("hours", this.hourRef.el, {
            type: "line",
            data: {
                labels: data.hours.map(h => this.formatHour(h.hour)),
                datasets,
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: "index", intersect: false },
                scales: { y: this.getPeriodValueScale(datasets[0].data) },
                plugins: {
                    tooltip: {
                        callbacks: {
                            label: (ctx) => {
                                const value = isMoney
                                    ? this.formatMoney(ctx.parsed.y)
                                    : this.formatQty(ctx.parsed.y);
                                return `${ctx.dataset.label}: ${value}`;
                            },
                        },
                    },
                },
            },
        });
    }

    renderTraffic(data) {
        if (!data.traffic || !data.traffic.length) return this.charts.destroy("traffic");
        const datasets = [{
            label: _t("Orders"),
            data: data.traffic.map(t => t.count),
            backgroundColor: CHART_COLORS[4],
            borderRadius: 4,
            barPercentage: 0.6,
            grouped: false,
            order: 0,
        }];
        if (data.traffic.some(t => t.average_count !== undefined)) {
            datasets.push({
                label: _t("Expected reference"),
                clip: 0,
                data: data.traffic.map(t => t.average_count),
                backgroundColor: "rgba(91, 137, 158, 0.3)",
                borderColor: "rgba(91, 137, 158, 0.5)",
                borderWidth: 1,
                borderRadius: 4,
                barPercentage: 0.95,
                grouped: false,
                order: 1,
            });
        }
        this.charts.render("traffic", this.trafficRef.el, {
            type: "bar",
            data: {
                labels: data.traffic.map(t => this.formatHour(t.time)),
                datasets,
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: { mode: "index", intersect: false },
                scales: { y: this.getPeriodValueScale(datasets[0].data) },
                plugins: { legend: { display: datasets.length > 1 } },
            },
        });
    }

    renderBottomProducts(data) {
        const isMoney = this.state.bottomProductMetric === "amount";
        const products = isMoney ? data.bottom_products : data.bottom_products_by_qty;
        if (!products.length) return this.charts.destroy("bottom");
        this.charts.render("bottom", this.bottomProductsRef.el, {
            type: "bar",
            data: {
                labels: products.map((product) => product.name),
                datasets: [{
                    label: isMoney ? _t("Sales") : _t("Quantity"),
                    data: products.map((product) => isMoney ? product.amount : product.qty),
                    backgroundColor: CHART_COLORS[5],
                    borderRadius: 6,
                }],
            },
            options: {
                indexAxis: "y",
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        callbacks: {
                            label: (context) => isMoney
                                ? this.formatMoney(context.parsed.x)
                                : this.formatQty(context.parsed.x),
                        },
                    },
                },
            },
        });
    }

    renderCategoryMargin(data) {
        if (!data.category_margins.length) return this.charts.destroy("cat_margin");
        this.charts.render("cat_margin", this.categoryMarginRef.el, { type: "bar", data: { labels: data.category_margins.map(c => c.name), datasets: [{ label: _t("% Margin"), data: data.category_margins.map(c => c.margin_pct), backgroundColor: CHART_COLORS[6], borderRadius: 4 }] }, options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true, max: 100 } } } });
    }

    renderVendorPurchases(data) {
        if (!data.vendor_purchases.length) return this.charts.destroy("vendors");
        this.charts.render("vendors", this.vendorPurchasesRef.el, { type: "bar", data: { labels: data.vendor_purchases.map(v => v.name), datasets: [{ data: data.vendor_purchases.map(v => v.amount), backgroundColor: CHART_COLORS[7], borderRadius: 4 }] }, options: { indexAxis: "y", responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } } });
    }
}

registry.category("actions").add("simple_dashboard.main", SimpleDashboard);
