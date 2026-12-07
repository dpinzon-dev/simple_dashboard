import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import vm from 'node:vm';

const context = vm.createContext({ luxon: { DateTime: {} } });
const implementations = {
    Component: class {}, AutoComplete: class {}, DateTimeInput: class {},
    SelectCreateDialog: class {}, registry: { category: () => ({ add() {} }) },
    formatFloat: (value, options) => value.toFixed(options?.digits[1] ?? 2),
    _t: value => value, localization: {},
};
const source = await readFile(new URL('../static/src/js/dashboard.js', import.meta.url), 'utf8');
const module = new vm.SourceTextModule(source, { context });
await module.link(async specifier => {
    const match = source.match(new RegExp('import \\{([^}]+)\\} from ["\\\']' +
        specifier.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '["\\\']'));
    const names = match[1].split(',').map(name => name.trim());
    return new vm.SyntheticModule(names, function () {
        for (const name of names) this.setExport(name, implementations[name] ?? (() => {}));
    }, { context });
});
await module.evaluate();
const prototype = module.namespace.SimpleDashboard.prototype;

function dashboard(call) {
    const instance = Object.create(prototype);
    instance.state = { currencyId: 2, dateFrom: '2026-12-01', dateTo: '2026-12-07' };
    instance._requestId = 0;
    instance.orm = { call };
    instance.showError = message => { instance.state.error = message; };
    return instance;
}

test('the selected currency is sent to the backend and the response becomes authoritative', async () => {
    const instance = dashboard(async (...args) => {
        assert.equal(args[0], 'simple.dashboard');
        assert.equal(args[1], 'get_dashboard_data');
        assert.deepEqual(Array.from(args[2]), ['2026-12-01', '2026-12-07', 2]);
        return { currency_id: 2, currencies: [] };
    });
    await instance.loadDashboardData();
    assert.equal(instance.state.data.currency_id, 2);
    assert.equal(instance.state.loading, false);
});

test('a slow response from the previous currency cannot replace the new charts', async () => {
    const requests = [];
    const instance = dashboard(() => new Promise(resolve => requests.push(resolve)));
    const first = instance.loadDashboardData();
    instance.state.currencyId = 3;
    const second = instance.loadDashboardData();
    requests[1]({ currency_id: 3, currencies: [] });
    await second;
    requests[0]({ currency_id: 2, currencies: [] });
    await first;
    assert.equal(instance.state.data.currency_id, 3);
    assert.equal(instance.state.currencyId, 3);
    assert.equal(instance.state.loading, false);
});

test('symbols, positions and precision come from the selected currency metadata', () => {
    const instance = dashboard();
    for (const [currency, expected] of [
        [{ id: 1, symbol: '$', position: 'before', decimal_places: 2 }, '$\u00a01234.00'],
        [{ id: 2, symbol: '€', position: 'after', decimal_places: 2 }, '1234.00\u00a0€'],
        [{ id: 3, symbol: '¥', position: 'before', decimal_places: 0 }, '¥\u00a01234'],
    ]) {
        instance.state.data = { currency_id: currency.id, currencies: [currency] };
        assert.equal(instance.formatMoney(1234), expected);
    }
});

test('currency change reloads using the numeric identifier', async () => {
    const instance = dashboard(async (_model, _method, args) => {
        assert.equal(args[2], 3);
        return { currency_id: 3, currencies: [] };
    });
    await instance.onCurrencyChange({ target: { value: '3' } });
    assert.equal(instance.state.currencyId, 3);
});
