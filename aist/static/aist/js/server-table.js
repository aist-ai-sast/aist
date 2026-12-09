/*
 * Server-side ordering and paging for a DataTables table.
 *
 * The browser never sorts or slices rows: each draw asks the endpoint for one page in one column's
 * order, as `ordering=<key>` or `ordering=-<key>` with `offset`/`limit` and the search box's text,
 * the parameters the Launch Scheduling list endpoints read. Each answers one page as
 * `{count, results}`, `count` being every row the filters keep.
 *
 * A column's ordering key is its header cell's `data-sort-key`; a column without one is not sortable.
 *
 *   $(table).DataTable({
 *       columnDefs: [{orderable: false, targets: aistServerTable.unsortedColumns(table)}],
 *       ajax: aistServerTable({
 *           table: table,                              // the table's selector
 *           url: function () { return listUrl; },      // filters already in its query string
 *           orderingParam: "ordering",
 *           row: function (item) { return [...cells]; },
 *           onLoad: function (items) { ... },          // optional, after the page is drawn
 *       }),
 *   })
 */
(function () {
    "use strict";

    function sortKeys(table) {
        return Array.prototype.map.call(document.querySelectorAll(table + " thead th"), function (th) {
            return th.getAttribute("data-sort-key") || null;
        });
    }

    window.aistServerTable = function (options) {
        var columns = sortKeys(options.table);
        return function (request, callback) {
            var params = new URLSearchParams();
            var order = (request.order || [])[0];
            var key = order ? columns[order.column] : null;
            if (key) params.set(options.orderingParam, (order.dir === "desc" ? "-" : "") + key);
            params.set("offset", String(request.start || 0));
            params.set("limit", String(request.length > 0 ? request.length : 50));
            if (request.search && request.search.value) params.set("search", request.search.value);

            var url = new URL(options.url(), window.location.origin);
            params.forEach(function (value, name) { url.searchParams.set(name, value); });
            fetch(url, {credentials: "same-origin"})
                .then(function (response) {
                    if (!response.ok) throw new Error("HTTP " + response.status);
                    return response.json();
                })
                .then(function (page) {
                    var items = page.results || [];
                    callback({
                        draw: request.draw,
                        recordsTotal: page.count,
                        recordsFiltered: page.count,
                        data: items.map(options.row),
                    });
                    if (options.onLoad) options.onLoad(items);
                })
                .catch(function (error) {
                    console.error("Failed to load table rows", error);
                    callback({draw: request.draw, recordsTotal: 0, recordsFiltered: 0, data: [], error: String(error)});
                });
        };
    };

    // The indexes of the table's columns that have no ordering key.
    window.aistServerTable.unsortedColumns = function (table) {
        return sortKeys(table).reduce(function (unsorted, key, index) {
            return key ? unsorted : unsorted.concat(index);
        }, []);
    };
})();
