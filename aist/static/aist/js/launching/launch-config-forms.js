/*
 * The launch-config dialogs: the JSON editor for one config, with its DAST binding and Git version
 * pickers, and the dialog that creates a saved DAST preset.
 *
 * Sets `AistLaunching.launchConfigForms.openEditor(launchConfig, projectId)`; a saved change reloads the
 * "launchConfigs" table.
 */
(function () {
    "use strict";

    var L = window.AistLaunching;
    var urls = L.config.urls;
    var text = L.config.text;
    var DAST = L.config.enums.executionType.DAST;
    var escapeHtml = L.escapeHtml;
    var dressSelect = L.dressSelect;

    var editLaunchConfigModal = document.getElementById("modal-edit-launch-config");
    var editLaunchConfigJson = $("#lc-edit-json");
    var editLaunchConfigError = $("#lc-edit-error");
    var editingLaunchConfigId = null;
    var editingLaunchProjectId = null;
    var editingLaunchConfigType = null;

    function setDastSelectOptions($binding, $version, inputs, selectedBindingId, selectedVersionId) {
        $binding.empty().append('<option value="">' + escapeHtml(text.selectDastBinding) + "</option>");
        inputs.bindings.forEach(function (binding) {
            $binding.append('<option value="' + binding.id + '">' + escapeHtml(L.dastBindingLabel(binding)) + "</option>");
        });
        $binding.prop("disabled", inputs.bindings.length === 0);
        if (selectedBindingId) $binding.val(String(selectedBindingId));

        $version.empty().append('<option value="">' + escapeHtml(text.selectGitVersion) + "</option>");
        inputs.versions.forEach(function (version) {
            $version.append('<option value="' + version.id + '">' + escapeHtml(version.label || ("Version #" + version.id)) + "</option>");
        });
        $version.prop("disabled", inputs.versions.length === 0);
        if (selectedVersionId) $version.val(String(selectedVersionId));

        dressSelect($binding);
        dressSelect($version);
    }

    // Shows the Git version picker only for a binding whose target needs a source repository.
    function toggleVersionField($version, binding) {
        var requiresSource = L.bindingRequiresSourceRepository(binding);
        $version.closest(".form-group").toggle(requiresSource);
        if (!requiresSource) $version.val("");
        dressSelect($version);
    }

    function bindingById(projectId, bindingId) {
        return L.cachedDastInputs(projectId).bindings.find(function (binding) {
            return String(binding.id) === String(bindingId);
        });
    }

    // ---------------------------
    // Launch config JSON editor
    // ---------------------------
    function openEditor(cfg, projectId) {
        if (!cfg) return;
        var payload = {
            name: cfg.name || "",
            description: cfg.description || "",
            is_default: !!cfg.is_default,
            params: cfg.params || {},
        };
        editLaunchConfigJson.val(JSON.stringify(payload, null, 2));
        editLaunchConfigError.hide().text("");
        editingLaunchConfigId = cfg.id;
        editingLaunchProjectId = projectId;
        editingLaunchConfigType = cfg.execution_type;
        $("#lc-edit-dast-fields").toggle(cfg.execution_type === DAST);
        if (cfg.execution_type === DAST) {
            $("#lc-edit-dast-binding, #lc-edit-trigger-version").prop("disabled", true).empty();
            dressSelect($("#lc-edit-dast-binding"));
            dressSelect($("#lc-edit-trigger-version"));
            $("#lc-edit-dast-params-help").text("Loading target schema and Git versions...");
            L.loadProjectDastInputs(projectId).then(function (inputs) {
                setDastSelectOptions(
                    $("#lc-edit-dast-binding"),
                    $("#lc-edit-trigger-version"),
                    inputs,
                    cfg.dast_binding,
                    cfg.trigger_project_version_id
                );
                var binding = bindingById(projectId, cfg.dast_binding);
                L.renderTargetParametersHelp($("#lc-edit-dast-params-help"), binding);
                toggleVersionField($("#lc-edit-trigger-version"), binding);
            }).catch(function (error) {
                $("#lc-edit-dast-params-help").text(String(error));
            });
        }
        editLaunchConfigModal.showModal();
    }

    $("#lc-edit-dast-binding").on("change", function () {
        var binding = bindingById(editingLaunchProjectId, $("#lc-edit-dast-binding").val());
        L.renderTargetParametersHelp($("#lc-edit-dast-params-help"), binding);
        toggleVersionField($("#lc-edit-trigger-version"), binding);
    });

    $("#btn-save-launch-config-json").on("click", function () {
        if (!editingLaunchConfigId || !editingLaunchProjectId) return;
        var payload = L.readJsonObject(editLaunchConfigJson, editLaunchConfigError);
        if (!payload) return;
        if (editingLaunchConfigType === DAST) {
            var bindingId = String($("#lc-edit-dast-binding").val() || "");
            var triggerVersionId = String($("#lc-edit-trigger-version").val() || "");
            var requiresSource = L.bindingRequiresSourceRepository(bindingById(editingLaunchProjectId, bindingId));
            if (!bindingId || (requiresSource && !triggerVersionId)) {
                editLaunchConfigError.text("DAST target binding is required"
                    + (requiresSource ? ", along with a Git source version." : ".")).show();
                return;
            }
            payload.dast_binding_id = Number(bindingId);
            payload.trigger_project_version_id = requiresSource ? Number(triggerVersionId) : null;
        }
        var url = urls.launchConfigDeleteTpl
            .replace("{project_id}", String(editingLaunchProjectId))
            .replace("{config_id}", String(editingLaunchConfigId));
        L.patchJson(url, payload).then(function () {
            editLaunchConfigModal.close();
            L.reloadTable("launchConfigs");
            L.showToast("Launch config updated.", "success");
        }).catch(function (err) {
            editLaunchConfigError.text("Update failed: " + err).show();
        });
    });

    // ---------------------------
    // DAST preset dialog
    // ---------------------------
    function loadDastPresetInputs(projectId) {
        var $binding = $("#dast-preset-binding");
        var $version = $("#dast-preset-trigger");
        $binding.prop("disabled", true).empty().append('<option value="">Loading...</option>');
        $version.prop("disabled", true).empty().append('<option value="">Loading...</option>');
        dressSelect($binding);
        dressSelect($version);
        $("#dast-preset-params-help").empty();
        L.loadProjectDastInputs(projectId).then(function (inputs) {
            var firstBindingId = inputs.bindings.length ? String(inputs.bindings[0].id) : null;
            var firstVersionId = inputs.versions.length ? String(inputs.versions[0].id) : null;
            setDastSelectOptions($binding, $version, inputs, firstBindingId, firstVersionId);
            if (firstBindingId) $binding.trigger("change");
        }).catch(function (error) {
            $("#dast-preset-error").text(String(error)).show();
        });
    }

    $("#btn-create-dast-preset").on("click", function () {
        $("#dast-preset-error").hide().text("");
        document.getElementById("modal-create-dast-preset").showModal();
        loadDastPresetInputs($("#dast-preset-project").val());
    });

    $("#dast-preset-project").on("change", function () {
        loadDastPresetInputs($(this).val());
    });

    $("#dast-preset-binding").on("change", function () {
        var selected = bindingById(String($("#dast-preset-project").val() || ""), $("#dast-preset-binding").val());
        L.renderTargetParametersHelp($("#dast-preset-params-help"), selected);
        toggleVersionField($("#dast-preset-trigger"), selected);
        if (selected) {
            $("#dast-preset-params").val(JSON.stringify(selected.target.provider_defaults || {}, null, 2));
        }
    });

    $("#btn-save-dast-preset").on("click", function () {
        var projectId = String($("#dast-preset-project").val() || "");
        var bindingId = String($("#dast-preset-binding").val() || "");
        var triggerVersionId = String($("#dast-preset-trigger").val() || "");
        var requiresSource = L.bindingRequiresSourceRepository(bindingById(projectId, bindingId));
        var payload;
        if (!projectId || !bindingId || (requiresSource && !triggerVersionId)) {
            $("#dast-preset-error").text("Project and DAST target binding are required"
                + (requiresSource ? ", along with a Git source version." : ".")).show();
            return;
        }
        try {
            payload = {
                execution_type: DAST,
                name: String($("#dast-preset-name").val() || "").trim(),
                description: "",
                is_default: false,
                dast_binding_id: Number(bindingId),
                trigger_project_version_id: requiresSource ? Number(triggerVersionId) : null,
                params: JSON.parse(String($("#dast-preset-params").val() || "{}"))
            };
        } catch (error) {
            $("#dast-preset-error").text("Invalid parameters JSON: " + error).show();
            return;
        }
        var url = urls.projectLaunchConfigsTpl.replace("{project_id}", projectId);
        fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: Object.assign({"Content-Type": "application/json"}, L.csrfHeaders()),
            body: JSON.stringify(payload)
        }).then(function (response) {
            return response.json().then(function (data) { return {ok: response.ok, data: data}; });
        }).then(function (result) {
            if (!result.ok) throw new Error(JSON.stringify(result.data));
            document.getElementById("modal-create-dast-preset").close();
            L.reloadTable("launchConfigs");
            L.showToast("DAST preset created.", "success");
        }).catch(function (error) { $("#dast-preset-error").text(String(error)).show(); });
    });

    L.launchConfigForms = {openEditor: openEditor};
})();
