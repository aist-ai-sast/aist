/*
 * The Launch Scheduling page's shared pieces, on `window.AistLaunching`.
 *
 * Every URL, ordering parameter and translated string comes from data- attributes on
 * `#launching-dashboard`, and every enum value the scripts compare or send from `#launching-enums`;
 * the page's other scripts read them from `AistLaunching.config` and use the helpers below. Each
 * table registers how it reloads itself with `registerTable`, so another part of the page can ask for
 * a reload by name without holding the table.
 */
(function () {
    "use strict";

    var data = document.getElementById("launching-dashboard").dataset;

    var config = {
        orderingParam: data.orderingParam,
        // {executionType, actionType, versionType}: each enum's value by member name.
        enums: JSON.parse(document.getElementById("launching-enums").textContent),
        urls: {
            schedulesList: data.urlSchedulesList,
            launchConfigScheduleTpl: data.urlLaunchConfigScheduleTpl,
            preview: data.urlPreview,
            queue: data.urlQueue,
            queueClear: data.urlQueueClear,
            queueDeleteTpl: data.urlQueueDeleteTpl,
            bulkDisable: data.urlBulkDisable,
            projectLaunchConfigsTpl: data.urlProjectLaunchConfigsTpl,
            projectDastBindingsTpl: data.urlProjectDastBindingsTpl,
            projectMetaTpl: data.urlProjectMetaTpl,
            launchConfigsDashboard: data.urlLaunchConfigsDashboard,
            launchConfigActionDetailTpl: data.urlLaunchConfigActionDetailTpl,
            launchConfigActionCreateTpl: data.urlLaunchConfigActionCreateTpl,
            launchConfigDeleteTpl: data.urlLaunchConfigDeleteTpl,
            launchConfigStartTpl: data.urlLaunchConfigStartTpl,
            scheduleRunOnceTpl: data.urlScheduleRunOnceTpl,
            pipelineDetailTpl: data.urlPipelineDetailTpl
        },
        text: {
            selectProjectFirst: data.txtSelectProjectFirst,
            noLaunchConfigs: data.txtNoLaunchConfigs,
            selectLaunchConfig: data.txtSelectLaunchConfig,
            selectDastBinding: data.txtSelectDastBinding,
            selectGitVersion: data.txtSelectGitVersion
        }
    };

    function launchConfigScheduleUrl(projectId, configId) {
        return config.urls.launchConfigScheduleTpl
            .replace("{project_id}", String(projectId))
            .replace("{config_id}", String(configId));
    }

    function getCsrfToken() { return aistCsrfToken(document, true); }

    function csrfHeaders() {
        var token = getCsrfToken();
        // IMPORTANT: never send an empty token header (it triggers CSRF "incorrect length").
        if (!token) return {};
        return {"X-CSRFToken": token};
    }

    function fmtDate(v) {
        if (!v) return "";
        try {
            return new Date(v).toLocaleString();
        } catch (e) {
            return String(v);
        }
    }

    function fmtAge(seconds) {
        seconds = parseInt(seconds || 0, 10);
        var m = Math.floor(seconds / 60);
        var h = Math.floor(m / 60);
        var d = Math.floor(h / 24);
        if (d > 0) return d + "d " + (h % 24) + "h";
        if (h > 0) return h + "h " + (m % 60) + "m";
        if (m > 0) return m + "m";
        return seconds + "s";
    }

    // A list endpoint's rows: its `results` or `items`, or the bare list it returned.
    function parseListResponse(data) {
        if (!data) return [];
        if (Array.isArray(data)) return data;
        if (Array.isArray(data.results)) return data.results;
        if (Array.isArray(data.items)) return data.items;
        return [];
    }

    function showToast(message, kind) {
        var el = document.getElementById("launch-dashboard-toast");
        if (!el) return;
        el.className = "alert alert-" + (kind || "success");
        el.textContent = message;
        el.style.display = "block";
        setTimeout(function () {
            el.style.display = "none";
        }, 3000);
    }

    function escapeHtml(s) {
        return String(s || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    function dressSelect($el) {
        // The widget reads the <option> list once, so every place that rewrites the
        // options or the disabled state comes back through here.
        $el.each(function () { aistEnhanceSelect(this); });
    }

    function dastBindingLabel(binding) {
        var target = binding && binding.target ? binding.target : {};
        var label = target.display_name || target.provider_id || ("Binding #" + binding.id);
        if (binding.source_repo_key) label += " — " + binding.source_repo_key;
        return label;
    }

    // Absent binding/target defaults to required, the safer default.
    function bindingRequiresSourceRepository(binding) {
        var launchRequirements = binding && binding.target ? binding.target.launch_requirements : null;
        return !Array.isArray(launchRequirements) || launchRequirements.indexOf("repository-trigger") !== -1;
    }

    // Shared with the /aist/start/ DAST form via _dast_target_params_hint_js.html
    // so the "schema -> human hint" rendering exists in exactly one place.
    function renderTargetParametersHelp($el, binding) {
        var schemaAndDefaults = (binding && binding.target)
            ? {schema: binding.target.parameter_schema, defaults: binding.target.provider_defaults}
            : null;
        window.AISTDastParamsHint.render($el.get(0), schemaAndDefaults);
    }

    // project_id -> {bindings, versions}, filled by loadProjectDastInputs.
    var cachedDastInputsByProject = {};

    function loadProjectDastInputs(projectId) {
        projectId = String(projectId || "").trim();
        if (!projectId) return Promise.resolve({bindings: [], versions: []});
        if (cachedDastInputsByProject[projectId]) {
            return Promise.resolve(cachedDastInputsByProject[projectId]);
        }
        var bindingsUrl = config.urls.projectDastBindingsTpl.replace("{project_id}", projectId);
        var metaUrl = config.urls.projectMetaTpl.replace("{project_id}", projectId);
        return Promise.all([
            fetch(bindingsUrl, {credentials: "same-origin"}).then(function (response) {
                if (!response.ok) throw new Error("Failed to load DAST bindings");
                return response.json();
            }),
            fetch(metaUrl, {credentials: "same-origin"}).then(function (response) {
                if (!response.ok) throw new Error("Failed to load project versions");
                return response.json();
            })
        ]).then(function (responses) {
            var bindings = parseListResponse(responses[0]).filter(function (binding) {
                return !!binding.enabled;
            });
            var gitVersionTypes = [config.enums.versionType.GIT_BRANCH, config.enums.versionType.GIT_HASH];
            var versions = (responses[1].versions || []).filter(function (version) {
                return !version.version_type || gitVersionTypes.indexOf(version.version_type) !== -1;
            });
            var result = {bindings: bindings, versions: versions};
            cachedDastInputsByProject[projectId] = result;
            return result;
        });
    }

    // The DAST inputs already loaded for a project; no bindings before loadProjectDastInputs answered.
    function cachedDastInputs(projectId) {
        return cachedDastInputsByProject[String(projectId)] || {bindings: []};
    }

    // ---------------------------
    // DataTables: move built-in controls into our filter toolbars
    // ---------------------------
    function moveDataTablesControls(dt, $filtersForm) {
        if (!dt || !$filtersForm || $filtersForm.length === 0) return;

        var $wrapper = $(dt.table().container());

        // DataTables/Bootstrap wrappers vary across versions. Don't assume exact structure.
        // Find the controls anywhere inside the wrapper, then move them into our toolbar.
        var $len = $wrapper.find('.dataTables_length').first();
        var $filter = $wrapper.find('.dataTables_filter').first();
        if ($len.length === 0 && $filter.length === 0) return;

        // Remember the original DataTables row that contained the controls, so we can clean it up.
        var $origDtRow = null;
        if ($len.length) $origDtRow = $len.closest('.row');
        if ((!$origDtRow || $origDtRow.length === 0) && $filter.length) $origDtRow = $filter.closest('.row');

        var $left = $filtersForm.find('.queue-filters__left').first();
        var $right = $filtersForm.find('.queue-filters__right').first();
        var $dtRow = $filtersForm.find('.queue-filters__dt').first();

        // Fallback for schedules toolbar (uses .pull-right)
        if ($right.length === 0) {
            $right = $filtersForm.find('.pull-right').first();
        }
        if ($right.length === 0) {
            $right = $('<div class="pull-right"></div>').appendTo($filtersForm);
        }

        if ($len.length) {
            if ($dtRow.length) {
                $len.appendTo($dtRow);
            } else if ($left.length) {
                $len.appendTo($left);
            } else {
                $len.insertBefore($right);
            }
            $len.css({float: 'none', width: 'auto'});
        }

        if ($filter.length) {
            if ($dtRow.length) {
                $filter.appendTo($dtRow);
            } else if ($right.length) {
                $filter.appendTo($right);
            } else {
                $filter.appendTo($filtersForm);
            }
            $filter.css({float: 'none', width: 'auto'});
        }

        // Remove the original DataTables top row if it's now empty (avoid extra vertical whitespace).
        if ($origDtRow && $origDtRow.length && $origDtRow.find('.dataTables_length,.dataTables_filter').length === 0) {
            $origDtRow.remove();
        }
    }

    // The JSON object typed into a dialog's textarea, or null after showing in $error why it is not one.
    function readJsonObject($textarea, $error) {
        var payload;
        try {
            payload = JSON.parse($textarea.val());
        } catch (e) {
            $error.text("Invalid JSON: " + e.message).show();
            return null;
        }
        if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
            $error.text("JSON must be an object.").show();
            return null;
        }
        return payload;
    }

    // PATCHes payload to url; resolves with the saved object, rejects with the server's answer.
    function patchJson(url, payload) {
        return fetch(url, {
            method: "PATCH",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, csrfHeaders()),
            body: JSON.stringify(payload),
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Update failed");
            });
            return r.json();
        });
    }

    // How each table on the page reloads the page of rows in view, by table name.
    var tableReloads = {};

    function registerTable(name, reload) {
        tableReloads[name] = reload;
    }

    function reloadTable(name) {
        if (tableReloads[name]) tableReloads[name]();
    }

    window.AistLaunching = {
        config: config,
        launchConfigScheduleUrl: launchConfigScheduleUrl,
        csrfHeaders: csrfHeaders,
        fmtDate: fmtDate,
        fmtAge: fmtAge,
        parseListResponse: parseListResponse,
        showToast: showToast,
        escapeHtml: escapeHtml,
        dressSelect: dressSelect,
        dastBindingLabel: dastBindingLabel,
        bindingRequiresSourceRepository: bindingRequiresSourceRepository,
        renderTargetParametersHelp: renderTargetParametersHelp,
        loadProjectDastInputs: loadProjectDastInputs,
        cachedDastInputs: cachedDastInputs,
        moveDataTablesControls: moveDataTablesControls,
        readJsonObject: readJsonObject,
        patchJson: patchJson,
        registerTable: registerTable,
        reloadTable: reloadTable,
        // Set by schedule-form.js: {openFor(projectId, configId, launchConfig)}.
        scheduleForm: null,
        // Set by launch-config-forms.js: {openEditor(launchConfig, projectId)}.
        launchConfigForms: null,
        // Set by launch-config-actions.js: {openEditor(action, projectId, configId), openCreate(projectId, configId)}.
        launchConfigActions: null
    };

    var queuedRequestId = new URLSearchParams(window.location.search).get("queued_request");
    if (queuedRequestId) {
        showToast("Launch request #" + queuedRequestId + " queued.", "success");
    }
})();
