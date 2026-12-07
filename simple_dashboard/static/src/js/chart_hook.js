import { onWillStart, onWillUnmount } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";

/**
 * Gestiona instancias de Chart.js ligadas al ciclo de vida del componente.
 *
 * Cada gráfico se identifica por una clave: renderizar de nuevo con la misma
 * clave destruye la instancia anterior, y al desmontar el componente se
 * destruyen todas (evita fugas de memoria y listeners huérfanos).
 *
 * @returns {{render: Function, destroy: Function, destroyAll: Function}}
 */
export function useChartJs() {
    const charts = new Map();

    function destroy(key) {
        const chart = charts.get(key);
        if (chart) {
            chart.destroy();
            charts.delete(key);
        }
    }

    function destroyAll() {
        for (const key of [...charts.keys()]) {
            destroy(key);
        }
    }

    function render(key, canvas, config) {
        // Siempre se destruye primero: si el canvas desapareció del DOM
        // (estado vacío) no debe quedar una instancia apuntando a él.
        destroy(key);
        if (!canvas) {
            return;
        }
        if (!window.Chart) {
            console.error("Chart.js is not loaded; chart '%s' was not rendered", key);
            return;
        }
        charts.set(key, new window.Chart(canvas, config));
    }

    onWillStart(() => loadBundle("web.chartjs_lib"));
    onWillUnmount(destroyAll);

    return { render, destroy, destroyAll };
}
