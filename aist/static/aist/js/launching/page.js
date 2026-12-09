/*
 * The Launch Scheduling page's reads: the first read of its tables, then a refresh every
 * AUTO_REFRESH_MS while the page is visible. The launch-config table is refreshed only while its
 * tab is shown. Loaded after every table script, so each table is registered on `AistLaunching`.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var AUTO_REFRESH_MS = 15000;
    var autoRefreshTimer = null;

    function refreshTables() {
        L.reloadTable("schedules");
        L.reloadTable("queue");
        if ($("#tab-launch-configs").hasClass("active")) {
            L.reloadTable("launchConfigs");
        }
    }

    function startAutoRefresh() {
        if (autoRefreshTimer) return;
        autoRefreshTimer = window.setInterval(refreshTables, AUTO_REFRESH_MS);
    }

    function stopAutoRefresh() {
        if (!autoRefreshTimer) return;
        window.clearInterval(autoRefreshTimer);
        autoRefreshTimer = null;
    }

    L.reloadTable("schedules");
    L.reloadTable("queue");

    startAutoRefresh();

    document.addEventListener("visibilitychange", function () {
        if (document.hidden) {
            stopAutoRefresh();
        } else {
            refreshTables();
            startAutoRefresh();
        }
    });
})();
