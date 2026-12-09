/*
 * The Create / Update schedule tab: the project, execution target and launch-config pickers, the cron
 * preview and the save.
 *
 * Sets `AistLaunching.scheduleForm.openFor(projectId, configId, launchConfig)`, which opens this tab
 * on one launch config.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;
    var text = L.config.text;
    var SAST = L.config.enums.executionType.SAST;
    var DAST = L.config.enums.executionType.DAST;
    var escapeHtml = L.escapeHtml;
    var dressSelect = L.dressSelect;

    // project_id -> its launch configs, as the project's launch-config list returned them.
    var cachedLaunchConfigsByProject = {};

    // The execution target picker: SAST, or one of the project's DAST bindings by id.
    function setScheduleBindingSelect(inputs, selectedValue) {
        var $select = $("#form-dast-binding");
        $select.empty().append('<option value="' + SAST + '">SAST (no DAST binding)</option>');
        inputs.bindings.forEach(function (binding) {
            $select.append('<option value="' + binding.id + '">DAST · ' + escapeHtml(L.dastBindingLabel(binding)) + "</option>");
        });
        $select.prop("disabled", false).val(selectedValue ? String(selectedValue) : SAST);
        dressSelect($select);
    }

    function setLaunchConfigsSelect(items, emptyText) {
        var sel = $("#form-launch-config");
        sel.empty();

        var executionTarget = String($("#form-dast-binding").val() || SAST);
        items = (items || []).filter(function (cfg) {
            if (executionTarget === SAST) return cfg.execution_type !== DAST;
            return cfg.execution_type === DAST && String(cfg.dast_binding) === executionTarget;
        });

        if (!items || items.length === 0) {
            sel.append('<option value="">' + escapeHtml(emptyText || text.noLaunchConfigs) + '</option>');
            sel.prop("disabled", true);
            dressSelect(sel);
            return;
        }

        sel.append('<option value="">' + escapeHtml(text.selectLaunchConfig) + '</option>');
        items.forEach(function (cfg) {
            var label = (cfg.name ? cfg.name : ("#" + cfg.id));
            if (cfg.execution_type === DAST) {
                label = "DAST · " + (cfg.dast_target_label || ("binding #" + cfg.dast_binding)) +
                    (cfg.dast_source_repository ? " — " + cfg.dast_source_repository : "") + " · " + label;
            }
            if (cfg.is_default) label += " (default)";
            sel.append('<option value="' + cfg.id + '">' + escapeHtml(label) + '</option>');
        });

        sel.prop("disabled", false);

        var def = items.find(function (x) {
            return !!x.is_default;
        });
        if (def) {
            sel.val(String(def.id));
        }

        dressSelect(sel);
    }

    // Fills the launch-config picker for a project; resolves once its options are in place.
    function loadLaunchConfigsForProject(projectId) {
        projectId = String(projectId || "").trim();
        if (!projectId) {
            setLaunchConfigsSelect([], text.selectProjectFirst);
            return Promise.resolve();
        }

        if (cachedLaunchConfigsByProject[projectId]) {
            setLaunchConfigsSelect(cachedLaunchConfigsByProject[projectId]);
            return Promise.resolve();
        }

        var url = urls.projectLaunchConfigsTpl.replace("{project_id}", projectId);
        return fetch(url, {credentials: "same-origin"})
            .then(function (r) {
                if (!r.ok) throw new Error("Failed to load launch configs");
                return r.json();
            })
            .then(function (data) {
                var items = L.parseListResponse(data);
                cachedLaunchConfigsByProject[projectId] = items;
                setLaunchConfigsSelect(items);
            })
            .catch(function (err) {
                console.error(err);
                setLaunchConfigsSelect([], text.noLaunchConfigs);
                alert("Failed to load launch configs for project " + projectId);
            });
    }

    function onProjectChanged() {
        var projectId = $("#form-project").val();
        L.loadProjectDastInputs(projectId).then(function (inputs) {
            setScheduleBindingSelect(inputs, SAST);
            loadLaunchConfigsForProject(projectId);
        }).catch(function (error) {
            console.error(error);
            setScheduleBindingSelect({bindings: [], versions: []}, SAST);
            loadLaunchConfigsForProject(projectId);
        });
    }

    $("#form-project").on("change", onProjectChanged);
    $("#form-dast-binding").on("change", function () {
        var projectId = String($("#form-project").val() || "");
        setLaunchConfigsSelect(cachedLaunchConfigsByProject[projectId] || []);
    });

    // Ensure pickers are initialized/synced (prevents "UI shows one item, value is another")
    dressSelect($("#form-project"));
    dressSelect($("#form-dast-binding"));

    // ---------------------------
    // CRON PREVIEW (INLINE + BUTTON)
    // ---------------------------
    function setInlinePreviewVisible(show) {
        $("#cron-inline-preview").toggle(!!show);
    }

    function setInlineErrorVisible(show, msg) {
        $("#cron-inline-error").toggle(!!show);
        $("#cron-inline-error").text(msg || "");
    }

    function renderInlineRuns(runs, tz) {
        var ul = $("#cron-inline-runs");
        ul.empty();
        (runs || []).forEach(function (iso) {
            ul.append("<li>" + escapeHtml(L.fmtDate(iso)) + "</li>");
        });
        $("#cron-inline-tz").text(tz ? ("(" + tz + ")") : "");
    }

    function previewCron(cronExpr, count) {
        cronExpr = (cronExpr || "").trim();
        if (!cronExpr) {
            setInlinePreviewVisible(false);
            setInlineErrorVisible(false);
            return Promise.resolve(null);
        }

        setInlineErrorVisible(false);

        return fetch(urls.preview, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify({cron_expression: cronExpr, count: count || 5})
        }).then(function (r) {
            if (!r.ok) {
                return r.json().catch(function () {
                    return {};
                }).then(function (j) {
                    var msg = "Invalid cron expression";
                    if (j && j.cron_expression && Array.isArray(j.cron_expression) && j.cron_expression.length) {
                        msg = j.cron_expression[0];
                    } else if (j && typeof j.detail === "string") {
                        msg = j.detail;
                    }
                    throw new Error(msg);
                });
            }
            return r.json();
        }).then(function (resp) {
            var runs = resp && resp.runs ? resp.runs : [];
            setInlinePreviewVisible(true);
            renderInlineRuns(runs, resp && resp.timezone ? resp.timezone : "");
            return resp;
        }).catch(function (err) {
            setInlinePreviewVisible(false);
            setInlineErrorVisible(true, err && err.message ? err.message : "Invalid cron expression");
            return null;
        });
    }

    var previewTimer = null;

    function scheduleDebouncedPreview() {
        if (previewTimer) clearTimeout(previewTimer);
        previewTimer = setTimeout(function () {
            previewCron($("#form-cron").val(), 5);
        }, 400);
    }

    $("#form-cron-preset").on("change", function () {
        var v = $(this).val() || "";
        if (v) {
            $("#form-cron").val(v);
            scheduleDebouncedPreview();
        }
    });

    $("#form-cron").on("input", function () {
        scheduleDebouncedPreview();
    });

    // ---------------------------
    // CREATE / UPDATE
    // ---------------------------
    function resetCreateForm() {
        $("#form-project").val("");
        $("#form-dast-binding").empty()
            .append('<option value="">' + text.selectProjectFirst + "</option>")
            .prop("disabled", true);
        $("#form-launch-config").empty()
            .append('<option value="">' + text.selectProjectFirst + "</option>")
            .prop("disabled", true);
        $("#form-cron-preset").val("");
        $("#form-cron").val("");
        $("#form-enabled").val("1");
        $("#form-max-conc").val("1");
        $("#cron-inline-preview").hide();
        $("#cron-inline-error").hide().text("");

        dressSelect($("#form-project"));
        dressSelect($("#form-dast-binding"));
        dressSelect($("#form-launch-config"));
    }

    function switchToSchedulesTab() {
        var schedulesTab = document.querySelector('a[href="#tab-schedules"]');
        if (!schedulesTab) {
            return;
        }

        aistShowTab(null, "tab-schedules");
    }

    $("#btn-save-schedule").on("click", function () {
        var projectId = ($("#form-project").val() || "").trim();
        var launchConfigId = ($("#form-launch-config").val() || "").trim();
        var cron = ($("#form-cron").val() || "").trim();
        var enabled = ($("#form-enabled").val() || "1") === "1";
        var maxConc = parseInt($("#form-max-conc").val() || "1", 10);

        if (!projectId) return alert("Project is required");
        if (!launchConfigId) return alert("Launch config is required");
        if (!cron) return alert("Cron expression is required");
        if (!Number.isFinite(maxConc)) return alert("Max concurrent must be a number");
        if (maxConc < 1) return alert("Max concurrent must be >= 1");

        // Each schedule field is sent under the key its control names in data-payload-key.
        var body = {};
        body[$("#form-cron").attr("data-payload-key")] = cron;
        body[$("#form-enabled").attr("data-payload-key")] = enabled;
        body[$("#form-max-conc").attr("data-payload-key")] = maxConc;

        var url = L.launchConfigScheduleUrl(projectId, launchConfigId);
        fetch(url, {
            method: "PUT",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify(body)
        }).then(function (r) {
            if (!r.ok) return r.text().then(function (t) {
                throw new Error(t || "Save failed");
            });
            return r.json().catch(function () {
                return {};
            });
        }).then(function () {
            alert("Schedule saved");
            resetCreateForm();
            switchToSchedulesTab();
            L.reloadTable("schedules");
            L.reloadTable("queue");
        }).catch(function (err) {
            alert("Save failed: " + err);
        });
    });

    // Opens this tab on one launch config of a project: the project picked, the config's execution
    // target picked, and the config selected once the project's configs have loaded.
    function openFor(projectId, configId, launchConfig) {
        aistShowTab(null, 'tab-create');
        $("#form-project").val(projectId);
        dressSelect($("#form-project"));
        L.loadProjectDastInputs(projectId).then(function (inputs) {
            var targetValue = launchConfig && launchConfig.execution_type === DAST
                ? launchConfig.dast_binding
                : SAST;
            setScheduleBindingSelect(inputs, targetValue);
            return loadLaunchConfigsForProject(projectId);
        }).then(function () {
            $("#form-launch-config").val(String(configId));
            dressSelect($("#form-launch-config"));
        });
    }

    L.scheduleForm = {openFor: openFor};

    document.getElementById("tab-create").addEventListener("aist:tab-shown", function () {
        dressSelect($("#form-project"));
        dressSelect($("#form-dast-binding"));
        dressSelect($("#form-launch-config"));
    });
})();
